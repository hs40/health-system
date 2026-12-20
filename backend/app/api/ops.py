"""运维接口：健康检查、同步状态、任务与审计、故障恢复、运行时配置。"""

from __future__ import annotations

import datetime as dt
from datetime import date as dt_date
from datetime import datetime

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlmodel import Session, select

from app import __version__
from app.adapters.garmin import GarminAdapter
from app.adapters.llm import LlmAdapter
from app.config import get_settings
from app.db.models import AuditEventRow, TaskRunRow
from app.db.session import get_session
from app.domain.dates import local_today
from app.domain.rule_registry import RISK_RULE_VERSION
from app.domain.training_profile import hr_zones_for
from app.errors import AppError
from app.schemas.api import (
    AuditListResponse,
    DepStatus,
    FaultListResponse,
    FaultReportRequest,
    HealthBackfillRequest,
    HealthResponse,
    HrZone,
    LlmConfigView,
    LlmTestRequest,
    LlmTestResponse,
    PrecheckResponse,
    SyncRequest,
    SyncStatusResponse,
    SystemConfigResponse,
    SystemConfigUpdateRequest,
    TaskListResponse,
)
from app.schemas.domain import AuditEvent, FaultRecoveryTask, TaskError, TaskRun
from app.schemas.enums import AuditCategory, ErrorCode, TaskStatus
from app.services import recovery_service
from app.services.daily_pipeline import run_daily
from app.services.health_backfill import refresh_rolling_health
from app.services.local_evening_sync import run_local_evening_sync
from app.services.sync_status import get_full_sync_status
from app.storage.config_store import (
    effective_llm_config,
    effective_training_profile,
    get_latest_athlete_profile,
    mask_secret,
    save_dumbbell_config,
    save_hr_calibration,
    save_llm_config,
    save_profile_settings,
)
from sse import __version__ as SSE_CORE_VERSION
from sse_specialized import SPECIALIZED_SPEC_VERSION

router = APIRouter(prefix="/ops", tags=["ops"])


@router.get("/health", response_model=HealthResponse)
def health(session: Session = Depends(get_session)) -> HealthResponse:
    """健康检查：数据库、目录、外部依赖配置状态（仅以 Settings 为事实来源）。"""
    settings = get_settings()
    deps: list[DepStatus] = []

    try:
        session.exec(select(TaskRunRow).limit(1)).all()
        deps.append(DepStatus(name="sqlite", ok=True, detail=str(settings.db_path)))
    except Exception as exc:  # noqa: BLE001
        deps.append(DepStatus(name="sqlite", ok=False, detail=str(exc)))

    for name, path in (("raw", settings.raw_data_dir), ("audit", settings.audit_dir)):
        deps.append(DepStatus(name=name, ok=path.exists(), detail=str(path)))

    tokenstore = settings.garmin_tokenstore / "tokens.json"
    if tokenstore.exists():
        garmin_ready, garmin_detail = True, f"tokenstore={tokenstore}"
    elif settings.garmin_email:
        garmin_ready, garmin_detail = True, "credentials configured"
    else:
        garmin_ready, garmin_detail = False, "not configured"
    deps.append(DepStatus(name="garmin", ok=garmin_ready, detail=garmin_detail))

    try:
        llm_cfg = effective_llm_config(session, settings)
        llm_ok = bool(llm_cfg.api_key and llm_cfg.api_key.strip())
        llm_detail = f"{llm_cfg.provider} / {llm_cfg.model_daily}" if llm_ok else "not configured"
    except Exception:  # noqa: BLE001
        llm_ok = settings.llm_ready
        llm_detail = (
            f"{settings.llm_provider} / {settings.llm_model_daily}" if llm_ok else "not configured"
        )
    deps.append(DepStatus(name="llm", ok=llm_ok, detail=llm_detail))

    deps.append(
        DepStatus(
            name="sse",
            ok=True,
            detail=f"core={SSE_CORE_VERSION} specialized={SPECIALIZED_SPEC_VERSION}",
        )
    )
    try:
        prof_row = get_latest_athlete_profile(session)
        vl_k = prof_row.vl_to_hrss_k if prof_row is not None else None
        deps.append(
            DepStatus(
                name="vl_calibration",
                ok=vl_k is not None,
                detail=f"k={vl_k}" if vl_k is not None else "not calibrated",
            )
        )
    except Exception as exc:  # noqa: BLE001
        deps.append(DepStatus(name="vl_calibration", ok=False, detail=str(exc)))

    kb_ok = settings.knowledge_db_path.is_file()
    deps.append(
        DepStatus(
            name="knowledge_fts",
            ok=kb_ok,
            detail=str(settings.knowledge_db_path) if kb_ok else "index not built",
        )
    )

    return HealthResponse(
        status="ok" if all(d.ok for d in deps[:3]) else "degraded",
        version=__version__,
        risk_rule_version=RISK_RULE_VERSION,
        deps=deps,
    )


