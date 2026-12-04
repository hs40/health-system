"""生活日志读取与组装（服务层 IO 封装，纯逻辑见 ``domain.lifestyle``）。"""

from __future__ import annotations

import datetime as dt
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


def _read_lifestyle(garmin_root, day: dt.date) -> dict[str, Any]:
    raw = raw_store.read_raw_json(garmin_root, "lifestyle_logging", day)
    return parse_lifestyle_raw(raw if isinstance(raw, dict) else None, day)


def load_daily_lifestyle(
    session: Session,
    day: dt.date,
    settings: Settings,
    *,
    sd: StandardDaily | None = None,
    week_plan: list[WeekPlanDay] | None = None,
) -> dict[str, Any]:
    """加载 ``day`` 的前晚生活日志 + 昨夜最低血氧 + 恢复对比摘要。"""
    garmin_root = settings.raw_data_dir / "garmin"
    prev_day = day - dt.timedelta(days=1)

    prev_log = _read_lifestyle(garmin_root, prev_day)
    today_log = _read_lifestyle(garmin_root, day)

    spo2_raw = raw_store.read_raw_json(garmin_root, "spo2", day)
    sleep_raw = raw_store.read_raw_json(garmin_root, "sleep", day)
    lowest_spo2 = extract_lowest_spo2(
        spo2_raw if isinstance(spo2_raw, dict) else None,
        sleep_raw if isinstance(sleep_raw, dict) else None,
    )

    week_night_prev = False
    week_night_today = False
    for wd in week_plan or []:
        if wd.date == prev_day and wd.is_night_shift:
            week_night_prev = True
        if wd.date == day and wd.is_night_shift:
            week_night_today = True

    std = sd if sd is not None else get_standard(session, day)
    return build_daily_lifestyle_summary(
        day=day,
        prev_log=prev_log,
        today_log=today_log,
        week_night_shift_prev=week_night_prev,
        week_night_shift_today=week_night_today,
        spo2_lowest=lowest_spo2,
        sleep_score=std.sleep_score if std else None,
        hrv_last_night_avg=std.hrv_last_night_avg if std else None,
        body_battery_morning=std.body_battery_morning if std else None,
    )


def load_weekly_lifestyle(
    session: Session,
    week_start: dt.date,
    week_end: dt.date,
    settings: Settings,
    *,
    planned_night_shifts: set[dt.date] | None = None,
) -> dict[str, Any]:
    """加载 ``[week_start, week_end]`` 7 天生活日志汇总与温和血氧警示。"""
    garmin_root = settings.raw_data_dir / "garmin"
    dailies = {
        d.date: d for d in load_standard_range(session, week_start, week_end)
    }
    nights = planned_night_shifts or set()

    summaries: list[dict[str, Any]] = []
    cur = week_start
    while cur <= week_end:
        prev_day = cur - dt.timedelta(days=1)
        prev_log = _read_lifestyle(garmin_root, prev_day)
        today_log = _read_lifestyle(garmin_root, cur)
        spo2_raw = raw_store.read_raw_json(garmin_root, "spo2", cur)
        sleep_raw = raw_store.read_raw_json(garmin_root, "sleep", cur)
        lowest_spo2 = extract_lowest_spo2(
            spo2_raw if isinstance(spo2_raw, dict) else None,
            sleep_raw if isinstance(sleep_raw, dict) else None,
        )
        sd = dailies.get(cur)
        summaries.append(
            build_daily_lifestyle_summary(
                day=cur,
                prev_log=prev_log,
                today_log=today_log,
                week_night_shift_prev=prev_day in nights,
                week_night_shift_today=cur in nights,
                spo2_lowest=lowest_spo2,
                sleep_score=sd.sleep_score if sd else None,
                hrv_last_night_avg=sd.hrv_last_night_avg if sd else None,
                body_battery_morning=sd.body_battery_morning if sd else None,
            )
        )
        cur += dt.timedelta(days=1)

    return aggregate_weekly_lifestyle(summaries)
