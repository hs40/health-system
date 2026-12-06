"""运维接口（REQ-UI-004 / REQ-OPS-001）。"""

from __future__ import annotations

from datetime import date as dt_date
from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlmodel import Session, select

from app import __version__
from app.config import get_settings
from app.db.models import AuditEventRow, TaskRunRow
from app.db.session import get_session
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
from app.schemas.domain import FaultRecoveryTask

router = APIRouter(prefix="/ops", tags=["ops"])


@router.get("/health", response_model=HealthResponse)
def health(session: Session = Depends(get_session)) -> HealthResponse:
    """健康检查：数据库、目录、外部依赖配置状态。"""
    settings = get_settings()
    deps: list[DepStatus] = []

    # 数据库
    try:
        session.exec(select(TaskRunRow).limit(1)).all()
        deps.append(DepStatus(name="sqlite", ok=True, detail=str(settings.db_path)))
    except Exception as exc:  # noqa: BLE001
        deps.append(DepStatus(name="sqlite", ok=False, detail=str(exc)))

    # 目录
    for name, path in (("raw", settings.raw_data_dir), ("audit", settings.audit_dir)):
        deps.append(DepStatus(name=name, ok=path.exists(), detail=str(path)))

    # 外部依赖：仅检查是否已配置（不在健康检查中发起真实调用）
    # 唯一真相源 = Settings：不探测开发机路径（ARCHITECTURE_REVIEW A.2.1）。
    tokenstore = settings.garmin_tokenstore / "tokens.json"
    if tokenstore.exists():
        garmin_ready, garmin_detail = True, f"tokenstore={tokenstore}"
    elif settings.garmin_email:
        garmin_ready, garmin_detail = True, "credentials configured"
    else:
        garmin_ready, garmin_detail = False, "not configured"
    deps.append(DepStatus(name="garmin", ok=garmin_ready, detail=garmin_detail))

    from app.storage.config_store import effective_llm_config, is_tredict_sync_enabled

    tredict_enabled = is_tredict_sync_enabled(session, settings)
    if not tredict_enabled:
        tredict_ok, tredict_detail = True, "disabled (optional bypass)"
    else:
        tredict_ok = settings.tredict_ready
        tredict_detail = "token configured" if tredict_ok else "not configured"
    deps.append(DepStatus(name="tredict", ok=tredict_ok, detail=tredict_detail))

    try:
        llm_cfg = effective_llm_config(session, settings)
        llm_ok = bool(llm_cfg.api_key and llm_cfg.api_key.strip())
        llm_detail = f"{llm_cfg.provider} / {llm_cfg.model_daily}" if llm_ok else "not configured"
    except Exception:  # noqa: BLE001
        llm_ok = settings.llm_ready
        llm_detail = (
            f"{settings.llm_provider} / {settings.llm_model_daily}"
            if llm_ok
            else "not configured"
        )
    deps.append(DepStatus(name="llm", ok=llm_ok, detail=llm_detail))

    overall = "ok" if all(d.ok for d in deps[:3]) else "degraded"
    return HealthResponse(
        status=overall,
        version=__version__,
        risk_rule_version=settings.risk_rule_version,
        deps=deps,
    )


@router.get("/sync-status", response_model=SyncStatusResponse)
def sync_status(
    session: Session = Depends(get_session),
) -> dict:
    """数据同步状态（2026-10-21 决策 Q8：运维台展示本地覆盖 + 最近校验）。"""
    from app.services.sync_status import get_full_sync_status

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
    rows = session.exec(stmt).all()
    from app.schemas.domain import TaskError, TaskRun
    from app.schemas.enums import TaskStatus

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
        for r in rows
    ]
    return TaskListResponse(tasks=tasks)


@router.post("/tasks/{task_id}/retry")
def retry_task(task_id: str, session: Session = Depends(get_session)) -> dict:
    """重试失败任务（阶段 A 由编排器实现；当前仅校验存在性）。"""
    row = session.get(TaskRunRow, task_id)
    if row is None:
        from app.errors import AppError
        from app.schemas.enums import ErrorCode

        raise AppError(ErrorCode.NOT_FOUND, f"任务不存在: {task_id}")
    # TODO(阶段A): 交由 orchestrator.retry 处理
    return {"task_id": task_id, "accepted": False, "reason": "orchestrator not implemented yet"}


