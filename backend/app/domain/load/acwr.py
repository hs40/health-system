"""训练负荷域 —— 双轨 7:28 EWMA ACWR（5 档）+ 42:7 CTL-ATL-TSB + Foster 单一性。

委托 ``sse.acwr`` 纯计算内核：
- ACWR：7 天急性 / 28 天慢性 EWMA（``λ_a=0.25``, ``λ_c=2/29``），5 档分区；
- CTL/ATL/TSB：42 天 / 7 天 EWMA（``λ_ctl=2/43``, ``λ_atl=2/8``）；
- 双轨：有氧轨（HRSS）与力量轨（Volume Load kg）独立计算 7:28 ACWR。
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass

from app.domain.load.types import AcwrState
from sse import acwr as sse_acwr

ACWR_VERSION = "3.0.0"
ACUTE_DAYS = 7
CHRONIC_ACWR_DAYS = 28
CHRONIC_CTL_DAYS = 42
CTL_FLOOR = 10.0
STRENGTH_VL_FLOOR = 1000.0
MIN_CHRONIC_ACTIVE_DAYS = 14


def foster_monotony_strain(series_7d: Sequence[float]) -> tuple[float, float]:
    """计算 7 天 Foster 单一性与周压力值（委托 ``sse.acwr.foster_monotony_cv``）。"""
    res = sse_acwr.foster_monotony_cv(series_7d)
    return round(res.monotony, 4), round(res.strain, 2)


def alpha(days: int) -> float:
    return sse_acwr.ewma_alpha(days)


def ewma_series(
    loads: dict[dt.date, float], start: dt.date, end: dt.date, days: int
) -> dict[dt.date, float]:
    return sse_acwr.ewma_series(loads, start, end, days)


def acwr_series(
    loads: dict[dt.date, float],
    start: dt.date,
    end: dt.date,
    *,
    floor: float = CTL_FLOOR,
    is_resistance: bool = False,
) -> dict[dt.date, AcwrState]:
    """计算 ``[start, end]`` 每日 7:28 EWMA ACWR（5 档）、42:7 CTL-ATL-TSB 与 Foster 单一性。"""
    ctl_pts = sse_acwr.compute_ctl_atl_tsb_42_7(loads, start, end)
    ewma_28 = sse_acwr.compute_ewma_acwr_7_28(
        loads,
        start,
        end,
        floor=floor,
        min_active_days=MIN_CHRONIC_ACTIVE_DAYS,
        is_resistance=is_resistance,
    )
    out: dict[dt.date, AcwrState] = {}
    d = start
    while d <= end:
        c_pt = ctl_pts[d]
        a_pt = ewma_28[d]
        active = a_pt.active_days_28d
        uncertain = active < MIN_CHRONIC_ACTIVE_DAYS
        if a_pt.chronic_ewma_28d <= 0:
            ratio, is_unc, suf = None, True, False
            note = "慢性 EWMA 为 0，ACWR 不可计算"
        else:
            ratio, is_unc, suf = a_pt.ratio, uncertain, not uncertain
            note = (
                f"慢性窗口有效负荷日 {active}/{CHRONIC_ACWR_DAYS}"
                f"（< {MIN_CHRONIC_ACTIVE_DAYS}），ratio 仅供参考"
                if uncertain
                else ""
            )
        out[d] = AcwrState(
            date=d,
            acute_ewma=c_pt.atl_7d,
            chronic_ewma=c_pt.ctl_42d,
            ratio=ratio,
            tsb_42d=c_pt.tsb_42d,
            monotony_7d=a_pt.monotony_7d,
            weekly_strain=a_pt.strain_7d,
            cv_pct=a_pt.cv_pct,
            acwr_uncertain=is_unc,
            sufficient=suf,
            note=note,
            chronic_28d_ewma=a_pt.chronic_ewma_28d,
        )
        d += dt.timedelta(days=1)
    return out


def acwr_on(
    loads: dict[dt.date, float],
    as_of: dt.date,
    *,
    lookback_start: dt.date | None = None,
    floor: float = CTL_FLOOR,
    is_resistance: bool = False,
) -> AcwrState:
    start = lookback_start or (as_of - dt.timedelta(days=CHRONIC_CTL_DAYS - 1))
    return acwr_series(loads, start, as_of, floor=floor, is_resistance=is_resistance)[as_of]


@dataclass(frozen=True, slots=True)
class DualTrackAcwrResult:
    aerobic: AcwrState
    strength: AcwrState
    combined: AcwrState
    strength_volume_7d_kg: float
    strength_volume_28d_ewma: float


def dual_track_acwr_on(
    aerobic_loads: dict[dt.date, float],
    strength_vl_loads: dict[dt.date, float],
    combined_loads: dict[dt.date, float],
    as_of: dt.date,
    *,
    lookback_start: dt.date | None = None,
) -> DualTrackAcwrResult:
    """计算有氧轨、力量轨与综合轨的独立 7:28 EWMA ACWR 与 42:7 CTL/ATL/TSB。"""
    start = lookback_start or (as_of - dt.timedelta(days=CHRONIC_CTL_DAYS * 2))
    aer_st = acwr_on(aerobic_loads, as_of, lookback_start=start, floor=CTL_FLOOR)
    str_st = acwr_on(
        strength_vl_loads, as_of, lookback_start=start, floor=STRENGTH_VL_FLOOR, is_resistance=True
    )
    comb_st = acwr_on(combined_loads, as_of, lookback_start=start, floor=CTL_FLOOR)
    str_7d = round(
        sum(
            float(strength_vl_loads.get(as_of - dt.timedelta(days=i), 0.0) or 0.0)
            for i in range(7)
        ),
        1,
    )
    return DualTrackAcwrResult(
        aerobic=aer_st,
        strength=str_st,
        combined=comb_st,
        strength_volume_7d_kg=str_7d,
        strength_volume_28d_ewma=round(str_st.chronic_28d_ewma, 1),
    )


def load_metrics_on(
    loads: dict[dt.date, float], as_of: dt.date, *, lookback_days: int = 84
) -> dict[str, float | int | bool | None]:
    """计算截至 ``as_of`` 的 ATL(7d) / CTL(42d) / TSB / 7:28 ACWR / Monotony / 连续休息天数。"""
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
        "cv_pct": st.cv_pct,
        "rest_days_streak": streak,
    }
