"""报告落库与审计（日/周/月三份报告）。"""

from __future__ import annotations

from sqlmodel import Session, select

from app.config import Settings
from app.db.models import DailyReportRow, MonthlyReportRow, RiskAssessmentRow, WeeklyReportRow
from app.domain.risk import blocks_generate, blocks_upload
from app.schemas.api import MonthlyReport, WeeklyReport
from app.schemas.domain import DailyReport
from app.schemas.enums import AuditCategory
from app.storage.audit_store import record as audit


def _upsert_report_row(session: Session, model_cls, key_field: str, key_val, payload: dict) -> int:
    col = getattr(model_cls, key_field)
    existing = session.exec(select(model_cls).where(col == key_val)).first()
    if existing is None:
        session.add(model_cls(**{key_field: key_val, "payload": payload, "version": 1}))
        return 1
    existing.payload, existing.version = payload, existing.version + 1
    session.add(existing)
    return existing.version


def _persist(session: Session, report: DailyReport, settings: Settings) -> None:
    version = _upsert_report_row(
        session, DailyReportRow, "date", report.date, report.model_dump(mode="json")
    )
    r = report.risk
    risk_row = session.exec(
        select(RiskAssessmentRow).where(RiskAssessmentRow.date == report.date)
    ).first()
    data = {
        "priority": r.priority.value, "data_state": r.data_state.value,
        "triggered_rules": {"rules": r.triggered_rules}, "evidence": r.evidence,
        "missing_inputs": {"items": r.missing_inputs},
        "volume_halved": r.volume_halved, "intensity_reduced": r.intensity_reduced,
        "floored_at_recovery_template": r.floored_at_recovery_template,
        "rule_version": r.rule_version,
    }
    if risk_row is None:
        session.add(RiskAssessmentRow(date=report.date, **data))
    else:
        for k, v in data.items():
            setattr(risk_row, k, v)
        session.add(risk_row)
    session.commit()

    ref = report.date.isoformat()
    audit(
        session, AuditCategory.RISK, ref=ref,
        detail={
            "priority": r.priority.value, "data_state": r.data_state.value,
            "triggered_rules": r.triggered_rules, "missing_inputs": r.missing_inputs,
            "rule_version": r.rule_version,
            "blocks_generate": blocks_generate(r), "blocks_upload": blocks_upload(r),
        },
        audit_dir=settings.audit_dir,
    )
    audit(
        session, AuditCategory.CALCULATION, ref=ref,
        detail={"report_version": version, "quality": report.quality.grade.value},
        audit_dir=settings.audit_dir,
    )


def _persist_period(
    session: Session, model_cls, key_field: str, key_val, report,
    kind: str, ref: str, settings: Settings,
) -> None:
    version = _upsert_report_row(
        session, model_cls, key_field, key_val, report.model_dump(mode="json")
    )
    session.commit()
    audit(
        session, AuditCategory.CALCULATION, ref=ref,
        detail={"report": kind, "version": version}, audit_dir=settings.audit_dir,
    )


def _persist_weekly(session: Session, report: WeeklyReport, settings: Settings) -> None:
    _persist_period(
        session, WeeklyReportRow, "week_start", report.week_start,
        report, "weekly", f"weekly:{report.week_start.isoformat()}", settings,
    )


def _persist_monthly(session: Session, report: MonthlyReport, settings: Settings) -> None:
    _persist_period(
        session, MonthlyReportRow, "month", report.month,
        report, "monthly", f"monthly:{report.month}", settings,
    )
