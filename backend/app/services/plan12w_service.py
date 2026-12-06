"""计划服务 · 12 周双层滚动计划生成与每周动态顺延（REQ-PLAN-007 / 教练 v2）。

设计要点：
1. **能力评估先行**：读取最新个人运动能力档案（缺失时自动评估历史数据），以此设定起步强度；
2. **双层架构**：12 周宏观周期大纲（3:1 渐进/减量） + 近 2 周（W1/W2）7 天精细日课表；
3. **夜班轮班感知**：不区分工作日/周末，尊重用户勾选的 ``night_shift_days``；
4. **每周滚动顺延**：结合最近 2 周完成率与缺练情况，在缺练较多时平滑过渡，不盲目加量；
5. **容错降级**：优先调用推理模型（默认 ``deepseek-reasoner``），不可用时无缝回退本地模板；
6. **绝不静默写手表**：仅写本地草稿，等待用户在前端确认后再同步至佳明课程库。
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from typing import Any

from sqlmodel import Session, select

from app.adapters.llm import LlmAdapter
from app.config import Settings
from app.db.models import DailyReportRow, Plan12WeekRow, WeeklyPlanRow
from app.domain.dates import week_start as _monday_of
from app.domain.load.acwr import load_metrics_on
from app.domain.plan12w_templates import build_macro_weeks, build_week_days_template
from app.domain.plan_rules import check_plan, has_hard_block
from app.domain.training_profile import (
    DEFAULT_GOAL_PRIORITIES,
    DEFAULT_GOAL_WEIGHTS,
    GOAL_LABELS,
)
from app.schemas.api import Plan12Week, WeeklyPlan
from app.schemas.enums import AuditCategory
from app.services.capability_service import assess_athlete_capability, latest_athlete_profile
from app.services.plan_context import strategy_link
from app.storage.audit_store import record as audit
from app.storage.config_store import effective_llm_config, effective_training_profile
from app.storage.derived_store import load_range

logger = logging.getLogger("hs.services.plan12w")

PLAN12W_WEEKS = 13

_PLAN12W_SYSTEM = (
    "你是严谨的个人耐力与力量运动教练。请严格根据用户5项排序训练目标"
    "（1.心肺功能 35% > 2.减脂增肌 25% > 3.柔韧度 18% > 4.肌肉耐力 12% > 5.最大力量 10%）、"
    "可持续的每周 4–5 练（2–3跑+2力量，留足2–3天恢复；"
    "力量课后附带拉伸且建议 19:30 前完成、组间休 60–90s）"
    "及夜班轮班约束，结合个人能力基线与近期负荷微调未来12周周期重点和适应说明。"
    "只输出合法 JSON 对象。"
)


def latest_plan12w(session: Session) -> Plan12Week | None:
    row = session.exec(
        select(Plan12WeekRow).order_by(  # type: ignore[attr-defined]
            Plan12WeekRow.start_date.desc(), Plan12WeekRow.version.desc()
        )
    ).first()
    return Plan12Week(**row.payload) if row else None


def _recent_adherence_summary(session: Session, start: dt.date) -> dict[str, Any]:
    """统计最近 14 天实际完成度与缺练数，用于滚动顺延决策。"""
    window_start = start - dt.timedelta(days=14)
    rows = session.exec(
        select(DailyReportRow).where(
            DailyReportRow.date >= window_start,
            DailyReportRow.date <= start,
        )
    ).all()
    counts = {"completed": 0, "adjustedCompleted": 0, "partial": 0, "missed": 0, "substituted": 0}
    for r in rows:
        comp = (r.payload or {}).get("yesterday_completion") or {}
        st = comp.get("status")
        if st in counts:
            counts[st] += 1
    total_planned = sum(counts.values())
    done = counts["completed"] + counts["adjustedCompleted"] + counts["substituted"]
    rate = round(done / total_planned, 2) if total_planned > 0 else None
    return {"counts": counts, "total_judged": total_planned, "completion_rate": rate}


def _save_weekly_draft(
    session: Session, week_start: dt.date, days: list, strategy: dict
) -> WeeklyPlan:
    prev = session.exec(
        select(WeeklyPlanRow)
        .where(WeeklyPlanRow.week_start == week_start)
        .order_by(WeeklyPlanRow.version.desc())  # type: ignore[attr-defined]
    ).first()
    next_ver = (prev.version + 1) if prev is not None else 1
    plan = WeeklyPlan(
        week_start=week_start,
        days=days,
        status="draft",
        version=next_ver,
        strategy=strategy,
    )
    payload = {
        "week_start": week_start.isoformat(),
        "days": [
            {
                "date": d.date.isoformat(),
                "weekday": d.weekday,
                "is_night_shift": d.is_night_shift,
                "session": d.session.model_dump(mode="json") if d.session else None,
                "note": d.note,
            }
            for d in days
        ],
        "status": "draft",
        "version": next_ver,
        "strategy": strategy,
        "evaluation": None,
    }
    session.add(
        WeeklyPlanRow(
            week_start=week_start,
            payload=payload,
            status="draft",
            version=next_ver,
        )
    )
    return plan


def _maybe_refine_with_llm(
    session: Session,
    settings: Settings,
    weeks: list[dict[str, Any]],
    *,
    capability_dict: dict[str, Any],
    adherence: dict[str, Any],
    load_state: dict[str, Any],
) -> tuple[list[dict[str, Any]], str]:
    """用推理模型（默认 deepseek-reasoner）润色12周焦点与滚动适应说明，失败则回退原样。"""
    llm_cfg = effective_llm_config(session, settings)
    adapter = LlmAdapter(settings, runtime=llm_cfg)
    if not adapter.ready:
        return weeks, "本地周期模板生成（未配置大模型，已按能力档案与完成率生成）"

    prompt = {
        "priorities": [GOAL_LABELS[k] for k in DEFAULT_GOAL_PRIORITIES],
        "capability_summary": capability_dict.get("ai_assessment", {}),
        "recent_adherence": adherence,
        "load_state": load_state,
        "macro_weeks": [
            {
                "week_index": w["week_index"],
                "phase": w["phase"],
                "season": w["season"],
                "running_sessions": w["running_sessions"],
                "strength_sessions": w["strength_sessions"],
                "mobility_sessions": w["mobility_sessions"],
                "key_workout": w["key_workout"],
            }
            for w in weeks
        ],
    }
    ask = (
        "请基于能力评估和近两周执行情况，输出 JSON："
        '{"roll_summary":"一段通俗滚动规划说明",'
        '"weeks":[{"week_index":1,"focus":"...","key_workout":"...","adaptation_note":"..."}]}。'
        "保持 13 周（week_index 1..13，含 W13 季节过渡周）与 3:1 减量节奏不变。"
    )
    try:
        data = adapter.chat_json(
            [
                {"role": "system", "content": _PLAN12W_SYSTEM},
                {"role": "user", "content": json.dumps(prompt, ensure_ascii=False) + "\n" + ask},
            ],
            model=llm_cfg.model_reasoning,
            max_tokens=8192,
            required_keys=("roll_summary", "weeks"),
        )
        by_idx = {
            int(item.get("week_index")): item
            for item in (data.get("weeks") or [])
            if isinstance(item, dict) and item.get("week_index") is not None
        }
        for w in weeks:
            patch = by_idx.get(int(w["week_index"]))
            if not patch:
                continue
            if patch.get("focus"):
                w["focus"] = str(patch["focus"])
            if patch.get("key_workout"):
                w["key_workout"] = str(patch["key_workout"])
            if patch.get("adaptation_note"):
                w["adaptation_note"] = str(patch["adaptation_note"])
        return weeks, str(data.get("roll_summary") or "已结合能力档案与近期负荷滚动更新 12 周计划")
    except Exception as exc:  # noqa: BLE001
        logger.warning("12周计划推理模型调用失败，回退本地确定性模板: %s", exc)
        return weeks, f"本地周期模板生成（推理模型回退：{type(exc).__name__}，已保障计划连续）"


def generate_plan12w(
    session: Session,
    settings: Settings,
    *,
    start_date: dt.date | None = None,
    goal_weights: dict[str, float] | None = None,
    night_shift_days: list[dt.date] | None = None,
    roll_from_previous: bool = True,
    use_llm: bool = True,
) -> Plan12Week:
    """生成或每周滚动更新 12 周计划，并同步产出 W1 / W2 精细周课表草稿。"""
    start = _monday_of(start_date or dt.date.today())
    weights = goal_weights or dict(DEFAULT_GOAL_WEIGHTS)
    nights_iso = {d.isoformat() for d in (night_shift_days or [])}
    profile = effective_training_profile(session, settings)

    # 1) 能力评估先行：缺失档案时自动先评估
    cap = latest_athlete_profile(session)
    if cap is None:
        cap = assess_athlete_capability(
            session, settings, as_of=start, use_llm=use_llm
        )

    # 2) 读取近期完成度与负荷状态决定起步频次与顺延说明
    adherence = _recent_adherence_summary(session, start) if roll_from_previous else {}
    loads_rows = load_range(session, start - dt.timedelta(days=56), start)
    loads = {r.date: float(r.combined or 0.0) for r in loads_rows}
    load_state = load_metrics_on(loads, start)

    recent_freq = float(
        ((cap.metrics_summary or {}).get("recent") or {}).get("weekly_avg_sessions") or 0.0
    )
    sessions_target = 5 if (recent_freq >= 4.0 or profile.weekly_days_max >= 5) else 4
    sessions_target = min(5, max(4, sessions_target))

    missed = int((adherence.get("counts") or {}).get("missed") or 0)
    comp_rate = adherence.get("completion_rate")
    adherence_note = ""
    if roll_from_previous and missed >= 2:
        sessions_target = 4
        adherence_note = (
            f"近两周有 {missed} 次缺练，本周顺延平稳起步（先保 2 跑 + 2 力），避免负荷骤增"
        )
    elif comp_rate is not None:
        pct = int(round(comp_rate * 100))
        adherence_note = f"近两周计划执行率 {pct}%，按每周 {sessions_target} 练（3:1 周期）推进"

    # 3) 生成 12 周宏观大纲（可由推理模型润色）
    weeks = build_macro_weeks(
        start,
        sessions_per_week=sessions_target,
        night_shift_days=nights_iso,
        adherence_note=adherence_note,
    )
    roll_summary = adherence_note or "基于最新个人运动能力档案生成 12 周滚动周期大纲"
    if use_llm:
        weeks, roll_summary = _maybe_refine_with_llm(
            session,
            settings,
            weeks,
            capability_dict=cap.model_dump(mode="json"),
            adherence=adherence,
            load_state=load_state,
        )

    strat = strategy_link(
        session, settings, start, start + dt.timedelta(days=7 * PLAN12W_WEEKS - 1)
    )

    # 4) 生成近 2 周（W1 & W2）精细 7 天课表草稿并做确定性安全检查（绝不自动上传佳明）
    for idx in (0, 1):
        ws = start + dt.timedelta(days=7 * idx)
        w_phase = weeks[idx]["phase"]
        w_days = build_week_days_template(
            ws,
            phase=w_phase,
            night_shift_days=nights_iso,
            sessions_target=sessions_target,
            profile=profile,
        )
        sports = [
            getattr(d.session.sport, "value", str(d.session.sport))
            for d in w_days
            if d.session is not None
        ]
        weeks[idx]["running_sessions"] = sum(1 for s in sports if s == "running")
        weeks[idx]["strength_sessions"] = sum(1 for s in sports if s == "strength")
        weeks[idx]["mobility_sessions"] = sum(1 for s in sports if s == "mobility")
        if not has_hard_block(check_plan(w_days)):
            _save_weekly_draft(session, ws, w_days, strat)

    plan = Plan12Week(
        start_date=start,
        weeks=weeks,
        goal_weights=weights,
        goal_priorities=list(DEFAULT_GOAL_PRIORITIES),
        capability_ref=cap.id,
        roll_summary=roll_summary,
        night_shift_days=sorted(night_shift_days or []),
        strategy=strat,
    )
    existing = session.exec(
        select(Plan12WeekRow)
        .where(Plan12WeekRow.start_date == start)
        .order_by(Plan12WeekRow.version.desc())  # type: ignore[attr-defined]
    ).first()
    next_version = (existing.version + 1) if existing is not None else 1
    session.add(
        Plan12WeekRow(
            start_date=start,
            payload=plan.model_dump(mode="json"),
            version=next_version,
        )
    )
    session.commit()
    audit(
        session,
        AuditCategory.PLAN_VERSION,
        ref=f"plan12w:{start.isoformat()}",
        detail={
            "op": "generate",
            "weeks": PLAN12W_WEEKS,
            "goal_weights": weights,
            "goal_priorities": list(DEFAULT_GOAL_PRIORITIES),
            "capability_ref": cap.id,
            "night_shift_days": sorted(nights_iso),
            "seasons": [w["season"] for w in weeks],
        },
        audit_dir=settings.audit_dir,
    )
    return plan
