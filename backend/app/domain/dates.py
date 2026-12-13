"""日期纯工具（周一为一周之始）。"""

from __future__ import annotations

import datetime as dt


def week_start(day: dt.date) -> dt.date:
    return day - dt.timedelta(days=day.weekday())