@router.get("/sync-status", response_model=SyncStatusResponse)
def sync_status(session: Session = Depends(get_session)) -> dict:
    """数据同步状态：本地覆盖与最近校验。"""
    return get_full_sync_status(session, get_settings())


@router.get("/tasks", response_model=TaskListResponse)
def list_tasks(
    status: str | None = Query(default=None),
    type: str | None = Query(default=None),  # noqa: A002
    limit: int = Query(default=100, ge=1, le=500),
    session: Session = Depends(get_session),
) -> TaskListResponse:
    stmt = select(TaskRunRow).order_by(TaskRunRow.started_at.desc()).limit(limit)  # type: ignore[attr-defined]
    if status:
        stmt = stmt.where(TaskRunRow.status == status)
    if type:
        stmt = stmt.where(TaskRunRow.task_type == type)
    tasks = [
        TaskRun(
            id=r.id,
            task_type=r.task_type,
            idempotency_key=r.idempotency_key,
            status=TaskStatus(r.status),
            started_at=r.started_at,
            finished_at=r.finished_at,
            attempts=r.attempts,
            checkpoint=r.checkpoint,
            error=TaskError(**r.error) if r.error else None,
        )
        for r in session.exec(stmt).all()
    ]
    return TaskListResponse(tasks=tasks)


@router.post("/tasks/{task_id}/retry")
def retry_task(task_id: str) -> JSONResponse:
    """任务重试接口尚未实现，统一返回 HTTP 501 Not Implemented。"""
    return JSONResponse(
        status_code=501,
        content={
            "task_id": task_id,
            "accepted": False,
            "reason": "orchestrator retry not implemented yet",
        },
    )


@router.post("/sync")
def trigger_sync(req: SyncRequest, session: Session = Depends(get_session)) -> dict:
    """手动触发同步：Garmin 同步 → 标准化 → 日报（当日联动刷新实时天气与建议课表）。"""
    from app.domain.dates import local_today
    from app.services.daily_coach_service import refresh_today_weather_and_proposal

    settings = get_settings()
    target = dt.date.fromisoformat(req.date) if req.date else local_today(settings)
    sync, report = run_daily(session, target, settings, refresh=req.refresh)
    refresh_today_weather_and_proposal(session, target, settings)
    return {
        "accepted": True,
        "mode": req.mode,
        "refresh": req.refresh,
        "date": target.isoformat(),
        "sync": {
            "status": sync.status,
            "written": sync.written,
            "skipped": sync.skipped,
            "missing": sync.missing,
            "errors": sync.errors,
        },
        "report": {
            "priority": report.risk.priority.value if report.risk else None,
            "data_state": report.risk.data_state.value if report.risk else None,
            "triggered_rules": report.risk.triggered_rules if report.risk else [],
            "quality": report.quality.grade.value,
        },
    }


@router.get("/audit", response_model=AuditListResponse)
def list_audit(
    category: str | None = Query(default=None),
    from_: datetime | None = Query(default=None, alias="from"),
    to: datetime | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=2000),
    session: Session = Depends(get_session),
) -> AuditListResponse:
    stmt = select(AuditEventRow).order_by(AuditEventRow.at.desc()).limit(limit)  # type: ignore[attr-defined]
    if category:
        stmt = stmt.where(AuditEventRow.category == category)
    if from_:
        stmt = stmt.where(AuditEventRow.at >= from_)
    if to:
        stmt = stmt.where(AuditEventRow.at <= to)
    events = [
        AuditEvent(id=r.id, at=r.at, category=AuditCategory(r.category), ref=r.ref, detail=r.detail)
        for r in session.exec(stmt).all()
    ]
    return AuditListResponse(events=events)


