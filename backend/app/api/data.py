"""数据接口：趋势序列、基线、标准层详情、变更触发重算与负荷图表序列。"""

from __future__ import annotations

from datetime import date
from datetime import timedelta as dt_timedelta

from fastapi import APIRouter, Depends, Query
from sqlmodel import Session

from app.config import get_settings
from app.db.models import StandardDailyRow
from app.db.session import get_session
from app.domain.dates import local_today
from app.domain.standard_fields import GARMIN_TO_DB
from app.errors import AppError
from app.schemas.api import (
    Baseline,
    DataChangeRequest,
    LoadSeriesResponse,
    SeriesPoint,
    SeriesResponse,
    StandardDetail,
)
from app.schemas.enums import ErrorCode
from app.services import recompute_service
from app.services.load_service import build_load_series
from app.storage._common import list_date_range
from app.storage.derived_store import latest_baseline
from app.storage.standard_store import get_standard

router = APIRouter(prefix="/data", tags=["data"])

_STANDARD_FIELDS = dict(GARMIN_TO_DB)
_SERIES_EXCLUDED = (
    "sleepStartTs", "sleepEndTs", "intensityModerateMin", "intensityVigorousMin", "hrvStatus",
)
_METRIC_FIELDS = {k: v for k, v in _STANDARD_FIELDS.items() if k not in _SERIES_EXCLUDED}

SERIES_DEFAULT_DAYS = 28
SERIES_MAX_DAYS = 120


@router.get("/series", response_model=SeriesResponse)
def get_series(
    metric: str = Query(),
    from_: date = Query(alias="from"),
    to: date = Query(),
    session: Session = Depends(get_session),
) -> SeriesResponse:
    field = _METRIC_FIELDS.get(metric)
    if field is None:
        raise AppError(ErrorCode.VALIDATION, f"不支持的指标: {metric}")
    if from_ > to:
        raise AppError(ErrorCode.VALIDATION, f"起始日期不能晚于结束日期: {from_} > {to}")
    if (to - from_).days > SERIES_MAX_DAYS:
        raise AppError(
            ErrorCode.VALIDATION,
            f"查询跨度不能超过 {SERIES_MAX_DAYS} 天（当前 {(to - from_).days} 天）",
        )
    rows = list_date_range(session, StandardDailyRow, from_, to)
    points = [
        SeriesPoint(date=r.date, value=float(val))
        for r in rows
        if (val := getattr(r, field)) is not None
    ]
    return SeriesResponse(metric=metric, points=points)


@router.get("/baseline", response_model=Baseline)
def get_baseline(
    metric: str = Query(),
    session: Session = Depends(get_session),
) -> Baseline:
    baseline = latest_baseline(session, metric)
    if baseline is None:
        raise AppError(ErrorCode.NOT_FOUND, f"基线不存在: {metric}")
    return baseline


@router.get("/standard", response_model=StandardDetail)
def get_standard_detail(
    day: date = Query(alias="date"),
    session: Session = Depends(get_session),
) -> StandardDetail:
    """某日标准层详情：标准化取值与原始文件出处（只读）。"""
    sd = get_standard(session, day)
    if sd is None:
        raise AppError(ErrorCode.NOT_FOUND, f"标准化数据不存在: {day}")
    return StandardDetail(
        date=sd.date,
        metrics={name: getattr(sd, field) for name, field in _STANDARD_FIELDS.items()},
        source_refs=sd.source_refs,
    )


@router.post("/change")
def register_data_change(
    payload: DataChangeRequest,
    session: Session = Depends(get_session),
) -> dict:
    """登记数据补充/修正，自动触发重算（已有重算执行时合并登记）。"""
    if payload.kind not in ("correction", "supplement"):
        raise AppError(ErrorCode.VALIDATION, f"不支持的变更类型: {payload.kind}")
    if payload.earliest_affected_date > local_today(get_settings()):
        raise AppError(ErrorCode.VALIDATION, "受影响日期不能晚于今天")
    return recompute_service.request(session, payload.earliest_affected_date)


@router.get("/recompute/status")
def recompute_status(session: Session = Depends(get_session)) -> dict:
    """当前是否有重算在执行。"""
    running = recompute_service.running_task(session)
    return {
        "running": running is not None,
        "task_id": running.id if running else None,
        "started_at": running.started_at.isoformat() if running else None,
        "checkpoint": running.checkpoint if running else None,
    }


@router.get("/load-series", response_model=LoadSeriesResponse)
def get_load_series(
    start: date | None = Query(default=None, alias="from", description="起始日期（含）"),
    end: date | None = Query(default=None, alias="to", description="结束日期（含）"),
    session: Session = Depends(get_session),
) -> LoadSeriesResponse:
    """图表数据：逐日分运动堆叠负荷 + ACWR 折线。"""
    end = end or local_today(get_settings())
    start = start or end - dt_timedelta(days=SERIES_DEFAULT_DAYS - 1)
    if start > end:
        raise AppError(ErrorCode.VALIDATION, f"起始日期 {start} 晚于结束日期 {end}")
    span = (end - start).days + 1
    if span > SERIES_MAX_DAYS:
        raise AppError(
            ErrorCode.VALIDATION, f"时间跨度 {span} 天超过上限 {SERIES_MAX_DAYS} 天，请缩小范围"
        )
    return build_load_series(session, start, end)