@router.post("/sync")
def trigger_sync(req: SyncRequest, session: Session = Depends(get_session)) -> dict:
    """手动触发同步：Garmin 同步 → 标准化 → 日报（阶段 A 端到端闭环）。"""
    import datetime as dt

    from app.services.daily_pipeline import run_daily

    settings = get_settings()
    target = dt.date.fromisoformat(req.date) if req.date else dt.date.today()
    sync, report = run_daily(session, target, settings, refresh=req.refresh)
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
    rows = session.exec(stmt).all()
    from app.schemas.domain import AuditEvent
    from app.schemas.enums import AuditCategory

    events = [
        AuditEvent(id=r.id, at=r.at, category=AuditCategory(r.category), ref=r.ref, detail=r.detail)
        for r in rows
    ]
    return AuditListResponse(events=events)


# ---------------------------- 故障恢复（阶段③ T3.9）---------------------------
@router.get("/faults", response_model=FaultListResponse)
def list_faults(
    severity: str | None = Query(default=None),
    session: Session = Depends(get_session),
) -> FaultListResponse:
    from app.services import recovery_service

    return FaultListResponse(faults=recovery_service.list_faults(session, severity=severity))


@router.post("/faults", response_model=FaultRecoveryTask)
def report_fault(
    payload: FaultReportRequest, session: Session = Depends(get_session)
) -> FaultRecoveryTask:
    """登记故障（自动分级 general/major）。"""
    from app.services import recovery_service

    return recovery_service.report_fault(
        session,
        kind=payload.kind,
        impact_scope=payload.impact_scope,
        fix_measures=payload.fix_measures,
    )


@router.get("/faults/{fault_id}/precheck", response_model=PrecheckResponse)
def fault_precheck(
    fault_id: str,
    session: Session = Depends(get_session),
) -> PrecheckResponse:
    """执行并返回恢复前校验报告（§8.2.2~8.2.6）。"""
    from app.errors import AppError
    from app.schemas.enums import ErrorCode
    from app.services import recovery_service

    try:
        fault = recovery_service.run_precheck(session, get_settings(), fault_id)
    except KeyError as exc:
        raise AppError(ErrorCode.NOT_FOUND, str(exc)) from exc
    return PrecheckResponse(fault=fault)


@router.post("/faults/{fault_id}/confirm", response_model=FaultRecoveryTask)
def fault_confirm(fault_id: str, session: Session = Depends(get_session)) -> FaultRecoveryTask:
    """用户确认恢复优化（§8.2.8~8.2.10；未确认不得恢复）。"""
    from app.errors import AppError
    from app.schemas.enums import ErrorCode
    from app.services import recovery_service

    try:
        return recovery_service.confirm_recovery(session, get_settings(), fault_id)
    except KeyError as exc:
        raise AppError(ErrorCode.NOT_FOUND, str(exc)) from exc
    except AppError:
        raise


@router.post("/validation/load")
def validate_load(
    start: dt_date | None = Query(default=None, alias="from", description="起始日期（含）"),
    end: dt_date | None = Query(default=None, alias="to", description="结束日期（含）"),
    session: Session = Depends(get_session),
) -> dict:
    """Tredict 指标 ↔ 项目负荷 验证（需求 6.4 / 开发计划 4.10）。

    手动触发、只读：不联网、不写库、不保存运行历史（需求 6.4）。
    结果按指标逐项报告，不设统一通过阈值、不做排名（需求 7.3）。
    """
    from app.services import validation_service

    return validation_service.run_validation(
        session,
        get_settings(),
        start=start,
        end=end,
    )


@router.post("/backfill-health")
def backfill_health(
    req: HealthBackfillRequest,
    session: Session = Depends(get_session),
) -> dict:
    """受控批量刷新指定日期区间的核心健康集并标准化入库（单次上限 45 天）。"""
    from app.adapters.garmin import GarminAdapter
    from app.errors import AppError
    from app.schemas.enums import ErrorCode
    from app.services.health_backfill import refresh_rolling_health

    try:
        start = dt_date.fromisoformat(req.since)
        end = dt_date.fromisoformat(req.until) if req.until else dt_date.today()
    except ValueError as exc:
        raise AppError(ErrorCode.VALIDATION, f"日期格式不合法：{exc}") from exc
    if start > end:
        raise AppError(ErrorCode.VALIDATION, f"起始日期 {start} 晚于结束日期 {end}")
    if (end - start).days + 1 > 45:
        raise AppError(ErrorCode.VALIDATION, "单次批量回补最多支持 45 天")

    settings = get_settings()
    adapter = GarminAdapter(settings)
    return refresh_rolling_health(
        session,
        adapter,
        dt_date.today(),
        settings,
        since=start,
        until=end,
        force=req.force,
    )


