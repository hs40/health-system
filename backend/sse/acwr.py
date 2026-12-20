"""7:28 EWMA ACWR（5 档）、42:7 CTL/ATL/TSB、Foster 单一性（含 %CV<13% 与周增幅>30%护栏）。"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from sse.schemas import AcwrZone

ACUTE_DAYS_ACWR = 7
CHRONIC_DAYS_ACWR = 28
ATL_DAYS = 7
CTL_DAYS = 42
DEFAULT_ACWR_FLOOR = 10.0


def ewma_alpha(days: int) -> float:
    return 2.0 / (float(days) + 1.0)


def classify_acwr_zone_5(ratio: float | None) -> AcwrZone:
    """Spec v3.1.0 §3.3 5 档 ACWR 风险分区。"""
    if ratio is None:
        return AcwrZone.NOT_AVAILABLE
    if ratio < 0.80:
        return AcwrZone.UNDERTRAINING
    if ratio <= 1.30:
        return AcwrZone.SWEET_SPOT
    if ratio < 1.50:
        return AcwrZone.CAUTION
    if ratio < 2.00:
        return AcwrZone.YELLOW_FLAG
    return AcwrZone.RED_FLAG


@dataclass(frozen=True, slots=True)
class FosterMonotonyResult:
    weekly_total: float
    mean_7d: float
    sd_7d: float
    monotony: float
    strain: float
    cv_pct: float
    monotony_alert: bool
    resistance_monotony_collapse: bool


def foster_monotony_cv(
    series_7d: Sequence[float],
    *,
    is_resistance: bool = False,
) -> FosterMonotonyResult:
    """计算 7 天 Foster 单一性（防除零 ε=1e-6）、劳损与 %CV < 13% 抗阻坍塌警告。"""
    vals = [max(0.0, float(x)) for x in series_7d]
    if not vals:
        return FosterMonotonyResult(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, False, False)
    n = len(vals)
    total = sum(vals)
    mean = total / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in vals) / n)
    if mean <= 0.0:
        return FosterMonotonyResult(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, False, False)
    monotony = mean / (sd + 1e-6)
    # 抗阻 %CV < 13% 针对有效训练组/课间波浪或连续负荷单调；有训练量且 sd/mean < 0.13 触发
    cv_pct = (sd / mean) * 100.0
    collapse = is_resistance and cv_pct < 13.0
    return FosterMonotonyResult(
        weekly_total=round(total, 2),
        mean_7d=round(mean, 2),
        sd_7d=round(sd, 2),
        monotony=round(monotony, 4),
        strain=round(total * monotony, 2),
        cv_pct=round(cv_pct, 2),
        monotony_alert=monotony > 2.0,
        resistance_monotony_collapse=collapse,
    )


def ewma_series(
    loads: Mapping[dt.date, float],
    start: dt.date,
    end: dt.date,
    days: int,
) -> dict[dt.date, float]:
    """按日递推 EWMA（缺失日/休息日按 0.0 参与，首日取 ``loads.get(start, 0.0)``）。"""
    a = ewma_alpha(days)
    out: dict[dt.date, float] = {}
    prev: float | None = None
    d = start
    while d <= end:
        load = max(0.0, float(loads.get(d, 0.0) or 0.0))
        prev = load if prev is None else a * load + (1.0 - a) * prev
        out[d] = prev
        d += dt.timedelta(days=1)
    return out


@dataclass(frozen=True, slots=True)
class EwmaAcwr728Point:
    date: dt.date
    acute_ewma_7d: float
    chronic_ewma_28d: float
    ratio: float | None
    zone: AcwrZone
    monotony_7d: float
    strain_7d: float
    cv_pct: float
    monotony_alert: bool
    resistance_monotony_collapse: bool
    active_days_28d: int
    acwr_uncertain: bool


def compute_ewma_acwr_7_28(
    loads: Mapping[dt.date, float],
    start: dt.date,
    end: dt.date,
    *,
    floor: float = DEFAULT_ACWR_FLOOR,
    min_active_days: int = 10,
    is_resistance: bool = False,
) -> dict[dt.date, EwmaAcwr728Point]:
    """Spec v3.1.0 §3.3 7:28 EWMA ACWR（λ_a=0.25, λ_c=2/29）与 5 档风控。"""
    acute = ewma_series(loads, start, end, ACUTE_DAYS_ACWR)
    chronic = ewma_series(loads, start, end, CHRONIC_DAYS_ACWR)
    out: dict[dt.date, EwmaAcwr728Point] = {}
    d = start
    while d <= end:
        ac = acute[d]
        ch = chronic[d]
        active = sum(
            1 for i in range(CHRONIC_DAYS_ACWR)
            if float(loads.get(d - dt.timedelta(days=i), 0.0) or 0.0) > 0.0
        )
        w7 = [
            float(loads.get(d - dt.timedelta(days=i), 0.0) or 0.0)
            for i in range(ACUTE_DAYS_ACWR)
        ]
        foster = foster_monotony_cv(w7, is_resistance=is_resistance)
        if ch <= 0.0:
            ratio = None
            uncertain = True
        else:
            ratio = round(ac / max(ch, floor), 4)
            uncertain = active < min_active_days
        out[d] = EwmaAcwr728Point(
            date=d,
            acute_ewma_7d=ac,
            chronic_ewma_28d=ch,
            ratio=ratio,
            zone=classify_acwr_zone_5(ratio),
            monotony_7d=foster.monotony,
            strain_7d=foster.strain,
            cv_pct=foster.cv_pct,
            monotony_alert=foster.monotony_alert,
            resistance_monotony_collapse=foster.resistance_monotony_collapse,
            active_days_28d=active,
            acwr_uncertain=uncertain,
        )
        d += dt.timedelta(days=1)
    return out


@dataclass(frozen=True, slots=True)
class CtlAtlTsbPoint:
    date: dt.date
    ctl_42d: float
    atl_7d: float
    tsb_42d: float


def compute_ctl_atl_tsb_42_7(
    loads: Mapping[dt.date, float],
    start: dt.date,
    end: dt.date,
) -> dict[dt.date, CtlAtlTsbPoint]:
    """42:7 EWMA 体能（CTL）、疲劳（ATL）与表现状态（TSB）。"""
    atl_s = ewma_series(loads, start, end, ATL_DAYS)
    ctl_s = ewma_series(loads, start, end, CTL_DAYS)
    out: dict[dt.date, CtlAtlTsbPoint] = {}
    prev_ctl: float | None = None
    prev_atl: float | None = None
    d = start
    while d <= end:
        c_val, a_val = ctl_s[d], atl_s[d]
        tsb = (prev_ctl - prev_atl) if (prev_ctl is not None and prev_atl is not None) else 0.0
        out[d] = CtlAtlTsbPoint(
            date=d,
            ctl_42d=c_val,
            atl_7d=a_val,
            tsb_42d=round(tsb, 2),
        )
        prev_ctl, prev_atl = c_val, a_val
        d += dt.timedelta(days=1)
    return out


def compute_banister_impulse_response(
    loads: Mapping[dt.date, float],
    start: dt.date,
    end: dt.date,
    *,
    tau1: float = 42.0,
    tau2: float = 7.0,
    k1: float = 1.0,
    k2: float = 2.0,
) -> dict[dt.date, CtlAtlTsbPoint]:
    """Banister 指数脉冲响应模型（e^(-1/tau)，默认 k2/k1 = 2.0，Core Spec §3.5）。"""
    import math

    decay1 = math.exp(-1.0 / max(1.0, float(tau1)))
    decay2 = math.exp(-1.0 / max(1.0, float(tau2)))
    fit = 0.0
    fat = 0.0
    out: dict[dt.date, CtlAtlTsbPoint] = {}
    d = start
    while d <= end:
        w = max(0.0, float(loads.get(d, 0.0) or 0.0))
        fit = fit * decay1 + w
        fat = fat * decay2 + w
        perf = k1 * fit - k2 * fat
        out[d] = CtlAtlTsbPoint(
            date=d,
            ctl_42d=round(fit, 3),
            atl_7d=round(fat, 3),
            tsb_42d=round(perf, 3),
        )
        d += dt.timedelta(days=1)
    return out


def weekly_spike_pct(current_week_load: float, prev_week_load: float) -> tuple[float, bool]:
    """周负荷环比增幅（> 30% 触发 P2 伤病悬崖硬红线）。"""
    if prev_week_load <= 0:
        return 0.0, False
    pct = (float(current_week_load) - float(prev_week_load)) / float(prev_week_load) * 100.0
    return round(pct, 2), pct > 30.0


__all__ = [
    "ACUTE_DAYS_ACWR",
    "ATL_DAYS",
    "CHRONIC_DAYS_ACWR",
    "CTL_DAYS",
    "DEFAULT_ACWR_FLOOR",
    "CtlAtlTsbPoint",
    "EwmaAcwr728Point",
    "FosterMonotonyResult",
    "classify_acwr_zone_5",
    "compute_banister_impulse_response",
    "compute_ctl_atl_tsb_42_7",
    "compute_ewma_acwr_7_28",
    "ewma_alpha",
    "ewma_series",
    "foster_monotony_cv",
    "weekly_spike_pct",
]
