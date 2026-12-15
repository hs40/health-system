"""跨模态个人常数标定（纯函数）：3 锚点拟合 Volume Load (kg) ↔ Aerobic HRSS 换算系数。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from statistics import median


@dataclass(frozen=True, slots=True)
class DailyCalibrationSample:
    """单日历史训练与次日客观恢复代价样本（由宿主构造并传入，零 IO）。"""

    aerobic_hrss: float = 0.0
    strength_vl_kg: float = 0.0
    strength_hrss: float = 0.0
    next_day_ln_rmssd_delta_z: float | None = None
    next_day_rhr_delta_z: float | None = None  # 已正向化（RHR升高为负）
    next_day_bb_delta_z: float | None = None
    exclude_confounder: bool = False  # 夜班 / 饮酒 / 睡眠 < 6h


@dataclass(frozen=True, slots=True)
class VlCalibrationResult:
    vl_to_hrss_k: float
    vl_ref_kg: float
    method: str
    anchor1_k_physio: float | None
    anchor2_k_median: float | None
    anchor2_k_p75: float | None
    anchor3_k_hr_floor: float | None
    n_aerobic_days: int
    n_strength_days: int
    n_anchor1_aerobic: int
    n_anchor1_strength: int
    notes: list[str] = field(default_factory=list)


def _recovery_cost(s: DailyCalibrationSample) -> float | None:
    """合成次日客观恢复代价 ΔR（正值越大代表次日恢复消耗越大）。"""
    parts: list[float] = []
    if s.next_day_ln_rmssd_delta_z is not None:
        parts.append(-float(s.next_day_ln_rmssd_delta_z))
    if s.next_day_rhr_delta_z is not None:
        parts.append(-float(s.next_day_rhr_delta_z))
    if s.next_day_bb_delta_z is not None:
        parts.append(-float(s.next_day_bb_delta_z))
    if not parts:
        return None
    return max(0.0, sum(parts) / len(parts))


def _no_intercept_slope(
    xs: Sequence[float], ys: Sequence[float], *, min_samples: int = 5
) -> float | None:
    if len(xs) < min_samples:
        return None
    denom = sum(x * x for x in xs)
    if denom <= 1e-9:
        return None
    slope = sum(x * y for x, y in zip(xs, ys, strict=True)) / denom
    return slope if slope > 0 else None


def _percentile(sorted_vals: Sequence[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    idx = (len(sorted_vals) - 1) * pct
    lo = int(idx)
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = idx - lo
    return float(sorted_vals[lo]) * (1.0 - frac) + float(sorted_vals[hi]) * frac


def calibrate_vl_to_hrss(
    samples: Sequence[DailyCalibrationSample],
    *,
    min_anchor1_samples: int = 5,
    reference_hrss: float = 50.0,
) -> VlCalibrationResult:
    """三锚点客观拟合个人 ``vl_to_hrss_k`` 与 ``vl_ref_kg``。

    - 锚点 1（主锚）：单模态训练日次日客观恢复代价 ΔR_{t+1} 无截距斜率比 ``β_s / β_a``；
    - 锚点 2（分布基线）：正常单模态课 ``Median(HRSS) / Median(VL)`` 与 P75 比值；
    - 锚点 3（心血管下界）：力量课心率 HRSS 与 VL 的中位比 ``k_hr_floor``，护栏 ``k > k_floor``。
    """
    notes: list[str] = []
    pure_aer = [s for s in samples if s.aerobic_hrss > 5.0 and s.strength_vl_kg <= 0.0]
    pure_str = [s for s in samples if s.strength_vl_kg > 100.0 and s.aerobic_hrss <= 0.0]

    # 锚点 1：剔除夜班/饮酒/睡眠<6h 混杂日
    a1_aer_x: list[float] = []
    a1_aer_y: list[float] = []
    for s in pure_aer:
        if s.exclude_confounder:
            continue
        cost = _recovery_cost(s)
        if cost is not None:
            a1_aer_x.append(s.aerobic_hrss)
            a1_aer_y.append(cost)

    a1_str_x: list[float] = []
    a1_str_y: list[float] = []
    for s in pure_str:
        if s.exclude_confounder:
            continue
        cost = _recovery_cost(s)
        if cost is not None:
            a1_str_x.append(s.strength_vl_kg)
            a1_str_y.append(cost)

    k_physio: float | None = None
    if len(a1_aer_x) >= min_anchor1_samples and len(a1_str_x) >= min_anchor1_samples:
        beta_a = _no_intercept_slope(a1_aer_x, a1_aer_y, min_samples=min_anchor1_samples)
        beta_s = _no_intercept_slope(a1_str_x, a1_str_y, min_samples=min_anchor1_samples)
        if beta_a is not None and beta_s is not None and beta_a > 0:
            k_physio = beta_s / beta_a
        else:
            notes.append("锚点 1 生理斜率未呈正向单调，已降级采用分布基线锚点")
    else:
        notes.append(
            f"锚点 1 干净单模态样本不足（有氧 {len(a1_aer_x)} / 力量 {len(a1_str_x)} "
            f"< {min_anchor1_samples}），回退锚点 2"
        )

    # 锚点 2：分布基线（中位数 & P75）
    aer_vals = sorted(s.aerobic_hrss for s in pure_aer)
    str_vals = sorted(s.strength_vl_kg for s in pure_str)
    k_med: float | None = None
    k_p75: float | None = None
    if aer_vals and str_vals:
        med_a, med_s = median(aer_vals), median(str_vals)
        p75_a, p75_s = _percentile(aer_vals, 0.75), _percentile(str_vals, 0.75)
        if med_s > 0:
            k_med = med_a / med_s
        if p75_s > 0:
            k_p75 = p75_a / p75_s

    # 锚点 3：力量课心率下界
    hr_ratios = [
        s.strength_hrss / s.strength_vl_kg
        for s in pure_str
        if s.strength_hrss > 0 and s.strength_vl_kg > 0
    ]
    k_floor = median(hr_ratios) if hr_ratios else None

    # 融合与下界保护
    if k_physio is not None and k_med is not None:
        # 锚点 1 为主，锚点 2 做温和正则防止小样本偏移
        k_final = 0.70 * k_physio + 0.30 * k_med
        method = "anchor1_physio_blended"
    elif k_physio is not None:
        k_final = k_physio
        method = "anchor1_physio"
    elif k_med is not None:
        k_final = k_med
        method = "anchor2_distribution_median"
    elif k_floor is not None:
        k_final = k_floor * 1.25
        method = "anchor3_hr_floor_scaled"
    else:
        raise ValueError("历史有效单模态训练样本不足，无法标定个人 Volume Load 换算常数")

    if k_floor is not None and k_final <= k_floor:
        notes.append(
            f"拟合系数 {k_final:.6f} 低于力量心率下界 {k_floor:.6f}，已上调至下界 1.15x"
        )
        k_final = k_floor * 1.15

    vl_ref = round(reference_hrss / k_final, 1) if k_final > 0 else 0.0
    return VlCalibrationResult(
        vl_to_hrss_k=round(k_final, 6),
        vl_ref_kg=vl_ref,
        method=method,
        anchor1_k_physio=round(k_physio, 6) if k_physio is not None else None,
        anchor2_k_median=round(k_med, 6) if k_med is not None else None,
        anchor2_k_p75=round(k_p75, 6) if k_p75 is not None else None,
        anchor3_k_hr_floor=round(k_floor, 6) if k_floor is not None else None,
        n_aerobic_days=len(pure_aer),
        n_strength_days=len(pure_str),
        n_anchor1_aerobic=len(a1_aer_x),
        n_anchor1_strength=len(a1_str_x),
        notes=notes,
    )


__all__ = [
    "DailyCalibrationSample",
    "VlCalibrationResult",
    "calibrate_vl_to_hrss",
]
