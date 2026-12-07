"""计划服务 · 周计划生成/评估/确认（TB.1-TB.3 / REQ-PLAN-006）。

原 733 行单体已按职责拆分（ARCHITECTURE_REVIEW A.1.2）：

- ``plan_upload``   —— Garmin 课程上传/排期/回读（``upload_session`` /
  ``scheduled_on`` / ``reconcile_unknown``）；
- ``plan12w_service`` —— 12 周滚动计划（``generate_plan12w`` / ``latest_plan12w``）；
- 本模块 —— 周计划与上述两块的**兼容门面**，保持既有调用方
  ``from app.services.plan_service import ...`` 不变。

安全约束（REQ-RISK-003）：高风险或存在硬性拦截时**不上传计划**。
未知处理（REQ-TASK-004）：上传请求超时 → 状态记 ``unknown``，**不盲目重发**，
须先用 ``reconcile_unknown`` 回读 Garmin 端真实状态再决定。
"""

from __future__ import annotations

import datetime as dt
import json
import logging

from sqlmodel import Session, select

from app.adapters.llm import LlmAdapter
from app.config import Settings
from app.db.models import TrainingSessionRow, WeeklyPlanRow
from app.domain.load.acwr import load_metrics_on
from app.domain.plan12w_templates import build_week_days_template
from app.domain.plan_rules import check_plan, has_hard_block
from app.domain.prescription import complete_steps as _complete_steps
from app.errors import AppError
from app.schemas.api import (
    PlanConflict,
    PlanEvaluation,
    WeeklyPlan,
    WeeklySyncGarminItem,
    WeeklySyncGarminResponse,
)
from app.schemas.enums import (
    AuditCategory,
    ErrorCode,
    SessionStatus,
    Sport,
)
from app.services.capability_service import get_objective_fitness_snapshot
from app.services.plan12w_service import _prefer_indoor_for_week
from app.services.plan_context import baseline_desc, strategy_link
from app.storage.audit_store import record as audit
from app.storage.config_store import effective_training_profile
from app.storage.derived_store import all_latest_baselines, load_range

logger = logging.getLogger("hs.services.plan")

_SPORTS = {s.value: s for s in Sport}


# ============================================================
# 周计划（TB.1/TB.2/TB.3 / REQ-PLAN-006 / D17 / D18）
# ============================================================
WEEK_SYSTEM = (
    "你是一名训练计划助手。请为给定的一周（周一至周日）安排训练，"
    "遵守：默认每周 4–5 练（2–3 跑 + 2 力量，留足 2–3 天休息）；"
    "夜班当日可正常训练（建议 19:30 前完成），下夜班次日禁止安排高强度间歇或大重量力量；"
    "力量防失眠硬护栏：禁止连续两天安排力量，禁止高强度跑步（Z3+/间歇）次日紧接力量；"
    "力量日默认建议 19:30 前完成且组间休息 90–120 秒；"
    "高风险日不安排强度课；同一天只安排一次主要训练。"
    "不要给出医学诊断。输出必须是 JSON 对象。"
)


def _plan_payload(plan: WeeklyPlan) -> dict:
    return {
        "week_start": plan.week_start.isoformat(),
        "days": [
            {
                "date": d.date.isoformat(),
                "weekday": d.weekday,
                "is_night_shift": d.is_night_shift,
                "session": (d.session.model_dump(mode="json") if d.session else None),
                "note": d.note,
            }
            for d in plan.days
        ],
        "status": plan.status,
        "version": plan.version,
        "strategy": plan.strategy,
        # 最近一次评估随计划落库：刷新后仍能看到「已评估 / 被硬阻断」状态。
        # ``evaluation`` 在模型上是 ``PlanEvaluation``，落库前必须显式 dump，
        # 否则 JSON 列会拿到 pydantic 对象直接报 not JSON serializable。
        "evaluation": (
            plan.evaluation.model_dump(mode="json")
            if isinstance(plan.evaluation, PlanEvaluation)
            else plan.evaluation
        ),
    }


