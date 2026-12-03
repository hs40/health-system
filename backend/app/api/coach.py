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
    DailyProposalConfirmRequest,
    DailyProposalConfirmResponse,
    DailyProposalResponse,
)
from app.schemas.enums import ErrorCode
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
