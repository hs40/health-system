"""故障恢复服务（登记、恢复前校验、一般故障自动恢复、重大故障显式确认与优化门禁）。"""

from __future__ import annotations

import datetime as dt
import uuid

from sqlmodel import Session, select

from app.config import Settings
from app.db.models import FaultRecoveryTaskRow
from app.domain.fault_classifier import RECOVERY_STEPS, classify_fault, needs_user_confirm
from app.domain.strategy_validator import DEPENDENCIES
from app.errors import AppError
from app.schemas.domain import FaultRecoveryTask
from app.schemas.enums import ErrorCode
from app.services.strategy_replay import load_metrics_available, run_strategy_validation
from app.storage.strategy_store import StrategyVersionStore


def _to_domain(row: FaultRecoveryTaskRow) -> FaultRecoveryTask:
    return FaultRecoveryTask(
        fault_id=row.fault_id, severity=row.severity, impact_scope=row.impact_scope,
        started_at=row.started_at, fix_measures=row.fix_measures, fixed_at=row.fixed_at,
        precheck_status=row.precheck_status, precheck_report=row.precheck_report or {},
        residual_risk=list(row.residual_risk or []), needs_user_confirm=row.needs_user_confirm,
        user_confirmed=row.user_confirmed, user_confirmed_at=row.user_confirmed_at,
        recovery_executed_at=row.recovery_executed_at, final_result=row.final_result,
    )


def _save(session: Session, row: FaultRecoveryTaskRow) -> FaultRecoveryTask:
    session.add(row)
    session.commit()
    session.refresh(row)
    return _to_domain(row)


def _require(session: Session, fault_id: str) -> FaultRecoveryTaskRow:
    if (row := session.get(FaultRecoveryTaskRow, fault_id)) is None:
        raise KeyError(f"故障恢复任务不存在: {fault_id}")
    return row


def report_fault(
    session: Session, *, kind: str, impact_scope: str = "", fix_measures: str = "",
    fault_id: str | None = None,
) -> FaultRecoveryTask:
    """登记故障并按严重度分类落库。"""
    severity = classify_fault(kind)
    return _save(
        session,
        FaultRecoveryTaskRow(
            fault_id=fault_id or uuid.uuid4().hex, severity=severity, impact_scope=impact_scope,
            started_at=dt.datetime.now(), fix_measures=fix_measures,
            needs_user_confirm=needs_user_confirm(severity),
            precheck_status="pending", final_result="reported",
        ),
    )


def _precheck(session: Session, settings: Settings) -> dict:
    active = StrategyVersionStore(session).get_active(strategy_type=settings.strategy_type)
    metrics = load_metrics_available(session)
    report = run_strategy_validation(
        session, settings, (active.payload if active else {}) or {},
        available_metrics=metrics if active else None, use_default_metrics=False,
    )
    strategy_ok = active is not None
    deps_ok = bool(metrics and all(m in metrics for m in DEPENDENCIES))
    safety_ok = (
        bool((active.safety_constraints or {}).get("hard_env_constraints", True))
        if active else False
    )
    return {
        "steps": list(RECOVERY_STEPS), "strategy_ok": strategy_ok, "deps_ok": deps_ok,
        "safety_ok": safety_ok, "runtime_validate_passed": report.passed,
        "detail": report.to_dict(),
        "passed": bool(strategy_ok and deps_ok and safety_ok and report.passed),
    }


def run_precheck(session: Session, settings: Settings, fault_id: str) -> FaultRecoveryTask:
    row = _require(session, fault_id)
    report = _precheck(session, settings)
    row.precheck_status = "passed" if report["passed"] else "failed"
    row.precheck_report = report
    row.final_result = "precheckPassed" if report["passed"] else "precheckFailed"
    if not report["passed"]:
        row.residual_risk = ["恢复前校验未通过，保持暂停优化"]
    return _save(session, row)


def confirm_recovery(
    session: Session, settings: Settings, fault_id: str, *, confirmed_by: str = "user"
) -> FaultRecoveryTask:
    del settings
    row = _require(session, fault_id)
    if row.precheck_status != "passed":
        raise AppError(
            ErrorCode.VALIDATION, f"恢复前校验未通过（{row.precheck_status}），不得恢复优化"
        )
    now = dt.datetime.now()
    row.user_confirmed, row.user_confirmed_at, row.recovery_executed_at = True, now, now
    row.final_result = f"recovered by {confirmed_by} at {now.isoformat()}"
    return _save(session, row)


def auto_recover_general(
    session: Session, settings: Settings, fault_id: str
) -> FaultRecoveryTask:
    row = _require(session, fault_id)
    if row.severity != "general":
        raise AppError(ErrorCode.RECOVERY_NEED_CONFIRM, "重大故障不可自动恢复，需用户确认")
    report = _precheck(session, settings)
    row.precheck_report = report
    if not report["passed"]:
        row.precheck_status, row.final_result = "failed", "autoRecoverFailed"
        return _save(session, row)
    row.precheck_status, row.recovery_executed_at = "passed", dt.datetime.now()
    row.final_result = "autoRecovered"
    return _save(session, row)


def optimize_allowed(session: Session, settings: Settings) -> tuple[bool, str]:
    del settings
    for row in session.exec(select(FaultRecoveryTaskRow)).all():
        if row.severity == "major" and not row.user_confirmed:
            return False, f"重大故障 {row.fault_id} 待用户确认，暂停优化"
    return True, "无阻断项"


def list_faults(session: Session, *, severity: str | None = None) -> list[FaultRecoveryTask]:
    stmt = select(FaultRecoveryTaskRow)
    if severity:
        stmt = stmt.where(FaultRecoveryTaskRow.severity == severity)
    rows = session.exec(
        stmt.order_by(FaultRecoveryTaskRow.started_at.desc())  # type: ignore[attr-defined]
    ).all()
    return [_to_domain(r) for r in rows]


def get_fault(session: Session, fault_id: str) -> FaultRecoveryTask | None:
    row = session.get(FaultRecoveryTaskRow, fault_id)
    return _to_domain(row) if row else None
