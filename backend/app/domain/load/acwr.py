"""训练负荷域 —— 单轨 42d/7d CTL-ATL-TSB、EWMA ACWR 与 Foster 单一性。

口径：
- 急性 EWMA 7 天，慢性 EWMA 42 天（``α = 2 / (N + 1)``）；
- 缺失日与无训练日按 0 参与递推，递推从 ``start`` 日负荷初始化；
- ``ACWR = acute_ewma / max(chronic_ewma, CTL_FLOOR)``，慢性 EWMA <= 0 时 ``ratio=None``。
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Sequence

from app.domain.load.types import AcwrState

ACWR_VERSION = "2.0.0"
ACUTE_DAYS = 7
CHRONIC_CTL_DAYS = 42
CTL_FLOOR = 10.0
MIN_CHRONIC_ACTIVE_DAYS = 14


def foster_monotony_strain(series_7d: Sequence[float]) -> tuple[float, float]:
    """计算 7 天 Foster 单一性与周压力值（含休息日 0.0）。"""
    vals = [float(x) for x in series_7d]
    if not vals:
        return 0.0, 0.0
    n = len(vals)
    total = sum(vals)
    mean = total / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in vals) / n)
    monotony = mean / max(sd, 1.0)
    return round(monotony, 4), round(total * monotony, 2)


def alpha(days: int) -> float:
    return 2.0 / (days + 1.0)


def ewma_series(
    loads: dict[dt.date, float], start: dt.date, end: dt.date, days: int
) -> dict[dt.date, float]:
    """按日递推 EWMA（缺失日按 0 参与，首日取 ``loads.get(start, 0.0)``）。"""
    a = alpha(days)
    out: dict[dt.date, float] = {}
    prev: float | None = None
    d = start
    while d <= end:
        load = float(loads.get(d, 0.0))
        prev = load if prev is None else a * load + (1 - a) * prev
        out[d] = prev
        d += dt.timedelta(days=1)
    return out


def acwr_series(
    loads: dict[dt.date, float], start: dt.date, end: dt.date
) -> dict[dt.date, AcwrState]:
    """计算 ``[start, end]`` 每日 42d/7d CTL-ATL-TSB、EWMA ACWR 与 Foster 单一性。"""
    acute = ewma_series(loads, start, end, ACUTE_DAYS)
    chronic = ewma_series(loads, start, end, CHRONIC_CTL_DAYS)
    out: dict[dt.date, AcwrState] = {}
    prev_ac: float | None = None
    prev_ch: float | None = None
    d = start
    while d <= end:
        ac, ch = acute[d], chronic[d]
        tsb = (prev_ch - prev_ac) if (prev_ch is not None and prev_ac is not None) else 0.0
        active = sum(
            1 for i in range(CHRONIC_CTL_DAYS) if loads.get(d - dt.timedelta(days=i), 0.0) > 0
        )
        uncertain = active < MIN_CHRONIC_ACTIVE_DAYS
        w7 = [float(loads.get(d - dt.timedelta(days=i), 0.0)) for i in range(ACUTE_DAYS)]
        monotony, strain = foster_monotony_strain(w7)

        if ch <= 0:
            ch_val, ratio, is_unc, suf = 0.0, None, True, False
            note = "慢性 EWMA 为 0，ACWR 不可计算"
        else:
            ch_val, ratio, is_unc, suf = ch, ac / max(ch, CTL_FLOOR), uncertain, not uncertain
            note = (
                f"慢性窗口有效负荷日 {active}/{CHRONIC_CTL_DAYS}"
                f"（< {MIN_CHRONIC_ACTIVE_DAYS}），ratio 仅供参考"
                if uncertain
                else ""
            )
        out[d] = AcwrState(
            date=d,
            acute_ewma=ac,
            chronic_ewma=ch_val,
            ratio=ratio,
            tsb_42d=round(tsb, 2),
            monotony_7d=monotony,
            weekly_strain=strain,
            acwr_uncertain=is_unc,
            sufficient=suf,
            note=note,
        )
        prev_ac, prev_ch = ac, ch
        d += dt.timedelta(days=1)
    return out


def acwr_on(
    loads: dict[dt.date, float], as_of: dt.date, *, lookback_start: dt.date | None = None
) -> AcwrState:
    start = lookback_start or (as_of - dt.timedelta(days=CHRONIC_CTL_DAYS - 1))
    return acwr_series(loads, start, as_of)[as_of]


def load_metrics_on(
    loads: dict[dt.date, float], as_of: dt.date, *, lookback_days: int = 84
) -> dict[str, float | int | bool | None]:
    """计算截至 ``as_of`` 的 ATL(7d) / CTL(42d) / TSB / ACWR / Monotony / 连续休息天数。"""
    start = as_of - dt.timedelta(days=max(CHRONIC_CTL_DAYS, lookback_days) - 1)
    st = acwr_series(loads, start, as_of)[as_of]

    streak = 0
    cur = as_of - dt.timedelta(days=1)
    while cur >= start and float(loads.get(cur, 0.0)) <= 0:
        streak += 1
        cur -= dt.timedelta(days=1)

    atl, ctl, tsb = round(st.acute_ewma, 2), round(st.chronic_ewma, 2), round(st.tsb_42d, 2)
    acwr = round(st.ratio, 3) if st.ratio is not None else None
    return {
        "atl": atl,
        "ctl": ctl,
        "ctl_42d": ctl,
        "atl_7d": atl,
        "tsb": tsb,
        "tsb_42d": tsb,
        "acwr": acwr,
        "acwr_42d": acwr,
        "acwr_uncertain": st.acwr_uncertain,
        "monotony_7d": st.monotony_7d,
        "weekly_strain": st.weekly_strain,
        "rest_days_streak": streak,
    }