def latest_weekly_plan(session: Session, week_start: dt.date) -> WeeklyPlan | None:
    row = session.exec(
        select(WeeklyPlanRow)
        .where(WeeklyPlanRow.week_start == week_start)
        .order_by(WeeklyPlanRow.version.desc())  # type: ignore[attr-defined]
    ).first()
    return WeeklyPlan(**row.payload) if row else None


def _next_version(session: Session, week_start: dt.date) -> int:
    prev = session.exec(
        select(WeeklyPlanRow)
        .where(WeeklyPlanRow.week_start == week_start)
        .order_by(WeeklyPlanRow.version.desc())  # type: ignore[attr-defined]
    ).first()
    return (prev.version + 1) if prev else 1


def _save_weekly_plan(session: Session, plan: WeeklyPlan, status: str) -> None:
    """落库一份新的周计划版本（版本号由库内自增，保证 (week_start, version) 唯一）。"""
    plan.status = status
    plan.version = _next_version(session, plan.week_start)
    session.add(
        WeeklyPlanRow(
            week_start=plan.week_start,
            payload=_plan_payload(plan),
            status=status,
            version=plan.version,
        )
    )
    session.commit()


def save_weekly_plan(session: Session, plan: WeeklyPlan, status: str = "draft") -> WeeklyPlan:
    """落库用户编辑后的周计划（PUT /weekly/:weekStart）。"""
    if plan.week_start.weekday() != 0:
        raise AppError(ErrorCode.VALIDATION, "week_start 必须是周一（D17）")
    _save_weekly_plan(session, plan, status)
    return plan


def generate_weekly_plan(
    session: Session,
    week_start: dt.date,
    settings: Settings,
    *,
    night_shift_days: list[dt.date] | None = None,
) -> WeeklyPlan:
    """用新确定性科学排课引擎生成周计划草稿（已移除旧自由 LLM 排课）。"""
    if week_start.weekday() != 0:
        raise AppError(ErrorCode.VALIDATION, "week_start 必须是周一（D17）")
    nights = {d.isoformat() for d in (night_shift_days or [])}
    week_end = week_start + dt.timedelta(days=6)

    prof = effective_training_profile(session, settings)
    p12 = latest_plan12w(session)
    phase = "base"
    week_index = 1
    load_factor: float | None = None
    if p12 is not None:
        hit = next((w for w in p12.weeks if w.week_start == week_start), None)
        if hit is not None:
            phase = hit.phase
            week_index = hit.week_index
            load_factor = hit.target_load_factor

    loads_rows = load_range(session, week_start - dt.timedelta(days=56), week_start)
    loads = {r.date: float(r.combined or 0.0) for r in loads_rows}
    load_state = load_metrics_on(loads, week_start)
    snapshot = get_objective_fitness_snapshot(session, settings, as_of=week_start)
    recent_freq = float(
        ((snapshot.metrics_summary or {}).get("recent") or {}).get("weekly_avg_sessions") or 0.0
    )
    acwr_val = load_state.get("acwr")
    sessions_target = (
        5
        if (
            prof.weekly_days_max >= 5
            and recent_freq >= 4.5
            and (acwr_val is None or float(acwr_val) < 1.25)
        )
        else min(5, max(4, prof.weekly_days_min))
    )

    prefer_indoor = _prefer_indoor_for_week(session, week_start)
    plan_days = build_week_days_template(
        week_start,
        phase=phase,
        night_shift_days=nights,
        sessions_target=sessions_target,
        profile=prof,
        week_index=week_index,
        load_factor=load_factor,
        acwr=float(acwr_val) if acwr_val is not None else None,
        tsb=float(load_state["tsb"]) if load_state.get("tsb") is not None else None,
        rest_days_streak=int(load_state.get("rest_days_streak") or 0),
        prefer_indoor_winter=prefer_indoor,
    )

    plan = WeeklyPlan(week_start=week_start, days=plan_days, status="draft", version=1)
    plan.strategy = strategy_link(session, settings, week_start, week_end)
    _save_weekly_plan(session, plan, "draft")
    audit(
        session,
        AuditCategory.PLAN_VERSION,
        ref=f"weekly:{week_start.isoformat()}",
        detail={
            "op": "generate_deterministic",
            "phase": phase,
            "week_index": week_index,
            "sessions_target": sessions_target,
            "prefer_indoor_winter": prefer_indoor,
            "night_shift_days": sorted(nights),
            "sessions": sum(1 for d in plan_days if d.session),
        },
        audit_dir=settings.audit_dir,
    )
    return plan