@router.post("/tredict-sync")
def trigger_tredict_sync(
    refresh_health: bool = Query(default=True, description="同步前是否先刷新近 5 天健康数据"),
    session: Session = Depends(get_session),
) -> dict:
    """手动触发一次完整 Tredict 同步（活动刷新 + 近 5 天健康刷新 + 上传 + 镜像对账 + 三路校验）。"""
    from app.adapters.garmin import GarminAdapter
    from app.services.health_backfill import refresh_rolling_health
    from app.services.tredict_sync_service import refresh_today_activities, run_tredict_sync

    settings = get_settings()
    garmin = GarminAdapter(settings)

    def _today_refresher(day: dt_date) -> dict:
        return refresh_today_activities(garmin, settings, day)

    def _health_refresher(day: dt_date) -> dict:
        return refresh_rolling_health(session, garmin, day, settings)

    return run_tredict_sync(
        session,
        settings,
        garmin=garmin,
        today_refresher=_today_refresher,
        health_refresher=_health_refresher if refresh_health else None,
    )


def _build_config_response(session: Session) -> SystemConfigResponse:
    from app.domain.training_profile import hr_zones_for
    from app.storage.config_store import (
        effective_llm_config,
        effective_training_profile,
        is_tredict_sync_enabled,
        mask_secret,
    )

    settings = get_settings()
    llm_cfg = effective_llm_config(session, settings)
    prof = effective_training_profile(session, settings)
    zones = [
        HrZone(
            name=z.name,
            low_pct=z.low_pct,
            high_pct=z.high_pct,
            low_bpm=z.low_bpm,
            high_bpm=z.high_bpm,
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
        tredict_sync_enabled=is_tredict_sync_enabled(session, settings),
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
    """读取运行时系统配置（脱敏返回 LLM Key、Tredict 旁路开关、心率靶区）。"""
    return _build_config_response(session)


@router.put("/config", response_model=SystemConfigResponse)
def update_runtime_config(
    req: SystemConfigUpdateRequest,
    session: Session = Depends(get_session),
) -> SystemConfigResponse:
    """更新运行时系统配置（支持前端热切换通用大模型、Tredict 开关与心率靶区）。"""
    from app.errors import AppError
    from app.schemas.enums import ErrorCode
    from app.storage.config_store import (
        effective_training_profile,
        save_dumbbell_config,
        save_hr_calibration,
        save_llm_config,
        save_profile_settings,
        set_tredict_sync_enabled,
    )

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
    if req.tredict_sync_enabled is not None:
        set_tredict_sync_enabled(session, req.tredict_sync_enabled)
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
                ErrorCode.VALIDATION,
                "哑铃档位不能为空，且每档单只重量须在 0.5–100 kg 之间",
            )
        nxt_pair = (
            bool(req.dumbbell_is_pair)
            if req.dumbbell_is_pair is not None
            else cur.dumbbell_is_pair
        )
        save_dumbbell_config(session, weights_kg=cleaned, is_pair=nxt_pair)
    profile_updates = {
        k: v
        for k, v in (
            ("equipment_tier", req.equipment_tier),
            ("has_pullup_bar", req.has_pullup_bar),
            ("pullup_stage", req.pullup_stage),
            ("pullup_hang_sec", req.pullup_hang_sec),
            ("age", req.age),
            ("sex", req.sex),
            ("lthr_bpm", req.lthr_bpm),
            ("lt_pace_sec_per_km", req.lt_pace_sec_per_km),
        )
        if v is not None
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
    from app.adapters.llm import LlmAdapter
    from app.storage.config_store import effective_llm_config

    settings = get_settings()
    cfg = effective_llm_config(session, settings)
    res = LlmAdapter(settings, runtime=cfg).test_connection(model=req.model if req else None)
    return LlmTestResponse(**res)


@router.post("/local-evening-sync")
def trigger_local_evening_sync(session: Session = Depends(get_session)) -> dict:
    """手动触发本地晚间 Garmin 刷新（独立于 Tredict）。"""
    from app.services.local_evening_sync import run_local_evening_sync

    return run_local_evening_sync(session, get_settings())
