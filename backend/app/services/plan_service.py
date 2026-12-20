"""计划服务 · 周计划生成/锁定/解锁/确认/传导（v4.5）。"""

from __future__ import annotations

import datetime as dt
import logging

from sqlmodel import Session

from app.config import Settings
from app.domain.dates import local_today
from app.domain.plan_rules import check_plan, has_hard_block
from app.domain.prescription import complete_steps as _complete_steps
from app.domain.rule_registry import RISK_RULE_VERSION
from app.errors import AppError
from app.schemas.api import (
    PlanConflict,
    WeeklyPlan,
    WeeklySyncGarminItem,
    WeeklySyncGarminResponse,
)
from app.schemas.enums import AuditCategory, ErrorCode
from app.services.plan12w_service import (
    PLAN12W_WEEKS,
    build_and_save_week_draft,
    collect_scheduling_signals,
    generate_plan12w,
    is_week_schedule_declared,
    latest_confirmed_weekly_plan,
    latest_plan12w,
    update_plan12w_schedule,
)
from app.services.plan_context import (
    confirm_and_save_session,
    latest_active_proposal,
    save_weekly_version,
    strategy_link,
)
from app.services.plan_context import latest_weekly_plan as _latest_weekly
from app.services.plan_upload import reconcile_unknown, scheduled_on, upload_session
from app.storage.audit_store import record as audit
from app.storage.config_store import effective_training_profile

logger = logging.getLogger("hs.services.plan")


def latest_weekly_plan(session: Session, week_start: dt.date) -> WeeklyPlan | None:
    return _latest_weekly(session, week_start)


def attach_plan_meta(session: Session, plan: WeeklyPlan) -> WeeklyPlan:
    rule_conflicts = check_plan(plan.days)
    plan.conflicts = [PlanConflict(**c.to_dict()) for c in rule_conflicts]
    plan.has_hard_block = has_hard_block(rule_conflicts)
    plan.has_confirmed_version = (
        plan.status == "confirmed"
        or latest_confirmed_weekly_plan(session, plan.week_start) is not None
    )
    strat = dict(plan.strategy or {})
    strat["sse_rule_version"] = RISK_RULE_VERSION
    plan.strategy = strat
    return plan


def _require_monday(week_start: dt.date) -> None:
    if week_start.weekday() != 0:
        raise AppError(ErrorCode.VALIDATION, "week_start 必须是周一（D17）")


def _require_plan(session: Session, week_start: dt.date) -> WeeklyPlan:
    if (plan := latest_weekly_plan(session, week_start)) is None:
        raise AppError(ErrorCode.NOT_FOUND, f"周计划不存在: {week_start}")
    return plan


def _assert_not_confirmed(session: Session, week_start: dt.date, msg: str) -> None:
    if (cur := latest_weekly_plan(session, week_start)) is not None and cur.status == "confirmed":
        raise AppError(ErrorCode.VALIDATION, msg)


def _assert_no_hard_blocks(
    plan: WeeklyPlan, msg_prefix: str, *, include_count: bool = False
) -> None:
    blocks = [c for c in check_plan(plan.days) if c.hard_block]
    if blocks:
        lead = (
            f"{msg_prefix} {len(blocks)} 项硬性安全阻断，无法保存为最终计划"
            if include_count else msg_prefix
        )
        raise AppError(
            ErrorCode.VALIDATION, f"{lead}：{blocks[0].message}",
            detail={"hard_blocks": [c.to_dict() for c in blocks]},
        )


def save_weekly_plan(session: Session, plan: WeeklyPlan, status: str = "draft") -> WeeklyPlan:
    """落库用户编辑后的周计划；已确认锁定态拒绝直接覆写。"""
    _require_monday(plan.week_start)
    _assert_not_confirmed(
        session, plan.week_start, "本周计划已锁定为最终计划，请先点击「修改训练计划」解锁后再编辑"
    )
    save_weekly_version(session, plan, status)
    return attach_plan_meta(session, plan)