@router.get("/faults", response_model=FaultListResponse)
def list_faults(
    severity: str | None = Query(default=None),
    session: Session = Depends(get_session),
) -> FaultListResponse:
    return FaultListResponse(faults=recovery_service.list_faults(session, severity=severity))


@router.post("/faults", response_model=FaultRecoveryTask)
def report_fault(
    payload: FaultReportRequest, session: Session = Depends(get_session)
) -> FaultRecoveryTask:
    """登记故障（自动分级 general/major）。"""
    return recovery_service.report_fault(
        session,
        kind=payload.kind,
        impact_scope=payload.impact_scope,
        fix_measures=payload.fix_measures,
    )


@router.get("/faults/{fault_id}/precheck", response_model=PrecheckResponse)
def fault_precheck(fault_id: str, session: Session = Depends(get_session)) -> PrecheckResponse:
    """执行并返回恢复前校验报告。"""
    try:
        fault = recovery_service.run_precheck(session, get_settings(), fault_id)
        return PrecheckResponse(fault=fault)
    except KeyError as exc:
        raise AppError(ErrorCode.NOT_FOUND, str(exc)) from exc


@router.post("/faults/{fault_id}/confirm", response_model=FaultRecoveryTask)
def fault_confirm(fault_id: str, session: Session = Depends(get_session)) -> FaultRecoveryTask:
    """用户确认恢复优化（未确认不得恢复）。"""
    try:
        return recovery_service.confirm_recovery(session, get_settings(), fault_id)
    except KeyError as exc:
        raise AppError(ErrorCode.NOT_FOUND, str(exc)) from exc


@router.post("/backfill-health")
def backfill_health(req: HealthBackfillRequest, session: Session = Depends(get_session)) -> dict:
    """受控批量刷新指定日期区间的核心健康集并标准化入库（单次上限 45 天）。"""
    settings = get_settings()
    today = local_today(settings)
    try:
        start = dt_date.fromisoformat(req.since)
        end = dt_date.fromisoformat(req.until) if req.until else today
    except ValueError as exc:
        raise AppError(ErrorCode.VALIDATION, f"日期格式不合法：{exc}") from exc
    if start > end:
        raise AppError(ErrorCode.VALIDATION, f"起始日期 {start} 晚于结束日期 {end}")
    if (end - start).days + 1 > 45:
        raise AppError(ErrorCode.VALIDATION, "单次批量回补最多支持 45 天")
    return refresh_rolling_health(
        session, GarminAdapter(settings), today, settings,
        since=start, until=end, force=req.force,
    )


def _build_config_response(session: Session) -> SystemConfigResponse:
    settings = get_settings()
    llm_cfg = effective_llm_config(session, settings)
    prof = effective_training_profile(session, settings)
    zones = [
        HrZone(
            name=z.name, low_pct=z.low_pct, high_pct=z.high_pct,
            low_bpm=z.low_bpm, high_bpm=z.high_bpm,
        )
        for z in hr_zones_for(prof)
    ]
    return SystemConfigResponse(
        llm=LlmConfigView(
            provider=llm_cfg.provider,
            base_url=llm_cfg.base_url,
            model_daily=llm_cfg.model_daily,
            model_reasoning=llm_cfg.model_reasoning,
            has_api_key=bool(llm_cfg.api_key),
            api_key_masked=mask_secret(llm_cfg.api_key),
        ),
        hr_max_bpm=prof.max_hr,
        hr_rest_bpm=prof.rest_hr,
        hr_zones=zones,
        dumbbell_weights_kg=list(prof.dumbbell_weights_kg),
        dumbbell_is_pair=prof.dumbbell_is_pair,
        auto_upload_daily_plan=bool(getattr(settings, "auto_upload_daily_plan", False)),
        equipment_tier=prof.equipment_tier,
        has_pullup_bar=prof.has_pullup_bar,
        pullup_stage=prof.pullup_stage,
        pullup_hang_sec=prof.pullup_hang_sec,
        age=prof.age,
        sex=prof.sex,
        lthr_bpm=prof.lthr_bpm,
        lt_pace_sec_per_km=prof.lt_pace_sec_per_km,
    )


