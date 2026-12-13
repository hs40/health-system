"""每日计划统一门禁（风险拦截 / 恢复日 / 数据质量 / 已确认周计划 / 上传拦截）。

供 ``daily_coach_service`` 唯一每日计划引擎与 ``coach_service.build_today_plan`` 薄包装共用，
彻底消除旧路径与新路径两套门禁不一致的问题。
"""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass

from sqlmodel import Session, select

from app.config import Settings
from app.db.models import (
    DailyReportRow,
    Plan12WeekRow,
    RiskAssessmentRow,
    TrainingSessionRow,
    WeeklyPlanRow,
)
from app.domain.dates import week_start as _week_start_of
from app.domain.quality import may_generate_plan
from app.domain.risk import allows_recovery_day, blocks_generate, blocks_upload
from app.domain.training_profile import hr_zones_for
from app.errors import AppError
from app.schemas.api import Plan12Week, WeeklyPlan
from app.schemas.domain import DailyReport, RiskAssessment, TrainingSession
from app.schemas.enums import AuditCategory, DataState, ErrorCode, PriorityLevel, Sport
from app.services.plan12w_service import latest_confirmed_weekly_plan
from app.storage import raw_store
from app.storage.audit_store import record as audit

logger = logging.getLogger("hs.services.daily_plan_gate")


@dataclass(slots=True)
class DailyPlanGateResult:
    """每日计划前置门禁判定结果。"""

    risk: RiskAssessment | None = None
    blocked_reason: str | None = None
    force_recovery_day: bool = False
    upload_blocked: bool = False


def resolve_daily_risk(session: Session, report: DailyReport) -> RiskAssessment | None:
    """读取当日风险评估（优先查 ``risk_assessment`` 表，无记录则回退日报内嵌字段）。"""
    row = session.exec(
        select(RiskAssessmentRow).where(RiskAssessmentRow.date == report.date)
    ).first()
    if row is not None:
        return RiskAssessment(
            date=row.date,
            priority=PriorityLevel(row.priority),
            data_state=DataState(row.data_state),
            triggered_rules=list(row.triggered_rules or []),
            reasons=list(row.reasons or []),
            rule_version=row.rule_version,
        )
    return report.risk


def evaluate_daily_plan_gate(
    session: Session,
    day: dt.date,
    settings: Settings,
    *,
    require_report: bool = False,
    require_confirmed_week: bool = False,
) -> DailyPlanGateResult:
    """执行每日计划统一前置门禁（风险红线 / 数据质量 / 已确认周计划 / 上传拦截）。"""
    row = session.exec(select(DailyReportRow).where(DailyReportRow.date == day)).first()
    if row is None:
        if require_report:
            raise AppError(ErrorCode.NOT_FOUND, f"日报不存在，无法生成计划: {day}")
        return DailyPlanGateResult()

    report = DailyReport(**row.payload)
    risk = resolve_daily_risk(session, report)
    priority = risk.priority.value if risk else "P4"
    data_state = risk.data_state.value if risk else "C"
    rules = risk.triggered_rules if risk else []

    if risk is not None and allows_recovery_day(risk):
        return DailyPlanGateResult(
            risk=risk,
            force_recovery_day=True,
            upload_blocked=True,
        )

    if risk is not None and blocks_generate(risk):
        reason = f"休息判定（{data_state} 态判定），不生成当天计划"
        audit(
            session,
            AuditCategory.RISK,
            ref=day.isoformat(),
            detail={
                "op": "plan_blocked",
                "reason": reason,
                "priority": priority,
                "data_state": data_state,
                "rules": rules,
                "quality_grade": report.quality.grade.value,
                "quality_missing": report.quality.missing,
            },
            audit_dir=settings.audit_dir,
        )
        logger.warning("拦截：%s 不生成计划（%s）", day, reason)
        return DailyPlanGateResult(risk=risk, blocked_reason=reason, upload_blocked=True)

    if not may_generate_plan(report.quality):
        reason = "关键安全数据不足，不生成当天计划"
        audit(
            session,
            AuditCategory.RISK,
            ref=day.isoformat(),
            detail={
                "op": "plan_blocked",
                "reason": reason,
                "quality_grade": report.quality.grade.value,
                "quality_missing": report.quality.missing,
            },
            audit_dir=settings.audit_dir,
        )
        return DailyPlanGateResult(risk=risk, blocked_reason=reason, upload_blocked=True)

    week_confirmed = latest_confirmed_weekly_plan(session, _week_start_of(day)) is not None
    if require_confirmed_week and not week_confirmed:
        reason = "本周计划尚未保存为最终计划，暂不生成今日训练计划"
        audit(
            session,
            AuditCategory.PLAN_VERSION,
            ref=day.isoformat(),
            detail={"op": "plan_awaiting_weekly_confirm", "reason": reason},
            audit_dir=settings.audit_dir,
        )
        return DailyPlanGateResult(risk=risk, blocked_reason=reason)

    return DailyPlanGateResult(
        risk=risk,
        upload_blocked=bool(risk is not None and blocks_upload(risk)),
    )


