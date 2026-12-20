"""有氧与单次内部/外部负荷量化（Banister TRIMP 双标度、HRSS、Edwards、Lucia、Manzi 等）。"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from sse.load.hr import cold_start_lthr

TrimpScaleMode = Literal["morton_1990", "mcguigan_simplified"]


def _trimp_coeffs(sex: str, mode: TrimpScaleMode) -> tuple[float, float]:
    is_female = str(sex or "male").lower() == "female"
    b = 1.67 if is_female else 1.92
    if mode == "mcguigan_simplified":
        return 1.0, b
    a = 0.86 if is_female else 0.64
    return a, b


def _hrr_clip(hr_bpm: float, hr_max: float, hr_rest: float) -> float:
    span = float(hr_max) - float(hr_rest)
    if span <= 0:
        return 0.0
    return max(0.0, min(1.0, (float(hr_bpm) - float(hr_rest)) / span))


def banister_trimp_avg(
    duration_min: float,
    avg_hr_bpm: float,
    hr_max: float,
    hr_rest: float,
    *,
    sex: str = "male",
    trimp_scale_mode: TrimpScaleMode = "mcguigan_simplified",
) -> float:
    """平均心率 Banister TRIMP（无逐秒/区间数据时降级使用）。"""
    if duration_min <= 0 or hr_max <= hr_rest:
        return 0.0
    r = _hrr_clip(avg_hr_bpm, hr_max, hr_rest)
    a, b = _trimp_coeffs(sex, trimp_scale_mode)
    return float(duration_min) * r * a * math.exp(b * r)


def banister_trimp_1s(
    hr_samples: Sequence[tuple[float, float] | Mapping[str, Any]],
    hr_max: float,
    hr_rest: float,
    *,
    sex: str = "male",
    trimp_scale_mode: TrimpScaleMode = "mcguigan_simplified",
    max_gap_sec: float = 10.0,
) -> tuple[float, float]:
    """逐秒/变步长离散积分 Banister TRIMP，返回 ``(trimp, valid_integrated_sec)``。

    清洗规则（Spec v3.1.0 §3.2(2)）：
    - 仅保留 ``[30.0, 230.0] bpm`` 有效采样点；
    - 跳过非单调采样（``dt <= 0``）；
    - 相邻采样间隔 ``dt > 10 s`` 判为暂停或传感器断连，该段不计入积分。
    """
    if hr_max <= hr_rest or not hr_samples:
        return 0.0, 0.0

    cleaned: list[tuple[float, float]] = []
    for item in hr_samples:
        if isinstance(item, Mapping):
            t_raw = item.get("t_sec", item.get("t"))
            h_raw = item.get("hr_bpm", item.get("hr", item.get("heart_rate")))
        elif hasattr(item, "t_sec") and hasattr(item, "hr_bpm"):
            t_raw, h_raw = item.t_sec, item.hr_bpm
        else:
            t_raw, h_raw = item[0], item[1]
        if t_raw is None or h_raw is None:
            continue
        t_val, h_val = float(t_raw), float(h_raw)
        if 30.0 <= h_val <= 230.0:
            cleaned.append((t_val, h_val))

    if len(cleaned) < 2:
        return 0.0, 0.0

    a, b = _trimp_coeffs(sex, trimp_scale_mode)
    total = valid_sec = 0.0
    prev_t = cleaned[0][0]
    for t_val, h_val in cleaned[1:]:
        dt_sec = t_val - prev_t
        prev_t = t_val
        if dt_sec <= 0.0 or dt_sec > max_gap_sec:
            continue
        r = _hrr_clip(h_val, hr_max, hr_rest)
        total += (dt_sec / 60.0) * r * a * math.exp(b * r)
        valid_sec += dt_sec
    return total, valid_sec


def hrss_from_trimp(
    trimp_value: float,
    *,
    hr_max: int,
    hr_rest: int,
    lthr_bpm: int | None = None,
    sex: str = "male",
    trimp_scale_mode: TrimpScaleMode = "mcguigan_simplified",
) -> float:
    """将 Banister TRIMP 换算为个体 ``60 min @ LTHR = 100`` 锚定 HRSS。"""
    if trimp_value <= 0 or hr_max <= hr_rest:
        return 0.0
    eff_lthr = (
        int(lthr_bpm) if (lthr_bpm is not None and lthr_bpm > hr_rest + 10)
        else cold_start_lthr(hr_max, hr_rest)
    )
    trimp_60_lthr = max(
        1e-6,
        banister_trimp_avg(
            60.0, eff_lthr, hr_max, hr_rest, sex=sex, trimp_scale_mode=trimp_scale_mode
        ),
    )
    return round(100.0 * float(trimp_value) / trimp_60_lthr, 3)


def edwards_trimp(zone_minutes: Mapping[int, float]) -> float:
    """Edwards 五区线性加权 TRIMP（Z1×1 + Z2×2 + Z3×3 + Z4×4 + Z5×5）。"""
    total = 0.0
    for z in range(1, 6):
        mins = float(zone_minutes.get(z, 0.0) or 0.0)
        if mins > 0:
            total += mins * float(z)
    return round(total, 3)


def lucia_trimp(t_below_vt1_min: float, t_vt1_vt2_min: float, t_above_vt2_min: float) -> float:
    """Lucia 通气阈三区加权负荷。"""
    return round(
        1.0 * max(0.0, t_below_vt1_min)
        + 2.0 * max(0.0, t_vt1_vt2_min)
        + 3.0 * max(0.0, t_above_vt2_min),
        3,
    )


def manzi_itrimp(
    hr_samples: Sequence[tuple[float, float] | Mapping[str, Any]],
    hr_max: float,
    hr_rest: float,
    *,
    a: float,
    b: float,
    max_gap_sec: float = 10.0,
) -> float:
    """Manzi 个体血乳酸曲线拟合指数权重 iTRIMP。"""
    if hr_max <= hr_rest or len(hr_samples) < 2:
        return 0.0
    pts: list[tuple[float, float]] = []
    for item in hr_samples:
        if isinstance(item, Mapping):
            t_raw, h_raw = item.get("t_sec", item.get("t")), item.get("hr_bpm", item.get("hr"))
        elif hasattr(item, "t_sec") and hasattr(item, "hr_bpm"):
            t_raw, h_raw = item.t_sec, item.hr_bpm
        else:
            t_raw, h_raw = item[0], item[1]
        if t_raw is not None and h_raw is not None and 30.0 <= float(h_raw) <= 230.0:
            pts.append((float(t_raw), float(h_raw)))
    if len(pts) < 2:
        return 0.0
    total = 0.0
    prev_t = pts[0][0]
    for t_val, h_val in pts[1:]:
        dt_sec = t_val - prev_t
        prev_t = t_val
        if dt_sec <= 0.0 or dt_sec > max_gap_sec:
            continue
        r = _hrr_clip(h_val, hr_max, hr_rest)
        total += (dt_sec / 60.0) * r * float(a) * math.exp(float(b) * r)
    return round(total, 3)


def power_tss(duration_sec: float, normalized_power_w: float, ftp_w: float) -> float:
    """Coggan 功率 TSS = (t * NP * IF) / (FTP * 3600) * 100。"""
    if duration_sec <= 0 or normalized_power_w <= 0 or ftp_w <= 0:
        return 0.0
    if_val = float(normalized_power_w) / float(ftp_w)
    num = float(duration_sec) * float(normalized_power_w) * if_val
    return round(num / (float(ftp_w) * 3600.0) * 100.0, 2)


def minetti_ngp_factor(grade: float) -> float:
    """Minetti (2002) 坡度跑步代谢代价因子（平路 = 1.0）。"""
    g = max(-0.25, min(0.25, float(grade)))
    cr = 155.4 * g**5 - 30.4 * g**4 - 43.3 * g**3 + 46.3 * g**2 + 19.5 * g + 3.6
    return max(0.55, min(2.20, cr / 3.6))


def minetti_ngp_rtss(
    ngp_speeds_with_dt: Sequence[tuple[float, float]], lt_pace_sec_per_km: float
) -> float | None:
    """30s 滚动四次方坡度校正 rTSS（按实际耗时 30 秒时间加权，兼容 1s / 5s 采样）。"""
    if lt_pace_sec_per_km <= 0:
        return None
    v_lt = 1000.0 / float(lt_pace_sec_per_km)
    rolling: list[tuple[float, float]] = []
    win: deque[tuple[float, float]] = deque()
    win_t = 0.0
    win_tv = 0.0
    for dt_s, v in ngp_speeds_with_dt:
        if dt_s <= 0 or v <= 0:
            continue
        dt_f, v_f = float(dt_s), float(v)
        win.append((dt_f, v_f))
        win_t += dt_f
        win_tv += dt_f * v_f
        while len(win) > 1 and win_t > 30.0:
            old_dt, old_v = win.popleft()
            win_t -= old_dt
            win_tv -= old_dt * old_v
        rolling.append((dt_f, (win_tv / win_t) / v_lt))
    total_t = sum(dt_s for dt_s, _ in rolling)
    if total_t < 60.0:
        return None
    if_np = (sum(dt_s * (r**4) for dt_s, r in rolling) / total_t) ** 0.25
    return round(100.0 * (total_t / 3600.0) * (if_np**2), 2)


def met_minutes(mets: float, duration_min: float) -> float:
    return round(max(0.0, float(mets)) * max(0.0, float(duration_min)), 2)


def srpe_load(duration_min: float, srpe: float) -> float:
    return round(max(0.0, float(duration_min)) * max(0.0, min(10.0, float(srpe))), 2)


@dataclass(frozen=True, slots=True)
class HrLoadFallbackResult:
    method: Literal["banister_1s", "edwards_zones", "banister_avg", "srpe", "missing"]
    trimp_value: float
    hrss_value: float | None
    valid_sec: float = 0.0


def compute_hr_load_with_fallback(
    *,
    hr_max: int,
    hr_rest: int,
    lthr_bpm: int | None = None,
    sex: str = "male",
    trimp_scale_mode: TrimpScaleMode = "mcguigan_simplified",
    hr_samples: Sequence[tuple[float, float] | Mapping[str, Any]] | None = None,
    hr_zone_minutes: Mapping[int, float] | None = None,
    avg_hr_bpm: float | None = None,
    duration_min: float = 0.0,
    srpe: float | None = None,
) -> HrLoadFallbackResult:
    """心率负荷四级回退链：逐秒 Banister → Edwards 5区 → 均心率 Banister → sRPE。"""
    if hr_samples:
        val_1s, valid_sec = banister_trimp_1s(
            hr_samples, hr_max, hr_rest, sex=sex, trimp_scale_mode=trimp_scale_mode
        )
        if valid_sec > 0 and val_1s > 0:
            hrss = hrss_from_trimp(
                val_1s, hr_max=hr_max, hr_rest=hr_rest, lthr_bpm=lthr_bpm,
                sex=sex, trimp_scale_mode=trimp_scale_mode,
            )
            return HrLoadFallbackResult("banister_1s", round(val_1s, 3), hrss, valid_sec)

    if hr_zone_minutes and sum(max(0.0, float(v)) for v in hr_zone_minutes.values()) > 0:
        ed = edwards_trimp(hr_zone_minutes)
        return HrLoadFallbackResult("edwards_zones", ed, None, 0.0)

    if duration_min > 0 and avg_hr_bpm is not None and avg_hr_bpm > 30:
        val_avg = banister_trimp_avg(
            duration_min, avg_hr_bpm, hr_max, hr_rest, sex=sex, trimp_scale_mode=trimp_scale_mode
        )
        hrss = hrss_from_trimp(
            val_avg, hr_max=hr_max, hr_rest=hr_rest, lthr_bpm=lthr_bpm,
            sex=sex, trimp_scale_mode=trimp_scale_mode,
        )
        return HrLoadFallbackResult("banister_avg", round(val_avg, 3), hrss, duration_min * 60.0)

    if duration_min > 0 and srpe is not None:
        return HrLoadFallbackResult("srpe", srpe_load(duration_min, srpe), None, 0.0)

    return HrLoadFallbackResult("missing", 0.0, None, 0.0)


__all__ = [
    "HrLoadFallbackResult",
    "TrimpScaleMode",
    "banister_trimp_1s",
    "banister_trimp_avg",
    "compute_hr_load_with_fallback",
    "edwards_trimp",
    "hrss_from_trimp",
    "lucia_trimp",
    "manzi_itrimp",
    "met_minutes",
    "minetti_ngp_factor",
    "minetti_ngp_rtss",
    "power_tss",
    "srpe_load",
]
