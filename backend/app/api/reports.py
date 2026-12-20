"""报告与 12 周计划接口：日报/周报/月报查询、生成、分析、索引与钉钉推送。"""

from __future__ import annotations

import datetime as dt
from datetime import date

from fastapi import APIRouter, Body, Depends, Query
from sqlmodel import Session, select

from app.config import get_settings
from app.db.models import DailyReportRow, MonthlyReportRow, WeeklyReportRow
from app.db.session import get_session
from app.domain.dates import local_today
from app.domain.dates import week_start as _week_start_of
from app.errors import AppError
from app.schemas.api import (
    DailyReport,
    MonthlyReport,
    Plan12Week,
    Plan12WeekGenerateRequest,
    Plan12WeekScheduleUpdateRequest,
    WeeklyReport,
)
from app.schemas.enums import ErrorCode
from app.services import dingtalk_service
from app.services.coach_service import analyze_daily
from app.services.plan_service import generate_plan12w, latest_plan12w, update_plan12w_schedule
from app.services.report_service import (
    analyze_monthly,
    generate_daily,
    generate_monthly,
    generate_weekly,
)
from app.storage._common import get_by_key

router = APIRouter(prefix="/reports", tags=["reports"])


@router.get("/daily", response_model=DailyReport)
def get_daily(
    day: date = Query(alias="date"), session: Session = Depends(get_session)
) -> DailyReport:
    row = get_by_key(session, DailyReportRow, date=day)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, f"日报不存在: {day}")
    return DailyReport(**row.payload)


@router.post("/daily/generate", response_model=DailyReport)
def generate_daily_endpoint(
    day: date | None = Query(default=None, alias="date"),
    session: Session = Depends(get_session),
) -> DailyReport:
    """由已入库的标准化数据生成日报（当日联动刷新实时天气与建议课表）。"""
    from app.services.daily_coach_service import refresh_today_weather_and_proposal

    settings = get_settings()
    target = day or local_today(settings)
    report = generate_daily(session, target, settings)
    refresh_today_weather_and_proposal(session, target, settings)
    return report


@router.post("/daily/analyze")
def analyze_daily_endpoint(
    day: date | None = Query(default=None, alias="date"),
    session: Session = Depends(get_session),
) -> dict:
    """对已生成的日报做 LLM 叙述分析。"""
    settings = get_settings()
    return analyze_daily(session, day or local_today(settings), settings)


@router.get("/weekly", response_model=WeeklyReport)
def get_weekly(
    week_start: date | None = Query(default=None),
    session: Session = Depends(get_session),
) -> WeeklyReport:
    """周报：缺省本周；未生成时按需生成（幂等落库）。"""
    settings = get_settings()
    target = week_start or _week_start_of(local_today(settings))
    row = get_by_key(session, WeeklyReportRow, week_start=target)
    if row is not None:
        return WeeklyReport(**row.payload)
    return generate_weekly(session, target, settings)


@router.post("/weekly/generate", response_model=WeeklyReport)
def generate_weekly_endpoint(
    week_start: date | None = Query(default=None),
    session: Session = Depends(get_session),
) -> WeeklyReport:
    """强制重新生成指定周的周报（覆盖落库版本）。"""
    settings = get_settings()
    return generate_weekly(
        session, week_start or _week_start_of(local_today(settings)), settings
    )


@router.get("/monthly", response_model=MonthlyReport)
def get_monthly(
    month: str = Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
    session: Session = Depends(get_session),
) -> MonthlyReport:
    """月报：未生成时按需生成（幂等落库）。"""
    row = get_by_key(session, MonthlyReportRow, month=month)
    if row is not None:
        return MonthlyReport(**row.payload)
    return generate_monthly(session, month, get_settings())


