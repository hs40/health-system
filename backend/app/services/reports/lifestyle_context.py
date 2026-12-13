"""生活日志读取与组装（服务层 IO 封装，纯逻辑见 domain.lifestyle）。"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from sqlmodel import Session

from app.config import Settings
from app.domain.lifestyle import (
    aggregate_weekly_lifestyle,
    build_daily_lifestyle_summary,
    extract_lowest_spo2,
    parse_lifestyle_raw,
)
from app.schemas.domain import StandardDaily, WeekPlanDay
from app.storage import raw_store
from app.storage.standard_store import get_standard, load_standard_range


def _read_lifestyle(garmin_root: Path, day: dt.date) -> dict[str, Any]:
    raw = raw_store.read_raw_json(garmin_root, "lifestyle_logging", day)
    return parse_lifestyle_raw(raw if isinstance(raw, dict) else None, day)


def _split_weights(rows: list[StandardDaily], cutoff: dt.date) -> tuple[list[float], list[float]]:
    cur = [r.weight_kg for r in rows if r.date >= cutoff and r.weight_kg is not None]
    prev = [r.weight_kg for r in rows if r.date < cutoff and r.weight_kg is not None]
    return cur, prev


def _build_day_summary(
    garmin_root: Path, day: dt.date, sd: StandardDaily | None, *,
    night_prev: bool, night_today: bool,
    cur_week_weights: list[float] | None = None, prev_week_weights: list[float] | None = None,
) -> dict[str, Any]:
    prev_day = day - dt.timedelta(days=1)
    spo2_raw = raw_store.read_raw_json(garmin_root, "spo2", day)
    sleep_raw = raw_store.read_raw_json(garmin_root, "sleep", day)
    lowest_spo2 = extract_lowest_spo2(
        spo2_raw if isinstance(spo2_raw, dict) else None,
        sleep_raw if isinstance(sleep_raw, dict) else None,
    )
    extra: dict[str, Any] = {}
    if cur_week_weights is not None:
        extra["cur_week_weights"] = cur_week_weights
    if prev_week_weights is not None:
        extra["prev_week_weights"] = prev_week_weights
    return build_daily_lifestyle_summary(
        day=day, prev_log=_read_lifestyle(garmin_root, prev_day),
        today_log=_read_lifestyle(garmin_root, day),
        week_night_shift_prev=night_prev, week_night_shift_today=night_today,
        spo2_lowest=lowest_spo2, sleep_score=sd.sleep_score if sd else None,
        hrv_last_night_avg=sd.hrv_last_night_avg if sd else None,
        body_battery_morning=sd.body_battery_morning if sd else None, **extra,
    )


def load_daily_lifestyle(
    session: Session, day: dt.date, settings: Settings,
    *, sd: StandardDaily | None = None, week_plan: list[WeekPlanDay] | None = None,
) -> dict[str, Any]:
    """加载 day 的前晚生活日志 + 昨夜最低血氧 + 恢复与周均体重对比摘要。"""
    prev_day = day - dt.timedelta(days=1)
    nights = {wd.date for wd in (week_plan or []) if wd.is_night_shift}
    std = sd if sd is not None else get_standard(session, day)
    rows = load_standard_range(session, day - dt.timedelta(days=13), day)
    cur_w, prev_w = _split_weights(rows, day - dt.timedelta(days=6))
    return _build_day_summary(
        settings.raw_data_dir / "garmin", day, std,
        night_prev=prev_day in nights, night_today=day in nights,
        cur_week_weights=cur_w, prev_week_weights=prev_w,
    )


def load_weekly_lifestyle(
    session: Session, week_start: dt.date, week_end: dt.date, settings: Settings,
    *, planned_night_shifts: set[dt.date] | None = None,
) -> dict[str, Any]:
    """加载 [week_start, week_end] 7 天生活日志汇总、血氧警示与周均体重预警。"""
    garmin_root = settings.raw_data_dir / "garmin"
    all_dailies = load_standard_range(session, week_start - dt.timedelta(days=7), week_end)
    dailies = {d.date: d for d in all_dailies if d.date >= week_start}
    nights = planned_night_shifts or set()
    span = (week_end - week_start).days + 1
    summaries = [
        _build_day_summary(
            garmin_root, cur, dailies.get(cur),
            night_prev=(cur - dt.timedelta(days=1)) in nights, night_today=cur in nights,
        )
        for cur in (week_start + dt.timedelta(days=i) for i in range(span))
    ]
    cur_w, prev_w = _split_weights(all_dailies, week_start)
    return aggregate_weekly_lifestyle(summaries, cur_week_weights=cur_w, prev_week_weights=prev_w)
