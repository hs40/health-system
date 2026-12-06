"""教练 v2 接口：历史能力评估与每日动态调课闭环（无主观反馈表单）。"""

from __future__ import annotations

import datetime as dt
from datetime import date

from fastapi import APIRouter, Body, Depends, Query
from sqlmodel import Session

from app.config import get_settings
from app.db.session import get_session
from app.errors import AppError
from app.schemas.api import (
    AthleteProfileResponse,
    BenchmarkCreateRequest,
    BenchmarkItemResponse,
    BenchmarkListResponse,
    DailyProposalConfirmRequest,
    DailyProposalConfirmResponse,
    DailyProposalResponse,
)
from app.schemas.enums import ErrorCode
from app.services.benchmark_service import list_benchmarks, record_benchmark
from app.services.capability_service import assess_athlete_capability, latest_athlete_profile
from app.services.daily_coach_service import (
    confirm_daily_proposal,
    generate_daily_proposal,
    get_daily_proposal,
)

router = APIRouter(prefix="/coach", tags=["coach"])


@router.get("/capability", response_model=AthleteProfileResponse)
def get_capability(session: Session = Depends(get_session)) -> AthleteProfileResponse:
    """读取最新个人运动能力基线评估档案。"""
    prof = latest_athlete_profile(session)
    if prof is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "尚未执行运动能力评估，请先点击「回溯历史并评估运动能力」",
        )
    return prof


@router.post("/capability/assess", response_model=AthleteProfileResponse)
def assess_capability(
    use_llm: bool = Query(default=True),
    session: Session = Depends(get_session),
) -> AthleteProfileResponse:
    """分层回溯本地既往运动与健康数据，生成/更新运动能力档案。"""
    return assess_athlete_capability(session, get_settings(), use_llm=use_llm)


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
    target = day or dt.date.today()
    return generate_daily_proposal(session, target, get_settings(), use_llm=use_llm)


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
    """获取客观体能/跑力/柔韧基准测试记录与分龄评级评估。"""
    data = list_benchmarks(session, category=category, limit=limit, settings=get_settings())
    return BenchmarkListResponse(
        items=[BenchmarkItemResponse(**it) for it in data["items"]],
        latest_by_metric=data["latest_by_metric"],
        evaluation=data["evaluation"],
    )


@router.post("/benchmarks", response_model=BenchmarkItemResponse)
def create_benchmark(
    req: BenchmarkCreateRequest,
    session: Session = Depends(get_session),
) -> BenchmarkItemResponse:
    """录入一次客观体能/跑力/柔韧基准测试，并自动同步阈值参数到运动档案。"""
    row = record_benchmark(
        session,
        test_date=req.test_date or dt.date.today(),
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