def generate_weekly_plan(
    session: Session, week_start: dt.date, settings: Settings,
    *, night_shift_days: list[dt.date] | None = None, no_night_shift: bool = False,
) -> WeeklyPlan:
    """与 12 周计划共用同一套蓝图排课引擎生成单周草稿。"""
    _require_monday(week_start)
    _assert_not_confirmed(
        session, week_start, "本周已保存为最终计划，请先点击「修改训练计划」解锁后再重新生成"
    )
    week_end, p12 = week_start + dt.timedelta(days=6), latest_plan12w(session)
    nights = set(night_shift_days or [])
    no_weeks = {week_start} if no_night_shift else set()
    confirmed_gate: set[dt.date] | None = None
    if not nights and not no_night_shift and p12 is not None:
        nights = {d for d in p12.night_shift_days if week_start <= d <= week_end}
        if week_start in set(p12.no_night_shift_weeks):
            no_weeks.add(week_start)
        confirmed_gate = set(p12.confirmed_schedule_weeks)

    if not is_week_schedule_declared(
        week_start, nights, no_weeks, confirmed_schedule_weeks=confirmed_gate
    ):
        raise AppError(
            ErrorCode.VALIDATION,
            "请先勾选本周夜班排班（或「本周无夜班」）并点击「确定」锁定后再生成课表",
        )

    prof = effective_training_profile(session, settings)
    phase, week_index, load_factor, season_weights = "base", 1, 1.0, None
    hit = next((w for w in p12.weeks if w.week_start == week_start), None) if p12 else None
    if hit is not None:
        phase, week_index, load_factor = hit.phase, hit.week_index, float(hit.target_load_factor)
        season_weights = dict(hit.season_weights) if hit.season_weights else None

    today = local_today(settings)
    as_of = week_start if week_start < today - dt.timedelta(days=7) else min(today, week_end)
    _, signals, sessions_target, _ = collect_scheduling_signals(session, settings, as_of, prof)
    strat = strategy_link(session, settings, week_start, week_end)

    plan, outcome, tag = build_and_save_week_draft(
        session, week_start=week_start, phase=phase, week_index=week_index,
        load_factor=load_factor, night_shift_days=nights, no_night_shift_weeks=no_weeks,
        signals=signals, sessions_target=sessions_target, profile=prof,
        strategy=strat, season_weights=season_weights,
    )
    if plan is None:
        raise AppError(ErrorCode.VALIDATION, f"生成周计划草稿受阻（{tag}）")
    session.commit()
    audit(
        session, AuditCategory.PLAN_VERSION, ref=f"weekly:{week_start.isoformat()}",
        detail={
            "op": "generate_deterministic",
            "phase": outcome.effective_phase if outcome else phase,
            "week_index": week_index,
            "load_factor": outcome.effective_load_factor if outcome else load_factor,
            "sessions_target": sessions_target,
            "night_shift_days": sorted(d.isoformat() for d in nights),
            "no_night_shift": week_start in no_weeks,
            "sessions": sum(1 for d in plan.days if d.session),
        },
        audit_dir=settings.audit_dir,
    )
    return attach_plan_meta(session, plan)


def unlock_weekly_plan(session: Session, week_start: dt.date, settings: Settings) -> WeeklyPlan:
    plan = _require_plan(session, week_start)
    if plan.status != "confirmed":
        raise AppError(ErrorCode.VALIDATION, "当前周计划并非已确认状态，无需解锁")
    save_weekly_version(session, plan, "draft")
    audit(
        session, AuditCategory.PLAN_VERSION, ref=f"weekly:{week_start.isoformat()}",
        detail={"op": "unlock", "version": plan.version}, audit_dir=settings.audit_dir,
    )
    return attach_plan_meta(session, plan)