def evaluate_weekly_plan(
    session: Session, week_start: dt.date, settings: Settings
) -> PlanEvaluation:
    """AI 评估周计划：findings / suggestions / conflicts / risk_notes（TB.3）。"""
    plan = latest_weekly_plan(session, week_start)
    if plan is None:
        raise AppError(ErrorCode.NOT_FOUND, f"周计划不存在: {week_start}")

    baselines = all_latest_baselines(session)
    llm = LlmAdapter(settings)
    base_desc = baseline_desc(baselines)
    ask = (
        "请输出 JSON：{\"findings\":[..],\"suggestions\":[..],"
        "\"conflicts\":[..],\"risk_notes\":[..]}"
    )
    messages = [
        {
            "role": "system",
            "content": (
                "你是训练计划审阅助手。请指出该周计划与恢复数据/基线的冲突、风险与改进建议。"
                "不给出医学诊断。输出必须是 JSON 对象。"
            ),
        },
        {
            "role": "user",
            "content": (
                f"周计划：{json.dumps(_plan_payload(plan), ensure_ascii=False)}\n"
                f"个人基线：{json.dumps(base_desc, ensure_ascii=False)}\n"
                f"{ask}"
            ),
        },
    ]
    data = llm.chat_json(messages, required_keys=("findings", "suggestions"))

    # 确定性安全规则（不依赖 LLM）：结构化冲突 + 硬性阻断判定。
    # 这是「安全边界」的唯一实现——前端据此禁用确认，确认接口再次校验。
    rule_conflicts = check_plan(plan.days)
    llm_conflicts = [
        PlanConflict(
            days=[],
            kind="goal_mismatch",  # LLM 冲突归入提示类，不参与阻断
            severity="warn",
            hard_block=False,
            message=str(x),
            source="ai",
        )
        for x in data.get("conflicts", [])
        if str(x).strip()
    ]
    structured = [PlanConflict(**c.to_dict()) for c in rule_conflicts] + llm_conflicts

    evaluation = PlanEvaluation(
        week_start=week_start,
        findings=[str(x) for x in data.get("findings", [])],
        suggestions=[str(x) for x in data.get("suggestions", [])],
        conflicts=[c.message for c in structured],
        structured_conflicts=structured,
        hard_block=has_hard_block(rule_conflicts),
        risk_notes=[str(x) for x in data.get("risk_notes", [])],
        evaluated_at=dt.datetime.now(),
    )
    plan.evaluation = evaluation.model_dump(mode="json")
    _save_weekly_plan(session, plan, "evaluated")
    audit(
        session,
        AuditCategory.PLAN_VERSION,
        ref=f"weekly:{week_start.isoformat()}",
        detail={"op": "evaluate", "evaluation": evaluation.model_dump(mode="json")},
        audit_dir=settings.audit_dir,
    )
    return evaluation


