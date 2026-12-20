"""教练 v2 接口：客观体能快照、每日动态调课闭环与基准测试。"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Body, Depends, Query
from sqlmodel import Session

from app.config import get_settings
from app.db.session import get_session
from app.domain.dates import local_today
from app.errors import AppError
from app.schemas.api import (
    AthleteProfileResponse,
    BenchmarkCreateRequest,
    BenchmarkItemResponse,
    BenchmarkListResponse,
    BenchmarkScheduleTestRequest,
    BenchmarkScheduleTestResponse,
    DailyProposalConfirmRequest,
    DailyProposalConfirmResponse,
    DailyProposalResponse,
)
from app.schemas.enums import ErrorCode
from app.services.benchmark_service import (
    list_benchmarks,
    record_benchmark,
    schedule_benchmark_test_workout,
)
from app.services.capability_service import get_objective_fitness_snapshot
from app.services.daily_coach_service import (
    confirm_daily_proposal,
    generate_daily_proposal,
    get_daily_proposal,
)

router = APIRouter(prefix="/coach", tags=["coach"])


@router.get("/capability", response_model=AthleteProfileResponse)
def get_capability(session: Session = Depends(get_session)) -> AthleteProfileResponse:
    """读取实时客观体能与肌群状态快照（已移除大模型历史能力评估）。"""
    return get_objective_fitness_snapshot(session, get_settings())


@router.post("/capability/assess", response_model=AthleteProfileResponse)
def assess_capability(
    use_llm: bool = Query(default=False),
    session: Session = Depends(get_session),
) -> AthleteProfileResponse:
    """兼容路由：刷新实时客观体能快照（纯确定性聚合，不调用大模型）。"""
    _ = use_llm
    return get_objective_fitness_snapshot(session, get_settings())


@router.get("/daily-proposal", response_model=DailyProposalResponse)
def get_proposal(
    day: date = Query(alias="date"),
    session: Session = Depends(get_session),
) -> DailyProposalResponse:
    """获取指定日期的动态调课建议单。"""
    prop = get_daily_proposal(session, day)
    if prop is None:
        raise AppError(ErrorCode.NOT_FOUND, f"当日尚无调课建议: {day}")
    return prop


@router.post("/daily-proposal/generate", response_model=DailyProposalResponse)
def generate_proposal(
    day: date | None = Query(default=None, alias="date"),
    use_llm: bool = Query(default=True),
    session: Session = Depends(get_session),
) -> DailyProposalResponse:
    """生成或刷新指定日期的动态调课建议单（绝不静默上传佳明）。"""
    from app.domain.dates import local_today

    settings = get_settings()
    return generate_daily_proposal(session, day or local_today(settings), settings, use_llm=use_llm)


@router.post("/daily-proposal/{proposal_id}/confirm", response_model=DailyProposalConfirmResponse)
def confirm_proposal(
    proposal_id: str,
    req: DailyProposalConfirmRequest = Body(default_factory=DailyProposalConfirmRequest),
    session: Session = Depends(get_session),
) -> DailyProposalConfirmResponse:
    """一键确认建议（或按原计划 / 手动微调后确认），仅写入佳明课程库（不排手表日历）。"""
    return confirm_daily_proposal(
        session,
        proposal_id,
        get_settings(),
        action=req.action,
        edited_session=req.edited_session,
        sync_garmin=req.sync_garmin,
    )


@router.get("/benchmarks", response_model=BenchmarkListResponse)
def get_benchmarks(
    category: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    session: Session = Depends(get_session),
) -> BenchmarkListResponse:
    """获取客观体能/跑力/柔韧基准测试记录、自动推导结果与推荐测试课。"""
    data = list_benchmarks(session, category=category, limit=limit, settings=get_settings())
    return BenchmarkListResponse(
        items=[BenchmarkItemResponse(**it) for it in data["items"]],
        latest_by_metric=data["latest_by_metric"],
        evaluation=data["evaluation"],
        auto_derived=data.get("auto_derived") or {},
        recommended_tests=data.get("recommended_tests") or [],
    )


@router.post("/benchmarks/schedule-test", response_model=BenchmarkScheduleTestResponse)
def schedule_benchmark_test(
    req: BenchmarkScheduleTestRequest,
    session: Session = Depends(get_session),
) -> BenchmarkScheduleTestResponse:
    """把缺失基准对应的测试训练课安排进本周计划草稿。"""
    res = schedule_benchmark_test_workout(
        session, get_settings(), test_key=req.test_key, target_date=req.target_date
    )
    return BenchmarkScheduleTestResponse(**res)


@router.post("/benchmarks", response_model=BenchmarkItemResponse)
def create_benchmark(
    req: BenchmarkCreateRequest,
    session: Session = Depends(get_session),
) -> BenchmarkItemResponse:
    """录入一次客观体能/跑力/柔韧基准测试，并自动同步阈值参数到运动档案。"""
    row = record_benchmark(
        session,
        test_date=req.test_date or local_today(get_settings()),
        category=req.category,
        metric_key=req.metric_key,
        value=req.value,
        unit=req.unit,
        body_weight_kg=req.body_weight_kg,
        notes=req.notes,
        meta=req.meta,
    )
    return BenchmarkItemResponse(
        id=row.id,
        test_date=row.test_date.isoformat(),
        category=row.category,
        metric_key=row.metric_key,
        value=float(row.value),
        unit=row.unit,
        body_weight_kg=row.body_weight_kg,
        notes=row.notes,
    )
