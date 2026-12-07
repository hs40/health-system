"""计划服务 · 12 周双层滚动确定性排课引擎（v4.2）。

设计要点：
1. **移除历史能力 AI 评估**：直接消费 ``capability_service.get_objective_fitness_snapshot`` 的
   纯确定性实时客观指标与当季策略权重，不调用大模型；
2. **严格遵循四季权重**：``season_policy.build_season_policy`` 驱动 4/5 练有氧与力量配比；
3. **疲劳闭环与天气联动**：真实透传 ``week_index``、``load_factor``、``acwr``、``tsb``、
   ``rest_days_streak`` 与 ``prefer_indoor_winter``，并严守「练2休1」与力量防失眠护栏；
4. **绝不静默写手表**：仅写本地草稿，等待用户在前端确认后再同步至佳明课程库。
"""

from __future__ import annotations

import datetime as dt
import logging
from typing import Any

from sqlmodel import Session, select

from app.config import Settings
from app.db.models import DailyReportRow, Plan12WeekRow, WeeklyPlanRow
from app.domain.dates import week_start as _monday_of
from app.domain.environment_rules import evaluate_environment
from app.domain.load.acwr import load_metrics_on
from app.domain.plan12w_templates import build_macro_weeks, build_week_days_template
from app.domain.plan_rules import check_plan, has_hard_block
from app.domain.season_policy import build_season_policy
from app.schemas.api import Plan12Week, WeeklyPlan
from app.schemas.enums import AuditCategory
from app.services.capability_service import get_objective_fitness_snapshot
from app.services.plan_context import strategy_link
from app.storage.audit_store import record as audit
from app.storage.config_store import effective_training_profile
from app.storage.derived_store import load_range
from app.storage.environment_store import get_environment

logger = logging.getLogger("hs.services.plan12w")

PLAN12W_WEEKS = 13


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


def _prefer_indoor_for_week(session: Session, week_start: dt.date) -> bool:
    """检查本周（首日/近7日）气象环境是否触发低温/雨雪转室内硬约束。"""
    for off in range(7):
        env = get_environment(session, week_start + dt.timedelta(days=off))
        if env is not None and env.available:
            dec = evaluate_environment(
                temp_c=env.temp_c,
                is_rain=env.is_rain,
                is_snow=env.is_snow,
                weather_available=env.available,
            )
            if dec.indoor_required:
                return True
    return False