def confirm_weekly_plan(session: Session, week_start: dt.date, settings: Settings) -> WeeklyPlan:
    """确认周计划最终版（draft/evaluated → confirmed），并立即传导刷新今日训练计划。"""
    plan = _require_plan(session, week_start)
    if plan.status not in ("evaluated", "draft"):
        raise AppError(ErrorCode.VALIDATION, f"当前状态 {plan.status} 不可确认")
    _assert_no_hard_blocks(plan, "计划存在", include_count=True)
    save_weekly_version(session, plan, "confirmed")

    today, propagation_note = local_today(settings), None
    if week_start <= today <= week_start + dt.timedelta(days=6):
        prop_prev = latest_active_proposal(session, today)
        if (
            prop_prev is not None
            and prop_prev.status in ("confirmed", "kept_original")
            and prop_prev.garmin_workout_id is not None
        ):
            propagation_note = (
                "已保存为最终周计划；今日计划此前已确认并同步至佳明课程库，未静默覆盖"
                "（如需按新周计划更新，请在日报页重新生成今日建议）"
            )
        else:
            try:
                from app.services.daily_coach_service import generate_daily_proposal

                prop = generate_daily_proposal(session, today, settings, use_llm=False)
                ps = prop.proposed_session
                propagation_note = (
                    "已保存为最终周计划，并已同步今日为休息/恢复安排"
                    if ps is None else f"已保存为最终周计划，并已同步更新今日训练计划：{ps.name}"
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("周计划确认后传导刷新今日计划失败 day=%s: %s", today, exc)
                propagation_note = "已保存为最终周计划（今日日报联动刷新异常，可在日报页手动刷新）"

    audit(
        session, AuditCategory.PLAN_VERSION, ref=f"weekly:{week_start.isoformat()}",
        detail={"op": "confirm", "version": plan.version, "propagation_note": propagation_note},
        audit_dir=settings.audit_dir,
    )
    enriched = attach_plan_meta(session, plan)
    enriched.propagation_note = propagation_note
    return enriched


def sync_weekly_plan_to_garmin(
    session: Session, week_start: dt.date, settings: Settings
) -> WeeklySyncGarminResponse:
    """将已确认最终周计划中的所有训练课逐条同步至佳明课程库（拒绝同步草稿）。"""
    plan = _require_plan(session, week_start)
    if plan.status != "confirmed":
        raise AppError(
            ErrorCode.VALIDATION, "请先点击「保存为最终计划」确认本周课表后，再同步至佳明课程库"
        )
    _assert_no_hard_blocks(plan, "计划存在硬性安全阻断，无法同步佳明")

    items: list[WeeklySyncGarminItem] = []
    synced_count = 0
    today = local_today(settings)
    for d in plan.days:
        if d.session is None:
            items.append(
                WeeklySyncGarminItem(date=d.date, status="rest", message="休息日，无需同步")
            )
            continue
        if d.date == today:
            prop = latest_active_proposal(session, today)
            if prop is not None and (
                prop.decision == "rest" or prop.status in ("confirmed", "kept_original")
            ):
                is_rest_prop = prop.decision == "rest"
                items.append(
                    WeeklySyncGarminItem(
                        date=d.date,
                        status="rest" if is_rest_prop else "skipped",
                        message=(
                            "今日已由当日门控设为休息日，保留状态未覆盖"
                            if is_rest_prop
                            else "今日已有已确认的当日调课，保留当日安排未覆盖"
                        ),
                    )
                )
                continue
        ts = confirm_and_save_session(session, d.session, d.date, upload_allowed=True)
        up = upload_session(session, ts.id, settings, schedule=False, force_update=True)
        synced_count += int(up.status == "uploaded")
        items.append(
            WeeklySyncGarminItem(
                date=d.date, session_id=ts.id, name=ts.name, status=up.status,
                garmin_workout_id=up.garmin_workout_id, message=up.message,
            )
        )
    return WeeklySyncGarminResponse(week_start=week_start, synced_count=synced_count, items=items)


__all__ = [
    "PLAN12W_WEEKS", "_complete_steps", "attach_plan_meta", "confirm_weekly_plan",
    "generate_plan12w", "generate_weekly_plan", "latest_confirmed_weekly_plan",
    "latest_plan12w", "latest_weekly_plan", "reconcile_unknown", "save_weekly_plan",
    "scheduled_on", "sync_weekly_plan_to_garmin", "unlock_weekly_plan",
    "update_plan12w_schedule", "upload_session",
]
