"""计划服务 · 周计划生成/锁定/解锁/确认/传导（v4.5）。

职责分工：
- ``plan_upload``    —— Garmin 课程上传/排期/回读；
- ``plan12w_service`` —— 12+1 周真实滚动周期与蓝图动态排课引擎；
- 本模块              —— 周计划 CRUD、确定性安全校验、确认锁定/解锁与每日计划传导。
"""

from __future__ import annotations

import datetime as dt
import logging

from sqlmodel import Session, select

from app.config import Settings
from app.db.models import DailyPlanProposalRow, TrainingSessionRow, WeeklyPlanRow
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
)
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
from app.services.plan_context import strategy_link
from app.services.plan_upload import (
    reconcile_unknown,
    scheduled_on,
    upload_session,
)
from app.storage.audit_store import record as audit
from app.storage.config_store import effective_training_profile

logger = logging.getLogger("hs.services.plan")


def _plan_payload(plan: WeeklyPlan) -> dict:
    return {
        "week_start": plan.week_start.isoformat(),
        "days": [
            {
                "date": d.date.isoformat(),
                "weekday": d.weekday,
                "is_night_shift": d.is_night_shift,
                "session": (d.session.model_dump(mode="json") if d.session else None),
                "original_session": (
                    d.original_session.model_dump(mode="json") if d.original_session else None
                ),
                "note": d.note,
            }
            for d in plan.days
        ],
        "status": plan.status,
        "version": plan.version,
        "strategy": plan.strategy,
        "evaluation": (
            plan.evaluation.model_dump(mode="json")
            if isinstance(plan.evaluation, PlanEvaluation)
            else plan.evaluation
        ),
    }


def attach_plan_meta(session: Session, plan: WeeklyPlan) -> WeeklyPlan:
    """现算本周计划的结构化冲突、硬阻断与是否存在已确认版本（不落库）。"""
    rule_conflicts = check_plan(plan.days)
    plan.conflicts = [PlanConflict(**c.to_dict()) for c in rule_conflicts]
    plan.has_hard_block = has_hard_block(rule_conflicts)
    plan.has_confirmed_version = (
        plan.status == "confirmed"
        or latest_confirmed_weekly_plan(session, plan.week_start) is not None
    )
    return plan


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
    """落库用户编辑后的周计划（PUT /weekly/:weekStart）。已确认锁定态拒绝直接覆写。"""
    if plan.week_start.weekday() != 0:
        raise AppError(ErrorCode.VALIDATION, "week_start 必须是周一（D17）")
    cur = latest_weekly_plan(session, plan.week_start)
    if cur is not None and cur.status == "confirmed":
        raise AppError(
            ErrorCode.VALIDATION,
            "本周计划已锁定为最终计划，请先点击「修改训练计划」解锁后再编辑",
        )
    _save_weekly_plan(session, plan, status)
    return attach_plan_meta(session, plan)


