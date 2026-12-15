"""每日计划统一门禁（风险拦截 / 恢复日 / 数据质量 / 已确认周计划 / 上传拦截）。"""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass

from sqlmodel import Session, select

from app.config import Settings
from app.db.models import DailyReportRow, RiskAssessmentRow, TrainingSessionRow
from app.domain.dates import week_start as _week_start_of
from app.domain.quality import REQUIRED_METRICS, grade, may_generate_plan
from app.domain.risk import allows_recovery_day, blocks_generate, blocks_upload
from app.domain.training_profile import hr_zones_for
from app.errors import AppError
from app.schemas.domain import DailyReport, DataQualityReport, RiskAssessment, TrainingSession
from app.schemas.enums import (
    AuditCategory,
    DataState,
    ErrorCode,
    PriorityLevel,
    QualityLevel,
    Sport,
)
from app.services.plan_context import latest_plan12w, latest_weekly_plan
from app.services.reports.lifestyle_context import load_daily_lifestyle
from app.services.sse_bridge import evaluate_day_for_host
from app.storage import raw_store
from app.storage.audit_store import record as audit
from app.storage.standard_store import get_standard
from sse.schemas import DataTier, SportModality

logger = logging.getLogger("hs.services.daily_plan_gate")
_HIGH_RUN_KW = ("间歇", "节奏", "阈值", "Z3", "Z4", "Z5", "strides")
_HIGH_ZONES = ("Z3", "Z4", "Z5")


@dataclass(slots=True)
class DailyPlanGateResult:
    risk: RiskAssessment | None = None
    blocked_reason: str | None = None
    force_recovery_day: bool = False
    upload_blocked: bool = False


def resolve_daily_risk(session: Session, report: DailyReport) -> RiskAssessment | None:
    """读取当日风险评估（优先查 risk_assessment 表，无记录回退日报内嵌字段）。"""
    row = session.exec(
        select(RiskAssessmentRow).where(RiskAssessmentRow.date == report.date)
    ).first()
    if row is None:
        return report.risk
    tr, mi = row.triggered_rules, row.missing_inputs
    return RiskAssessment(
        date=row.date, priority=PriorityLevel(row.priority), data_state=DataState(row.data_state),
        triggered_rules=list(tr.get("rules", [])) if isinstance(tr, dict) else list(tr or []),
        reasons=list(report.risk.reasons) if (report.risk and report.risk.reasons) else [],
        evidence=row.evidence or {},
        missing_inputs=list(mi.get("items", [])) if isinstance(mi, dict) else list(mi or []),
        volume_halved=row.volume_halved, intensity_reduced=row.intensity_reduced,
        floored_at_recovery_template=row.floored_at_recovery_template,
        rule_version=row.rule_version, decided_at=row.decided_at,
    )


def _block(
    session: Session, settings: Settings, day: dt.date, risk: RiskAssessment | None, *,
    category: AuditCategory, reason: str, detail: dict, upload_blocked: bool = True,
) -> DailyPlanGateResult:
    audit(session, category, ref=day.isoformat(), detail=detail, audit_dir=settings.audit_dir)
    return DailyPlanGateResult(risk=risk, blocked_reason=reason, upload_blocked=upload_blocked)


def _live_quality(session: Session, day: dt.date) -> DataQualityReport:
    sd = get_standard(session, day)
    present = {
        m
        for m in REQUIRED_METRICS[QualityLevel.ADJUSTMENT]
        if sd is not None and getattr(sd, m, None) is not None
    }
    return grade(day, QualityLevel.ADJUSTMENT, present, conflicts=[], notes=[])


