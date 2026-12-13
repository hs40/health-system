"""睡眠完整性判定（纯函数、无 IO）。

Garmin 缺失/占位时间戳会被转成 1970-01-01，以年份阈值识别无有效时间；
``none`` 与 ``ongoing`` 均属睡眠未落定，在截止小时前延迟生成。
"""

from __future__ import annotations

import datetime as dt

from app.schemas.domain import StandardDaily

_SENTINEL_YEAR = 2000

SLEEP_NONE = "none"  # 无有效入睡时间（含全 null 占位，截止前延迟）
SLEEP_ONGOING = "ongoing"  # 有入睡、无起床 → 睡眠未结束
SLEEP_COMPLETE = "complete"  # 入睡与起床均有效

DEFAULT_DEADLINE_HOUR = 12
NIGHT_SHIFT_DEADLINE_HOUR = 16


def _valid(ts: dt.datetime | None) -> bool:
    return ts is not None and ts.year >= _SENTINEL_YEAR


def sleep_state(sd: StandardDaily) -> str:
    """返回 ``none`` / ``ongoing`` / ``complete``。"""
    if not _valid(sd.sleep_start_ts):
        return SLEEP_NONE
    if not _valid(sd.sleep_end_ts):
        return SLEEP_ONGOING
    return SLEEP_COMPLETE


def should_defer(
    state: str,
    now: dt.datetime,
    *,
    deadline_hour: int = DEFAULT_DEADLINE_HOUR,
    is_night_shift_prev: bool = False,
) -> bool:
    """是否应延迟生成：睡眠不完整（none 或 ongoing）且未到截止小时。"""
    eff_deadline = (
        max(deadline_hour, NIGHT_SHIFT_DEADLINE_HOUR) if is_night_shift_prev else deadline_hour
    )
    return state != SLEEP_COMPLETE and now.hour < eff_deadline