def week_day_context(
    session: Session, day: dt.date
) -> tuple[TrainingSession | None, bool, bool, list[dict]]:
    """返回 (今日原计划, 今日是否夜班, 昨日是否夜班, 近4天缺练关键课列表)。"""
    ws_today = _week_start_of(day)
    ws_prev = _week_start_of(day - dt.timedelta(days=4))
    week_days_map: dict[dt.date, object] = {}
    for ws in sorted({ws_prev, ws_today}):
        row = session.exec(
            select(WeeklyPlanRow)
            .where(
                WeeklyPlanRow.week_start == ws,
                WeeklyPlanRow.status == "confirmed",
            )
            .order_by(WeeklyPlanRow.version.desc())  # type: ignore[attr-defined]
        ).first()
        if row is not None:
            wp = WeeklyPlan(**row.payload)
            for d in wp.days:
                week_days_map[d.date] = d

    today_entry: object = week_days_map.get(day)
    yest_entry: object = week_days_map.get(day - dt.timedelta(days=1))
    planned = getattr(today_entry, "session", None)
    night_today = bool(getattr(today_entry, "is_night_shift", False))
    night_yest = bool(getattr(yest_entry, "is_night_shift", False))

    missed: list[dict] = []
    for k in range(1, 5):
        past_d = day - dt.timedelta(days=k)
        past_entry: object = week_days_map.get(past_d)
        past_sess = getattr(past_entry, "session", None)
        if past_sess is None:
            continue
        rep_row = session.exec(
            select(DailyReportRow).where(DailyReportRow.date == past_d + dt.timedelta(days=1))
        ).first()
        comp = (rep_row.payload or {}).get("yesterday_completion") if rep_row else None
        if comp and comp.get("status") == "missed":
            missed.append(
                {
                    "date": past_d.isoformat(),
                    "name": past_sess.name,
                    "sport": past_sess.sport.value,
                    "duration_min": past_sess.duration_min,
                    "target_hr_zone": past_sess.target_hr_zone,
                }
            )
    return planned, night_today, night_yest, missed


def yesterday_training_context(
    session: Session,
    day: dt.date,
    settings: Settings,
    prof,
) -> tuple[str | None, bool]:
    """判定昨日实际运动类型（若无活动记录则回退昨日课表），以及昨日是否为高强度跑。"""
    yest = day - dt.timedelta(days=1)
    garmin_root = settings.raw_data_dir / "garmin"
    acts = raw_store.read_raw_json(garmin_root, "activities", yest) or []
    z3_bounds = next((z for z in hr_zones_for(prof) if z.name == "Z3"), None)
    z3_low = z3_bounds.low_bpm if z3_bounds else 142

    if isinstance(acts, list) and acts:
        has_run = False
        has_strength = False
        high_run = False
        for a in acts:
            if not isinstance(a, dict):
                continue
            tk = str((a.get("activityType") or {}).get("typeKey") or "").lower()
            name = str(a.get("activityName") or "")
            avg_hr = a.get("averageHR")
            if "strength" in tk:
                has_strength = True
            elif "run" in tk:
                has_run = True
                if (avg_hr is not None and float(avg_hr) >= z3_low) or any(
                    kw in name for kw in ("间歇", "节奏", "阈值", "Z3", "Z4", "Z5", "strides")
                ):
                    high_run = True
        if has_strength:
            return Sport.STRENGTH.value, high_run
        if has_run:
            return Sport.RUNNING.value, high_run

    yest_session = session.get(TrainingSessionRow, f"session-{yest.isoformat()}")
    if yest_session is not None:
        sp = yest_session.sport
        z_str = str((yest_session.payload or {}).get("target_hr_zone") or "").upper()
        high_run = sp == Sport.RUNNING.value and z_str in ("Z3", "Z4", "Z5")
        return sp, high_run

    ws_yest = _week_start_of(yest)
    wp_row = session.exec(
        select(WeeklyPlanRow)
        .where(
            WeeklyPlanRow.week_start == ws_yest,
            WeeklyPlanRow.status == "confirmed",
        )
        .order_by(WeeklyPlanRow.version.desc())  # type: ignore[attr-defined]
    ).first()
    if wp_row is not None:
        wp = WeeklyPlan(**wp_row.payload)
        entry = next((d for d in wp.days if d.date == yest), None)
        if entry is not None and entry.session is not None:
            sp = entry.session.sport.value
            z_str = str(entry.session.target_hr_zone or "").upper()
            high_run = sp == Sport.RUNNING.value and (
                z_str in ("Z3", "Z4", "Z5")
                or any(isinstance(s, dict) and s.get("repeat") for s in entry.session.main)
            )
            return sp, high_run
    return None, False


def is_deload_week(session: Session, day: dt.date) -> bool:
    row = session.exec(
        select(Plan12WeekRow).order_by(  # type: ignore[attr-defined]
            Plan12WeekRow.start_date.desc(), Plan12WeekRow.version.desc()
        )
    ).first()
    if row is None:
        return False
    p12 = Plan12Week(**row.payload)
    ws = _week_start_of(day)
    return any(w.week_start == ws and w.phase == "deload" for w in p12.weeks)