def generate_weekly_plan(
    session: Session,
    week_start: dt.date,
    settings: Settings,
    *,
    night_shift_days: list[dt.date] | None = None,
    no_night_shift: bool = False,
) -> WeeklyPlan:
    """与 12 周计划完全共用同一套蓝图排课引擎生成单周草稿。"""
    if week_start.weekday() != 0:
        raise AppError(ErrorCode.VALIDATION, "week_start 必须是周一（D17）")

    cur = latest_weekly_plan(session, week_start)
    if cur is not None and cur.status == "confirmed":
        raise AppError(
            ErrorCode.VALIDATION,
            "本周已保存为最终计划，请先点击「修改训练计划」解锁后再重新生成",
        )

    week_end = week_start + dt.timedelta(days=6)
    p12 = latest_plan12w(session)

    # 合并夜班与无夜班声明（调用方未传时继承 12 周计划里已存且已「确定」锁定的排班声明）
    nights: set[dt.date] = set(night_shift_days or [])
    no_weeks: set[dt.date] = {week_start} if no_night_shift else set()
    confirmed_gate: set[dt.date] | None = None
    if not nights and not no_night_shift and p12 is not None:
        nights = {
            d
            for d in p12.night_shift_days
            if week_start <= d <= week_end
        }
        if week_start in set(p12.no_night_shift_weeks):
            no_weeks.add(week_start)
        confirmed_gate = set(p12.confirmed_schedule_weeks)

    if not is_week_schedule_declared(
        week_start,
        nights,
        no_weeks,
        confirmed_schedule_weeks=confirmed_gate,
    ):
        raise AppError(
            ErrorCode.VALIDATION,
            "请先勾选本周夜班排班（或「本周无夜班」）并点击「确定」锁定后再生成课表",
        )

    prof = effective_training_profile(session, settings)
    phase = "base"
    week_index = 1
    load_factor = 1.0
    season_weights: dict[str, float] | None = None
    if p12 is not None:
        hit = next((w for w in p12.weeks if w.week_start == week_start), None)
        if hit is not None:
            phase = hit.phase
            week_index = hit.week_index
            load_factor = float(hit.target_load_factor)
            season_weights = dict(hit.season_weights) if hit.season_weights else None

    as_of = min(dt.date.today(), week_end)
    if week_start < dt.date.today() - dt.timedelta(days=7):
        as_of = week_start
    _, signals, sessions_target, _ = collect_scheduling_signals(session, settings, as_of, prof)
    strat = strategy_link(session, settings, week_start, week_end)

    plan, outcome, tag = build_and_save_week_draft(
        session,
        week_start=week_start,
        phase=phase,
        week_index=week_index,
        load_factor=load_factor,
        night_shift_days=nights,
        no_night_shift_weeks=no_weeks,
        signals=signals,
        sessions_target=sessions_target,
        profile=prof,
        strategy=strat,
        season_weights=season_weights,
    )
    if plan is None:
        raise AppError(
            ErrorCode.VALIDATION,
            f"生成周计划草稿受阻（{tag}）",
        )
    session.commit()
    audit(
        session,
        AuditCategory.PLAN_VERSION,
        ref=f"weekly:{week_start.isoformat()}",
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


def unlock_weekly_plan(
    session: Session, week_start: dt.date, settings: Settings
) -> WeeklyPlan:
    """将已确认周计划解锁为草稿编辑态（追加新草稿版本，保留原 confirmed 版本供每日计划读取）。"""
    plan = latest_weekly_plan(session, week_start)
    if plan is None:
        raise AppError(ErrorCode.NOT_FOUND, f"周计划不存在: {week_start}")
    if plan.status != "confirmed":
        raise AppError(ErrorCode.VALIDATION, "当前周计划并非已确认状态，无需解锁")
    _save_weekly_plan(session, plan, "draft")
    audit(
        session,
        AuditCategory.PLAN_VERSION,
        ref=f"weekly:{week_start.isoformat()}",
        detail={"op": "unlock", "version": plan.version},
        audit_dir=settings.audit_dir,
    )
    return attach_plan_meta(session, plan)


def confirm_weekly_plan(session: Session, week_start: dt.date, settings: Settings) -> WeeklyPlan:
    """用户确认周计划最终版（draft/evaluated → confirmed），并立即传导刷新今日每日训练计划。"""
    plan = latest_weekly_plan(session, week_start)
    if plan is None:
        raise AppError(ErrorCode.NOT_FOUND, f"周计划不存在: {week_start}")
    if plan.status not in ("evaluated", "draft"):
        raise AppError(ErrorCode.VALIDATION, f"当前状态 {plan.status} 不可确认")

    blocks = [c for c in check_plan(plan.days) if c.hard_block]
    if blocks:
        raise AppError(
            ErrorCode.VALIDATION,
            f"计划存在 {len(blocks)} 项硬性安全阻断，无法保存为最终计划：{blocks[0].message}",
            detail={"hard_blocks": [c.to_dict() for c in blocks]},
        )

    _save_weekly_plan(session, plan, "confirmed")

    # 传导到每日训练计划：若本周包含今天，立即基于新确认的周计划刷新今日调课建议与当日课表
    today = dt.date.today()
    propagation_note: str | None = None
    if week_start <= today <= week_start + dt.timedelta(days=6):
        existing_prop = session.exec(
            select(DailyPlanProposalRow)
            .where(
                DailyPlanProposalRow.date == today,
                DailyPlanProposalRow.status != "superseded",
            )
            .order_by(DailyPlanProposalRow.created_at.desc())  # type: ignore[attr-defined]
        ).first()
        if (
            existing_prop is not None
            and existing_prop.status in ("confirmed", "kept_original")
            and existing_prop.garmin_workout_id is not None
        ):
            propagation_note = (
                "已保存为最终周计划；今日计划此前已确认并同步至佳明课程库，未静默覆盖"
                "（如需按新周计划更新，请在日报页重新生成今日建议）"
            )
        else:
            try:
                from app.services.daily_coach_service import generate_daily_proposal

                prop = generate_daily_proposal(session, today, settings, use_llm=False)
                if prop.proposed_session is None:
                    propagation_note = "已保存为最终周计划，并已同步今日为休息/恢复安排"
                else:
                    propagation_note = (
                        f"已保存为最终周计划，并已同步更新今日训练计划：{prop.proposed_session.name}"
                    )
            except Exception as exc:  # noqa: BLE001
                logger.warning("周计划确认后传导刷新今日计划失败 day=%s: %s", today, exc)
                propagation_note = "已保存为最终周计划（今日日报联动刷新异常，可在日报页手动刷新）"

    audit(
        session,
        AuditCategory.PLAN_VERSION,
        ref=f"weekly:{week_start.isoformat()}",
        detail={
            "op": "confirm",
            "version": plan.version,
            "propagation_note": propagation_note,
        },
        audit_dir=settings.audit_dir,
    )
    enriched = attach_plan_meta(session, plan)
    enriched.propagation_note = propagation_note
    return enriched


def sync_weekly_plan_to_garmin(
    session: Session, week_start: dt.date, settings: Settings
) -> WeeklySyncGarminResponse:
    """将已确认最终周计划中的所有训练课逐条同步至佳明课程库（拒绝同步草稿）。"""
    plan = latest_weekly_plan(session, week_start)
    if plan is None:
        raise AppError(ErrorCode.NOT_FOUND, f"周计划不存在: {week_start}")
    if plan.status != "confirmed":
        raise AppError(
            ErrorCode.VALIDATION,
            "请先点击「保存为最终计划」确认本周课表后，再同步至佳明课程库",
        )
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

    return WeeklySyncGarminResponse(
        week_start=week_start,
        synced_count=synced_count,
        items=items,
    )


__all__ = [
    "PLAN12W_WEEKS",
    "attach_plan_meta",
    "confirm_weekly_plan",
    "generate_plan12w",
    "generate_weekly_plan",
    "latest_confirmed_weekly_plan",
    "latest_plan12w",
    "latest_weekly_plan",
    "reconcile_unknown",
    "save_weekly_plan",
    "scheduled_on",
    "sync_weekly_plan_to_garmin",
    "unlock_weekly_plan",
    "update_plan12w_schedule",
    "upload_session",
]