def confirm_weekly_plan(session: Session, week_start: dt.date, settings: Settings) -> WeeklyPlan:
    """用户确认周计划最终版（TB.3 状态机：evaluated → confirmed）。"""
    plan = latest_weekly_plan(session, week_start)
    if plan is None:
        raise AppError(ErrorCode.NOT_FOUND, f"周计划不存在: {week_start}")
    if plan.status not in ("evaluated", "draft"):
        raise AppError(ErrorCode.VALIDATION, f"当前状态 {plan.status} 不可确认")
    # 硬性安全边界：未通过确定性规则的计划不得确认生效——**不因用户确认而绕过**。
    blocks = [c for c in check_plan(plan.days) if c.hard_block]
    if blocks:
        raise AppError(
            ErrorCode.VALIDATION,
            f"计划存在 {len(blocks)} 项硬性安全阻断，无法保存为最终计划：{blocks[0].message}",
            detail={"hard_blocks": [c.to_dict() for c in blocks]},
        )
    _save_weekly_plan(session, plan, "confirmed")
    audit(
        session,
        AuditCategory.PLAN_VERSION,
        ref=f"weekly:{week_start.isoformat()}",
        detail={"op": "confirm", "version": plan.version},
        audit_dir=settings.audit_dir,
    )
    return plan


def sync_weekly_plan_to_garmin(
    session: Session, week_start: dt.date, settings: Settings
) -> WeeklySyncGarminResponse:
    """将周计划中的所有训练课逐条同步至佳明课程库（不排手表日历、不删旧课程）。"""
    plan = latest_weekly_plan(session, week_start)
    if plan is None:
        raise AppError(ErrorCode.NOT_FOUND, f"周计划不存在: {week_start}")
    blocks = [c for c in check_plan(plan.days) if c.hard_block]
    if blocks:
        raise AppError(
            ErrorCode.VALIDATION,
            f"计划存在硬性安全阻断，无法同步佳明：{blocks[0].message}",
            detail={"hard_blocks": [c.to_dict() for c in blocks]},
        )

    items: list[WeeklySyncGarminItem] = []
    synced_count = 0
    for d in plan.days:
        if d.session is None:
            items.append(
                WeeklySyncGarminItem(
                    date=d.date,
                    status="rest",
                    message="休息日，无需同步",
                )
            )
            continue
        ts = _complete_steps(
            d.session.model_copy(
                update={
                    "id": f"session-{d.date.isoformat()}",
                    "date": d.date,
                    "status": SessionStatus.CONFIRMED,
                    "upload_allowed": True,
                }
            )
        )
        existing = session.get(TrainingSessionRow, ts.id)
        if existing is None:
            session.add(
                TrainingSessionRow(
                    id=ts.id,
                    date=ts.date,
                    sport=ts.sport.value,
                    name=ts.name,
                    payload=ts.model_dump(mode="json"),
                    status=ts.status.value,
                )
            )
        else:
            existing.sport = ts.sport.value
            existing.name = ts.name
            existing.payload = ts.model_dump(mode="json")
            existing.status = ts.status.value
            session.add(existing)
        session.commit()

        up = upload_session(session, ts.id, settings, schedule=False, force_update=True)
        if up.status == "uploaded":
            synced_count += 1
        items.append(
            WeeklySyncGarminItem(
                date=d.date,
                session_id=ts.id,
                name=ts.name,
                status=up.status,
                garmin_workout_id=up.garmin_workout_id,
                message=up.message,
            )
        )

    if plan.status != "confirmed":
        _save_weekly_plan(session, plan, "confirmed")
    return WeeklySyncGarminResponse(
        week_start=week_start,
        synced_count=synced_count,
        items=items,
    )


# ============================================================
# 兼容导出：既有调用方从 plan_service 导入，拆分后保持不变
# ============================================================
from app.services.plan12w_service import (  # noqa: E402
    PLAN12W_WEEKS,
    generate_plan12w,
    latest_plan12w,
)
from app.services.plan_upload import (  # noqa: E402
    reconcile_unknown,
    scheduled_on,
    upload_session,
)

__all__ = [
    "PLAN12W_WEEKS",
    "confirm_weekly_plan",
    "evaluate_weekly_plan",
    "generate_plan12w",
    "generate_weekly_plan",
    "latest_plan12w",
    "latest_weekly_plan",
    "reconcile_unknown",
    "save_weekly_plan",
    "scheduled_on",
    "upload_session",
]