def _evaluate_live_gate(
    session: Session,
    day: dt.date,
    settings: Settings,
    live_q: DataQualityReport,
    *,
    require_confirmed_week: bool,
) -> DailyPlanGateResult:
    if not may_generate_plan(live_q):
        reason = "关键安全数据不足，不生成当天计划"
        return _block(
            session, settings, day, None, category=AuditCategory.RISK, reason=reason,
            detail={
                "op": "plan_blocked", "reason": reason,
                "quality_grade": live_q.grade.value, "quality_missing": live_q.missing,
            },
        )
    planned, night_today, night_yest, _ = week_day_context(session, day)
    planned_mod = (
        SportModality.STRENGTH
        if (planned is not None and planned.sport is Sport.STRENGTH)
        else SportModality.RUNNING
    )
    lifestyle = load_daily_lifestyle(session, day, settings)
    raw_spo2 = lifestyle.get("spo2_lowest")
    bridge = evaluate_day_for_host(
        session,
        day,
        settings,
        lifestyle=lifestyle,
        is_night_shift_today=bool(night_today or lifestyle.get("night_shift_today")),
        is_night_shift_yesterday=bool(night_yest or lifestyle.get("night_shift_prev")),
        alcohol_prev=bool(lifestyle.get("alcohol_prev")),
        spo2_lowest=int(raw_spo2) if raw_spo2 is not None else None,
        planned_modality=planned_mod,
    )
    has_wearable = bridge.readiness.data_tier is not DataTier.TIER_0_SUBJECTIVE_ONLY
    if has_wearable and bridge.host_priority is PriorityLevel.REST:
        return DailyPlanGateResult(force_recovery_day=True, upload_blocked=True)
    if require_confirmed_week and not latest_weekly_plan(
        session, _week_start_of(day), confirmed_only=True
    ):
        reason = "本周计划尚未保存为最终计划，暂不生成今日训练计划"
        return _block(
            session, settings, day, None, category=AuditCategory.PLAN_VERSION, reason=reason,
            detail={"op": "plan_awaiting_weekly_confirm", "reason": reason},
            upload_blocked=False,
        )
    return DailyPlanGateResult(
        upload_blocked=bool(has_wearable and bridge.host_priority is PriorityLevel.REDUCE),
    )


def evaluate_daily_plan_gate(
    session: Session, day: dt.date, settings: Settings,
    *, require_report: bool = False, require_confirmed_week: bool = False,
) -> DailyPlanGateResult:
    """执行每日计划统一前置门禁（风险红线 / 数据质量 / 已确认周计划 / 上传拦截）。"""
    live_q = _live_quality(session, day)
    row = session.exec(select(DailyReportRow).where(DailyReportRow.date == day)).first()
    if row is None:
        if require_report:
            raise AppError(ErrorCode.NOT_FOUND, f"日报不存在，无法生成计划: {day}")
        return _evaluate_live_gate(
            session, day, settings, live_q, require_confirmed_week=require_confirmed_week
        )

    report = DailyReport(**row.payload)
    # 若缓存日报生成时缺失的关键指标已在 StandardDaily 补齐（如 sleep_retry），改为实时评估防误锁
    if set(live_q.missing) < set(report.quality.missing):
        return _evaluate_live_gate(
            session, day, settings, live_q, require_confirmed_week=require_confirmed_week
        )

    risk = resolve_daily_risk(session, report)
    if risk is not None and allows_recovery_day(risk):
        return DailyPlanGateResult(risk=risk, force_recovery_day=True, upload_blocked=True)

    if risk is not None and blocks_generate(risk):
        ds = risk.data_state.value
        reason = f"休息判定（{ds} 态判定），不生成当天计划"
        logger.warning("拦截：%s 不生成计划（%s）", day, reason)
        return _block(
            session, settings, day, risk, category=AuditCategory.RISK, reason=reason,
            detail={
                "op": "plan_blocked", "reason": reason, "priority": risk.priority.value,
                "data_state": ds, "rules": risk.triggered_rules,
                "quality_grade": report.quality.grade.value,
                "quality_missing": report.quality.missing,
            },
        )

    if not may_generate_plan(report.quality):
        reason = "关键安全数据不足，不生成当天计划"
        return _block(
            session, settings, day, risk, category=AuditCategory.RISK, reason=reason,
            detail={
                "op": "plan_blocked", "reason": reason,
                "quality_grade": report.quality.grade.value,
                "quality_missing": report.quality.missing,
            },
        )

    if require_confirmed_week and not latest_weekly_plan(
        session, _week_start_of(day), confirmed_only=True
    ):
        reason = "本周计划尚未保存为最终计划，暂不生成今日训练计划"
        return _block(
            session, settings, day, risk, category=AuditCategory.PLAN_VERSION, reason=reason,
            detail={"op": "plan_awaiting_weekly_confirm", "reason": reason}, upload_blocked=False,
        )

    # P1/P2 在未人工确认前统一阻止直传（确认调整后由 confirm_daily_proposal 解锁 P2 上传）
    return DailyPlanGateResult(
        risk=risk,
        upload_blocked=bool(risk is not None and blocks_upload(risk)),
    )


