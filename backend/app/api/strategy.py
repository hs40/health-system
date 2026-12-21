"""策略版本接口：版本列表、详情、优化、校验、恢复、对比与事件。"""

from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Query
from sqlmodel import Session

from app.config import Settings, get_settings
from app.db.session import get_session
from app.domain.strategy_diff import diff_versions
from app.errors import AppError
from app.schemas.api import (
    StrategyEventListResponse,
    StrategyListResponse,
    StrategyOptimizeRequest,
    StrategyResponse,
    StrategyRestoreRequest,
)
from app.schemas.domain import StrategyDiff, StrategyEvent, StrategyVersion
from app.schemas.enums import ErrorCode, StrategyChangeType, StrategyStatus
from app.services import strategy_service
from app.services.recovery_service import optimize_allowed
from app.storage.strategy_store import StrategyVersionStore

router = APIRouter(prefix="/strategy", tags=["strategy"])


def _to_domain(row) -> StrategyVersion:  # noqa: ANN001
    return StrategyVersion(
        strategy_version_id=row.strategy_version_id,
        strategy_type=row.strategy_type,
        version_number=row.version_number,
        status=StrategyStatus(row.status),
        change_type=StrategyChangeType(row.change_type),
        parent_version_id=row.parent_version_id,
        created_at=row.created_at,
        effective_at=row.effective_at,
        created_by=row.created_by,
        change_reason=row.change_reason,
        evidence_summary=row.evidence_summary,
        expected_effect=row.expected_effect,
        actual_effect=row.actual_effect,
        payload=row.payload or {},
        applicability_conditions=row.applicability_conditions or {},
        safety_constraints=row.safety_constraints or {},
        validation_status=row.validation_status,
        validation_result=row.validation_result or {},
        limitations=list(row.limitations or []),
        immutable=row.immutable,
    )


def _to_response(row) -> StrategyResponse:  # noqa: ANN001
    return StrategyResponse(**_to_domain(row).model_dump())


def _created_day(row) -> dt.date:  # noqa: ANN001
    return row.created_at.date() if isinstance(row.created_at, dt.datetime) else row.created_at


@router.get("/current", response_model=StrategyResponse)
def current(
    type: str | None = Query(default=None),  # noqa: A002
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> StrategyResponse:
    """当前有效策略（未传 type 时默认使用 settings.strategy_type，无则初始化）。"""
    row = strategy_service.current(session, settings, strategy_type=type)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, "无有效策略版本")
    return _to_response(row)


@router.get("/versions", response_model=StrategyListResponse)
def list_versions(
    type: str = Query(default="season"),  # noqa: A002
    status: str | None = Query(default=None),
    change_type: str | None = Query(default=None),
    start: dt.date | None = Query(default=None),
    end: dt.date | None = Query(default=None),
    reason_contains: str | None = Query(default=None),
    effect_contains: str | None = Query(default=None),
    session: Session = Depends(get_session),
) -> StrategyListResponse:
    rows = StrategyVersionStore(session).list_versions(strategy_type=type, status=status)
    if change_type:
        rows = [r for r in rows if r.change_type == change_type]
    if start is not None:
        rows = [r for r in rows if _created_day(r) >= start]
    if end is not None:
        rows = [r for r in rows if _created_day(r) <= end]
    if reason_contains:
        rows = [r for r in rows if reason_contains in (r.change_reason or "")]
    if effect_contains:
        rows = [
            r for r in rows
            if effect_contains in (r.actual_effect or "")
            or effect_contains in (r.expected_effect or "")
        ]
    return StrategyListResponse(versions=[_to_domain(r) for r in rows])


@router.get("/versions/{version_id}", response_model=StrategyResponse)
def get_version(version_id: str, session: Session = Depends(get_session)) -> StrategyResponse:
    row = StrategyVersionStore(session).get_version(version_id)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, f"策略版本不存在: {version_id}")
    return _to_response(row)


@router.post("/optimize", response_model=StrategyResponse)
def optimize(
    payload: StrategyOptimizeRequest,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> StrategyResponse:
    """AI 优化生成候选（校验后置 verified / 未通过置 invalid）。"""
    allowed, why = optimize_allowed(session, settings)
    if not allowed:
        raise AppError(ErrorCode.STRATEGY_OPTIMIZE_PAUSED, why)
    res = strategy_service.optimize(
        session,
        settings,
        payload=payload.payload,
        change_reason=payload.change_reason,
        evidence_summary=payload.evidence_summary,
        expected_effect=payload.expected_effect,
    )
    return _to_response(StrategyVersionStore(session).get_version(res.version_id))


@router.post("/{version_id}/validate", response_model=StrategyResponse)
def validate(
    version_id: str,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> StrategyResponse:
    """对指定候选执行完整运行校验（重新校验）。"""
    return _to_response(strategy_service.validate_version(session, settings, version_id))


@router.post("/{version_id}/restore", response_model=StrategyResponse)
def restore(
    version_id: str,
    payload: StrategyRestoreRequest,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    """手动恢复历史策略（产生新版本，不删后续版本、不重算旧报告）。"""
    row = strategy_service.restore_version(session, settings, version_id, reason=payload.reason)
    return _to_response(row)


@router.get("/diff", response_model=StrategyDiff)
def diff(
    from_id: str = Query(...),  # noqa: B008
    to_id: str = Query(...),  # noqa: B008
    session: Session = Depends(get_session),
) -> StrategyDiff:
    """两个版本的三层差异比较：摘要 / 关键差异 / 完整差异。"""
    store = StrategyVersionStore(session)
    a, b = store.get_version(from_id), store.get_version(to_id)
    if a is None or b is None:
        raise AppError(ErrorCode.NOT_FOUND, f"策略版本不存在: {from_id if a is None else to_id}")
    return StrategyDiff(
        **diff_versions(
            _to_domain(a).model_dump(mode="json"), _to_domain(b).model_dump(mode="json")
        )
    )


@router.get("/events", response_model=StrategyEventListResponse)
def list_events(
    type: str | None = Query(default=None),  # noqa: A002
    session: Session = Depends(get_session),
) -> StrategyEventListResponse:
    rows = StrategyVersionStore(session).list_events(event_type=type)
    events = [
        StrategyEvent(
            event_id=r.event_id,
            event_type=r.event_type,
            triggered_at=r.triggered_at,
            current_version_id=r.current_version_id,
            target_version_id=r.target_version_id,
            task_id=r.task_id,
            trigger_reason=r.trigger_reason,
            steps=list(r.steps or []),
            validation_result=r.validation_result or {},
            failure_reason=r.failure_reason,
            risk_state=r.risk_state,
            notify_status=r.notify_status,
            related_report_ref=r.related_report_ref,
            follow_up_status=r.follow_up_status,
        )
        for r in rows
    ]
    return StrategyEventListResponse(events=events)
