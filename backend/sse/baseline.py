"""统计学个体基线监控、SWC/Z-Score/CV/STEN、副交感饱和双轨解耦与亚极量心率修正。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class BaselineStats:
    metric: str
    n: int
    mean: float
    std: float
    swc_02: float
    swc_05: float
    cv_pct: float
    p10: float
    p90: float
    mature: bool


def _percentile(sorted_vals: Sequence[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = (len(sorted_vals) - 1) * pct
    lo = int(pos)
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = pos - lo
    return float(sorted_vals[lo]) * (1.0 - frac) + float(sorted_vals[hi]) * frac


def compute_ln_rmssd(rmssd_ms: float | None) -> float | None:
    if rmssd_ms is None or rmssd_ms <= 0:
        return None
    return math.log(float(rmssd_ms))


def compute_ln_rmssd_rr_ratio(rmssd_ms: float | None, rhr_bpm: float | None) -> float | None:
    """``ln(rMSSD) / R-R``（R-R 间期 = 60 / RHR 秒，保量纲可读）。"""
    if rmssd_ms is None or rhr_bpm is None or rmssd_ms <= 0 or rhr_bpm <= 0:
        return None
    rr_sec = 60.0 / float(rhr_bpm)
    return math.log(float(rmssd_ms)) / rr_sec


def compute_rolling_baseline(
    metric: str,
    values: Sequence[float],
    *,
    min_samples: int = 14,
) -> BaselineStats | None:
    clean = [float(v) for v in values if v is not None]
    n = len(clean)
    if n == 0:
        return None
    mean = sum(clean) / n
    if n > 1:
        var = sum((x - mean) ** 2 for x in clean) / (n - 1)
        std = math.sqrt(max(0.0, var))
    else:
        std = 0.0
    sorted_vals = sorted(clean)
    cv_pct = (std / abs(mean) * 100.0) if abs(mean) > 1e-9 else 0.0
    return BaselineStats(
        metric=metric,
        n=n,
        mean=round(mean, 6),
        std=round(std, 6),
        swc_02=round(0.2 * std, 6),
        swc_05=round(0.5 * std, 6),
        cv_pct=round(cv_pct, 3),
        p10=round(_percentile(sorted_vals, 0.10), 6),
        p90=round(_percentile(sorted_vals, 0.90), 6),
        mature=n >= min_samples,
    )


def z_score(
    value: float,
    mean: float,
    std: float,
    *,
    lower_is_better: bool = False,
    std_floor: float = 1e-6,
) -> float:
    """标准化 Z-Score（统一正值代表更好/更恢复，负值代表变差/疲劳）。"""
    denom = max(float(std), float(std_floor))
    z = (float(value) - float(mean)) / denom
    return -z if lower_is_better else z


def is_meaningful_change(delta: float, swc: float, cv_pct: float, mean: float) -> bool:
    """``|ΔX| > max(SWC, 1.5 * CV)`` 判定真实生理变化而非噪声。"""
    te_abs = abs(mean) * (float(cv_pct) / 100.0)
    return abs(float(delta)) > max(float(swc), 1.5 * te_abs)


def to_t_score(z: float) -> float:
    return round(10.0 * float(z) + 50.0, 2)


def to_sten(z: float) -> float:
    return round(max(1.0, min(10.0, 2.0 * float(z) + 5.5)), 2)


def detect_parasympathetic_saturation(
    *,
    ln_rmssd_z: float | None,
    rhr_bpm: float | None,
    rhr_baseline: float | None,
    rhr_is_14d_low: bool = False,
    wellness_good: bool = True,
) -> bool:
    """副交感神经饱和防误判护栏（Spec v3.1.0 §3.4(1) / T-18）。

    当 ``ln_rmssd`` 下降（``z <= -1.0``）但 R-R 同步拉长（RHR 低于基线或创 14 日新低）
    且主观/其他客观恢复未伴随交感亢奋时，判定为副交感饱和而非交感应激过度训练。
    """
    if ln_rmssd_z is None or ln_rmssd_z > -1.0:
        return False
    rhr_very_low = rhr_is_14d_low or (
        rhr_bpm is not None and rhr_baseline is not None and rhr_bpm <= rhr_baseline - 2.0
    )
    return bool(rhr_very_low and wellness_good)


@dataclass(frozen=True, slots=True)
class HrExAdjustmentResult:
    raw_pct_change: float
    temp_corrected_pct_change: float
    altitude_red_flag: bool
    note: str = ""


def adjust_hr_ex_environment(
    hr_ex_bpm: float,
    hr_ex_baseline_bpm: float,
    *,
    temp_delta_c: float = 0.0,
    altitude_m: float = 0.0,
) -> HrExAdjustmentResult:
    """标准化亚极量运动心率 ``HR_ex`` 高温修正（+1% / +10°C）与高海拔 > +4% 红旗。"""
    if hr_ex_baseline_bpm <= 0:
        return HrExAdjustmentResult(0.0, 0.0, False)
    raw_pct = (float(hr_ex_bpm) - float(hr_ex_baseline_bpm)) / float(hr_ex_baseline_bpm) * 100.0
    # 升温 +10°C 允许心率上浮 +1%，因此从异常升高值中扣除热漂移容差
    heat_allowance_pct = max(0.0, float(temp_delta_c) / 10.0 * 1.0)
    corrected = raw_pct - heat_allowance_pct
    alt_flag = altitude_m >= 1500.0 and corrected > 4.0
    note = (
        f"高海拔({altitude_m:.0f}m)亚极量心率异常抬升 +{corrected:.1f}% (>+4%): 高反/潜伏感染红旗"
        if alt_flag else ""
    )
    return HrExAdjustmentResult(
        raw_pct_change=round(raw_pct, 2),
        temp_corrected_pct_change=round(corrected, 2),
        altitude_red_flag=alt_flag,
        note=note,
    )


__all__ = [
    "BaselineStats",
    "HrExAdjustmentResult",
    "adjust_hr_ex_environment",
    "compute_ln_rmssd",
    "compute_ln_rmssd_rr_ratio",
    "compute_rolling_baseline",
    "detect_parasympathetic_saturation",
    "is_meaningful_change",
    "to_sten",
    "to_t_score",
    "z_score",
]
