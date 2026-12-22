"""日期与时区纯工具（周一为一周之始；统一使用配置时区，默认 Asia/Shanghai）。"""

from __future__ import annotations

import datetime as dt
from typing import Any
from zoneinfo import ZoneInfo

DEFAULT_TZ_NAME = "Asia/Shanghai"


def local_tz(settings: Any = None) -> ZoneInfo:
    if isinstance(settings, str) and settings.strip():
        tz_name = settings.strip()
    else:
        tz_name = str(getattr(settings, "sched_tz", None) or DEFAULT_TZ_NAME)
    try:
        return ZoneInfo(tz_name)
    except Exception:  # noqa: BLE001
        return ZoneInfo(DEFAULT_TZ_NAME)


_resolve_tz = local_tz


def local_now(settings: Any = None) -> dt.datetime:
    """返回配置时区下的当前带时区时间（默认 Asia/Shanghai）。"""
    return dt.datetime.now(local_tz(settings))


def local_today(settings: Any = None) -> dt.date:
    """返回配置时区下的当日日期（默认 Asia/Shanghai）。"""
    return local_now(settings).date()


def week_start(day: dt.date) -> dt.date:
    return day - dt.timedelta(days=day.weekday())
