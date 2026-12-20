"""环境接口：天气查询、强制刷新与常用训练区域管理。"""

from __future__ import annotations

from datetime import date as date_cls

from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, field_validator
from sqlmodel import Session

from app.config import Settings, get_settings
from app.db.session import get_session
from app.domain.dates import local_today
from app.errors import AppError
from app.schemas.api import EnvironmentResponse, LocationsResponse, LocationsUpdateRequest
from app.schemas.enums import ErrorCode
from app.services.environment_service import (
    fetch_environment,
    get_environment_cached,
    list_locations,
    set_locations,
)

router = APIRouter(prefix="/environment", tags=["environment"])


def _parse_date(value: str | None) -> date_cls:
    if not value:
        raise AppError(ErrorCode.VALIDATION, "缺少日期参数 date")
    try:
        return date_cls.fromisoformat(value)
    except ValueError as exc:
        raise AppError(ErrorCode.VALIDATION, f"日期格式错误：{value}") from exc


@router.get("/daily", response_model=EnvironmentResponse)
def daily(
    date: str = Query(..., description="目标日期 YYYY-MM-DD"),
    location: str | None = Query(default=None),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> EnvironmentResponse:
    """取指定日期的环境数据（优先读缓存；缺失则拉取）。"""
    day = _parse_date(date)
    env = get_environment_cached(session, day, location) or fetch_environment(
        session, day, settings, location=location
    )
    return EnvironmentResponse(**env.model_dump())


class EnvironmentRefreshRequest(BaseModel):
    date: date_cls | None = None
    location: str | None = None

    @field_validator("date", mode="before")
    @classmethod
    def _reject_numeric_date(cls, v: object) -> object:
        if isinstance(v, (int, float, bool)):
            raise ValueError("date 必须为 YYYY-MM-DD 字符串，不支持数字或布尔类型")
        return v


@router.post("/refresh", response_model=EnvironmentResponse)
def refresh(
    payload: EnvironmentRefreshRequest | None = Body(default=None),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> EnvironmentResponse:
    """强制刷新环境数据（``{date?, location?}``）。"""
    day = (payload.date if payload and payload.date else None) or local_today(settings)
    loc = (payload.location.strip() if payload and payload.location else None) or None
    env = fetch_environment(session, day, settings, location=loc)
    return EnvironmentResponse(**env.model_dump())


@router.get("/locations", response_model=LocationsResponse)
def locations(
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> LocationsResponse:
    """列出常用训练区域。"""
    return LocationsResponse(locations=list_locations(session, settings))


@router.put("/locations", response_model=LocationsResponse)
def update_locations(
    payload: LocationsUpdateRequest,
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> LocationsResponse:
    """用户手动设置常用训练区域。"""
    set_locations(session, payload.locations)
    return LocationsResponse(locations=list_locations(session, settings))