def generate_plan12w(
    session: Session,
    settings: Settings,
    *,
    start_date: dt.date | None = None,
    goal_weights: dict[str, float] | None = None,
    night_shift_days: list[dt.date] | None = None,
    roll_from_previous: bool = True,
    use_llm: bool = False,
) -> Plan12Week:
    """纯确定性生成或每周滚动更新 12+1 周计划，并同步产出 W1 / W2 精细周课表草稿。"""
    _ = use_llm
    start = _monday_of(start_date or dt.date.today())
    policy = build_season_policy(start)
    weights = goal_weights or dict(policy.goal_weights)
    priorities = list(policy.long_term_priority)
    nights_iso = {d.isoformat() for d in (night_shift_days or [])}
    profile = effective_training_profile(session, settings)

    # 1) 实时读取客观体能与负荷状态（不使用大模型历史能力评估）
    snapshot = get_objective_fitness_snapshot(session, settings, as_of=start)
    adherence = _recent_adherence_summary(session, start) if roll_from_previous else {}
    loads_rows = load_range(session, start - dt.timedelta(days=56), start)
    loads = {r.date: float(r.combined or 0.0) for r in loads_rows}
    load_state = load_metrics_on(loads, start)

    recent_freq = float(
        ((snapshot.metrics_summary or {}).get("recent") or {}).get("weekly_avg_sessions") or 0.0
    )
    missed = int((adherence.get("counts") or {}).get("missed") or 0)
    comp_rate = adherence.get("completion_rate")
    acwr_val = load_state.get("acwr")

    # 2) 周频次判定：默认按 weekly_days_min（4 练主线），
    # 仅近况稳定 >=4.5 练且无缺练/不过载时开到 5 练
    if (
        profile.weekly_days_max >= 5
        and recent_freq >= 4.5
        and missed == 0
        and (acwr_val is None or float(acwr_val) < 1.25)
    ):
        sessions_target = 5
    else:
        sessions_target = min(5, max(4, profile.weekly_days_min))

    adherence_note = ""
    if roll_from_previous and missed >= 2:
        sessions_target = 4
        adherence_note = (
            f"近两周有 {missed} 次缺练，本周顺延平稳起步（严格 4 练练2休1），避免负荷骤增"
        )
    elif comp_rate is not None:
        pct = int(round(comp_rate * 100))
        adherence_note = (
            f"近两周计划执行率 {pct}%，按当季（{policy.season}）权重每周 {sessions_target} 练推进"
        )

    # 3) 确定性生成 12+1 周宏观大纲，并将缺失基准测试穿插进评估周（W4/W8/W12）与 W1
    weeks = build_macro_weeks(
        start,
        sessions_per_week=sessions_target,
        night_shift_days=nights_iso,
        adherence_note=adherence_note,
    )
    from app.services.benchmark_service import list_benchmarks

    rec_tests = list_benchmarks(session, settings=settings).get("recommended_tests") or []
    if rec_tests:
        test_names = "、".join(t["name"] for t in rec_tests[:2])
        for w in weeks:
            if w.get("evaluation_due") or w.get("week_index") == 1:
                base_note = str(w.get("adaptation_note") or "").strip()
                tag = f"自动基准补测建议：{test_names}"
                w["adaptation_note"] = f"{base_note}；{tag}" if base_note else tag
    roll_summary = (
        adherence_note
        or f"纯确定性科学排课（{policy.season}季权重 · 每周 {sessions_target} 练 · 练2休1防连练）"
    )

    strat = strategy_link(
        session, settings, start, start + dt.timedelta(days=7 * PLAN12W_WEEKS - 1)
    )

    # 4) 生成近 2 周（W1 & W2）精细 7 天课表草稿，完整透传疲劳闭环与环境约束
    for idx in (0, 1):
        ws = start + dt.timedelta(days=7 * idx)
        w_phase = weeks[idx]["phase"]
        prefer_indoor = _prefer_indoor_for_week(session, ws)
        w_days = build_week_days_template(
            ws,
            phase=w_phase,
            night_shift_days=nights_iso,
            sessions_target=sessions_target,
            profile=profile,
            week_index=idx + 1,
            load_factor=float(weeks[idx]["target_load_factor"]),
            acwr=float(acwr_val) if acwr_val is not None else None,
            tsb=float(load_state["tsb"]) if load_state.get("tsb") is not None else None,
            rest_days_streak=int(load_state.get("rest_days_streak") or 0),
            prefer_indoor_winter=prefer_indoor,
        )
        sports = [
            getattr(d.session.sport, "value", str(d.session.sport))
            for d in w_days
            if d.session is not None
        ]
        weeks[idx]["running_sessions"] = sum(
            1 for s in sports if s in ("running", "indoorCardio")
        )
        weeks[idx]["strength_sessions"] = sum(1 for s in sports if s == "strength")
        weeks[idx]["mobility_sessions"] = sum(1 for s in sports if s == "mobility")
        if not has_hard_block(check_plan(w_days, goal_weights=weeks[idx].get("season_weights"))):
            _save_weekly_draft(session, ws, w_days, strat)

    plan = Plan12Week(
        start_date=start,
        weeks=weeks,
        goal_weights=weights,
        goal_priorities=priorities,
        capability_ref=snapshot.id,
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
            "op": "generate_deterministic",
            "weeks": PLAN12W_WEEKS,
            "sessions_target": sessions_target,
            "goal_weights": weights,
            "goal_priorities": priorities,
            "capability_ref": snapshot.id,
            "night_shift_days": sorted(nights_iso),
            "seasons": [w["season"] for w in weeks],
        },
        audit_dir=settings.audit_dir,
    )
    return plan