@router.get("/config", response_model=SystemConfigResponse)
def get_runtime_config(session: Session = Depends(get_session)) -> SystemConfigResponse:
    """读取运行时系统配置（脱敏返回 LLM Key 与心率靶区）。"""
    return _build_config_response(session)


@router.put("/config", response_model=SystemConfigResponse)
def update_runtime_config(
    req: SystemConfigUpdateRequest,
    session: Session = Depends(get_session),
) -> SystemConfigResponse:
    """更新运行时系统配置（支持前端热切换通用大模型与心率靶区）。"""
    settings = get_settings()
    if req.llm is not None:
        save_llm_config(
            session,
            provider=req.llm.provider,
            base_url=req.llm.base_url,
            model_daily=req.llm.model_daily,
            model_reasoning=req.llm.model_reasoning,
            api_key=req.llm.api_key,
            clear_api_key=req.llm.clear_api_key,
        )
    if req.hr_max_bpm is not None or req.hr_rest_bpm is not None:
        cur = effective_training_profile(session, settings)
        nxt_max = req.hr_max_bpm if req.hr_max_bpm is not None else cur.max_hr
        nxt_rest = req.hr_rest_bpm if req.hr_rest_bpm is not None else cur.rest_hr
        if nxt_max <= nxt_rest + 20:
            raise AppError(
                ErrorCode.VALIDATION,
                f"最大心率 ({nxt_max}) 必须比静息心率 ({nxt_rest}) 至少高 20 bpm",
            )
        save_hr_calibration(session, hr_max_bpm=nxt_max, hr_rest_bpm=nxt_rest)
    if req.dumbbell_weights_kg is not None or req.dumbbell_is_pair is not None:
        cur = effective_training_profile(session, settings)
        raw_weights = (
            req.dumbbell_weights_kg
            if req.dumbbell_weights_kg is not None
            else list(cur.dumbbell_weights_kg)
        )
        cleaned = sorted({round(float(w), 2) for w in raw_weights})
        if not cleaned or any(w < 0.5 or w > 100.0 for w in cleaned):
            raise AppError(
                ErrorCode.VALIDATION, "哑铃档位不能为空，且每档单只重量须在 0.5–100 kg 之间"
            )
        nxt_pair = (
            bool(req.dumbbell_is_pair)
            if req.dumbbell_is_pair is not None
            else cur.dumbbell_is_pair
        )
        save_dumbbell_config(session, weights_kg=cleaned, is_pair=nxt_pair)
    profile_keys = (
        "equipment_tier", "has_pullup_bar", "pullup_stage", "pullup_hang_sec",
        "age", "sex", "lthr_bpm", "lt_pace_sec_per_km",
    )
    nullable_profile_keys = {"lthr_bpm", "lt_pace_sec_per_km"}
    profile_updates = {
        k: getattr(req, k)
        for k in profile_keys
        if (k in nullable_profile_keys and k in req.model_fields_set)
        or getattr(req, k) is not None
    }
    if profile_updates:
        save_profile_settings(session, **profile_updates)
    return _build_config_response(session)


@router.post("/config/test-llm", response_model=LlmTestResponse)
def test_llm_connection(
    req: LlmTestRequest | None = None,
    session: Session = Depends(get_session),
) -> LlmTestResponse:
    """测试当前生效的通用大模型 API 连通性。"""
    settings = get_settings()
    cfg = effective_llm_config(session, settings)
    res = LlmAdapter(settings, runtime=cfg).test_connection(model=req.model if req else None)
    return LlmTestResponse(**res)


@router.post("/local-evening-sync")
def trigger_local_evening_sync(session: Session = Depends(get_session)) -> dict:
    """手动触发本地晚间 Garmin 刷新。"""
    return run_local_evening_sync(session, get_settings())