@router.post("/monthly/generate", response_model=MonthlyReport)
def generate_monthly_endpoint(
    month: str | None = Query(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
    session: Session = Depends(get_session),
) -> MonthlyReport:
    """强制重新生成指定月份月报（缺省上月）。"""
    settings = get_settings()
    if month is None:
        prev_last = local_today(settings).replace(day=1) - dt.timedelta(days=1)
        month = f"{prev_last.year:04d}-{prev_last.month:02d}"
    return generate_monthly(session, month, settings)


@router.post("/monthly/analyze", response_model=MonthlyReport)
def analyze_monthly_endpoint(
    month: str = Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
    session: Session = Depends(get_session),
) -> MonthlyReport:
    """LLM 长期目标偏离分析与纠正建议，写回 long_term_adjustment。"""
    return analyze_monthly(session, month, get_settings())


@router.get("/index")
def reports_index(
    kind: str = Query(default="daily", pattern=r"^(daily|weekly|monthly)$"),
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
    session: Session = Depends(get_session),
) -> dict:
    """返回已落库报告的日期索引（不触发生成）。"""
    if kind == "daily":
        stmt = select(DailyReportRow.date, DailyReportRow.version)
        if start is not None:
            stmt = stmt.where(DailyReportRow.date >= start)
        if end is not None:
            stmt = stmt.where(DailyReportRow.date <= end)
        stmt = stmt.order_by(DailyReportRow.date.desc())  # type: ignore[attr-defined]
        items = [
            {"key": d.isoformat(), "date": d.isoformat(), "version": v}
            for d, v in session.exec(stmt).all()
        ]
    elif kind == "weekly":
        stmt = select(WeeklyReportRow.week_start, WeeklyReportRow.version)
        if start is not None:
            stmt = stmt.where(WeeklyReportRow.week_start >= start)
        if end is not None:
            stmt = stmt.where(WeeklyReportRow.week_start <= end)
        stmt = stmt.order_by(WeeklyReportRow.week_start.desc())  # type: ignore[attr-defined]
        items = [
            {
                "key": ws.isoformat(),
                "date": ws.isoformat(),
                "week_end": (ws + dt.timedelta(days=6)).isoformat(),
                "version": v,
            }
            for ws, v in session.exec(stmt).all()
        ]
    else:
        stmt = select(MonthlyReportRow.month, MonthlyReportRow.version)
        if start is not None:
            start_ym = start.strftime("%Y-%m")
            stmt = stmt.where(
                MonthlyReportRow.month >= start_ym
                if start.day == 1
                else MonthlyReportRow.month > start_ym
            )
        if end is not None:
            stmt = stmt.where(MonthlyReportRow.month <= end.strftime("%Y-%m"))
        stmt = stmt.order_by(MonthlyReportRow.month.desc())  # type: ignore[attr-defined]
        items = [
            {"key": m, "date": f"{m}-01", "version": v}
            for m, v in session.exec(stmt).all()
        ]
    return {"kind": kind, "items": items, "count": len(items)}


@router.get("/plan12w", response_model=Plan12Week)
def get_plan12w(session: Session = Depends(get_session)) -> Plan12Week:
    """滚动 12 周计划：无记录时按本周周一生成。"""
    return latest_plan12w(session) or generate_plan12w(session, get_settings())


@router.post("/plan12w/generate", response_model=Plan12Week)
def generate_plan12w_endpoint(
    start_date: date | None = Query(default=None),
    req: Plan12WeekGenerateRequest | None = Body(default=None),
    session: Session = Depends(get_session),
) -> Plan12Week:
    """生成/滚动更新 12 周计划（支持传入夜班日与历史滚动）。"""
    effective_start = (req.start_date if req and req.start_date else None) or start_date
    return generate_plan12w(
        session,
        get_settings(),
        start_date=effective_start,
        night_shift_days=req.night_shift_days if req else None,
        no_night_shift_weeks=req.no_night_shift_weeks if req else None,
        confirmed_schedule_weeks=req.confirmed_schedule_weeks if req else None,
        force_new_cycle=req.force_new_cycle if req else False,
        roll_from_previous=req.roll_from_previous if req else True,
        use_llm=req.use_llm if req else False,
    )


@router.put("/plan12w/night-shifts", response_model=Plan12Week)
def update_plan12w_night_shifts(
    req: Plan12WeekScheduleUpdateRequest,
    session: Session = Depends(get_session),
) -> Plan12Week:
    """静默保存 12 周计划的夜班排班与确定/解锁状态（不重排课表）。"""
    return update_plan12w_schedule(
        session,
        get_settings(),
        anchor_date=req.anchor_date,
        night_shift_days=req.night_shift_days,
        no_night_shift_weeks=req.no_night_shift_weeks,
        confirmed_schedule_weeks=req.confirmed_schedule_weeks,
    )


@router.get("/daily/push-enabled")
def daily_push_enabled() -> dict:
    """是否已配置钉钉 webhook。"""
    return {"enabled": get_settings().dingtalk_ready}


@router.post("/daily/push")
def daily_push(
    day: date = Query(alias="date"), session: Session = Depends(get_session)
) -> dict:
    """手动把指定日期的日报推送到钉钉。"""
    return dingtalk_service.push_daily_report(session, day, get_settings())