def week_day_context(
    session: Session, day: dt.date
) -> tuple[TrainingSession | None, bool, bool, list[dict]]:
    """返回 (今日原计划, 今日是否夜班, 昨日是否夜班, 近4天缺练关键课列表)。"""
    week_days: dict[dt.date, object] = {}
    for ws in sorted({_week_start_of(day - dt.timedelta(days=4)), _week_start_of(day)}):
        if (wp := latest_weekly_plan(session, ws, confirmed_only=True)) is not None:
            for d in wp.days:
                week_days[d.date] = d

    today_e, yest_e = week_days.get(day), week_days.get(day - dt.timedelta(days=1))
    missed: list[dict] = []
    for k in range(1, 5):
        past_d = day - dt.timedelta(days=k)
        if (past_sess := getattr(week_days.get(past_d), "session", None)) is None:
            continue
        rep = session.exec(
            select(DailyReportRow).where(DailyReportRow.date == past_d + dt.timedelta(days=1))
        ).first()
        comp = (rep.payload or {}).get("yesterday_completion") if rep else None
        if comp and comp.get("status") == "missed":
            missed.append({
                "date": past_d.isoformat(), "name": past_sess.name,
                "sport": past_sess.sport.value, "duration_min": past_sess.duration_min,
                "target_hr_zone": past_sess.target_hr_zone,
            })
    return (
        getattr(today_e, "session", None),
        bool(getattr(today_e, "is_night_shift", False)),
        bool(getattr(yest_e, "is_night_shift", False)),
        missed,
    )


def yesterday_training_context(
    session: Session, day: dt.date, settings: Settings, prof
) -> tuple[str | None, bool]:
    """判定昨日实际运动类型（无记录则回退昨日课表）以及昨日是否为高强度跑。"""
    yest = day - dt.timedelta(days=1)
    acts = raw_store.read_raw_json(settings.raw_data_dir / "garmin", "activities", yest) or []
    z3 = next((z for z in hr_zones_for(prof) if z.name == "Z3"), None)
    z3_low = z3.low_bpm if z3 else 142

    if isinstance(acts, list) and acts:
        has_run = has_strength = high_run = False
        for a in acts:
            if not isinstance(a, dict):
                continue
            tk = str((a.get("activityType") or {}).get("typeKey") or "").lower()
            name, avg_hr = str(a.get("activityName") or ""), a.get("averageHR")
            if "strength" in tk:
                has_strength = True
            elif "run" in tk:
                has_run = True
                if (avg_hr is not None and float(avg_hr) >= z3_low) or any(
                    kw in name for kw in _HIGH_RUN_KW
                ):
                    high_run = True
        if has_strength:
            return Sport.STRENGTH.value, high_run
        if has_run:
            return Sport.RUNNING.value, high_run

    if (yest_s := session.get(TrainingSessionRow, f"session-{yest.isoformat()}")) is not None:
        z_str = str((yest_s.payload or {}).get("target_hr_zone") or "").upper()
        return yest_s.sport, yest_s.sport == Sport.RUNNING.value and z_str in _HIGH_ZONES

    if (wp := latest_weekly_plan(session, _week_start_of(yest), confirmed_only=True)) is not None:
        entry = next((d for d in wp.days if d.date == yest), None)
        if entry is not None and entry.session is not None:
            sp = entry.session.sport.value
            z_str = str(entry.session.target_hr_zone or "").upper()
            high_run = sp == Sport.RUNNING.value and (
                z_str in _HIGH_ZONES
                or any(isinstance(s, dict) and s.get("repeat") for s in entry.session.main)
            )
            return sp, high_run
    return None, False


def is_deload_week(session: Session, day: dt.date) -> bool:
    p12, ws = latest_plan12w(session), _week_start_of(day)
    return p12 is not None and any(w.week_start == ws and w.phase == "deload" for w in p12.weeks)
