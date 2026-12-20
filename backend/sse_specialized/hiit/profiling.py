"""S3.1 HIIT 与耐力生理能力画像计算引擎（MAS/MAP/ASR/APR/30-15 IFT/CS-CP/CSS）。"""

from __future__ import annotations

from typing import Literal

COD_PENALTY_BY_SEVERITY: dict[str, float] = {
    "none": 0.0,
    "low": 0.03,
    "mid": 0.05,
    "high": 0.07,
}


def calc_mas_map(
    six_min_run_distance_m: float | None = None,
    *,
    duration_sec: float = 360.0,
    ift_30_15_v_kmh: float | None = None,
    ift_to_mas_factor: float = 0.93,
) -> dict[str, float]:
    """计算最大有氧速度 MAS（m/s）与最大有氧速度对应配速/30-15 IFT 0.93 换算。"""
    mas_from_6min: float | None = None
    if six_min_run_distance_m is not None and duration_sec > 0:
        mas_from_6min = six_min_run_distance_m / duration_sec

    mas_from_ift: float | None = None
    map_kmh_from_ift: float | None = None
    if ift_30_15_v_kmh is not None:
        map_kmh_from_ift = ift_30_15_v_kmh * ift_to_mas_factor
        mas_from_ift = map_kmh_from_ift / 3.6

    primary_mas = mas_from_6min if mas_from_6min is not None else (mas_from_ift or 0.0)
    out: dict[str, float] = {
        "mas_mps": round(primary_mas, 3),
        "mas_kmh": round(primary_mas * 3.6, 2),
        "pace_sec_per_km": round(1000.0 / primary_mas, 1) if primary_mas > 0 else 0.0,
    }
    if map_kmh_from_ift is not None:
        out["ift_converted_mas_kmh"] = round(map_kmh_from_ift, 2)
        out["ift_converted_mas_mps"] = round(mas_from_ift or 0.0, 3)
        out["ift_to_mas_factor"] = ift_to_mas_factor
    return out


def calc_asr_apr_target(
    mas_or_map: float,
    mss_or_mpp: float,
    pct_reserve: float = 0.25,
) -> dict[str, float]:
    """计算无氧速度储备 ASR（或功率储备 APR = MPP - MAP）与靶向目标值。"""
    reserve = max(0.0, mss_or_mpp - mas_or_map)
    target = mas_or_map + reserve * pct_reserve
    return {
        "baseline_mas_or_map": round(mas_or_map, 3),
        "peak_mss_or_mpp": round(mss_or_mpp, 3),
        "reserve_asr_or_apr": round(reserve, 3),
        "pct_reserve": round(pct_reserve, 3),
        "target_speed_or_power": round(target, 3),
    }


def calc_ift_distance(
    v_ift_kmh: float,
    work_sec: float = 30.0,
    *,
    intensity_pct_ift: float = 100.0,
    cod_severity: Literal["none", "low", "mid", "high"] = "mid",
) -> dict[str, float]:
    """30-15 IFT 折返跑单段距离，按变向 COD 负荷扣除 3%-7% 加速减耗。"""
    penalty = COD_PENALTY_BY_SEVERITY[cod_severity]
    raw_speed_mps = (v_ift_kmh / 3.6) * (intensity_pct_ift / 100.0)
    raw_dist = raw_speed_mps * work_sec
    adj_dist = raw_dist * (1.0 - penalty)
    return {
        "raw_distance_m": round(raw_dist, 2),
        "cod_penalty_pct": round(penalty * 100.0, 1),
        "adjusted_target_distance_m": round(adj_dist, 2),
    }


def calc_cs_cp_model(
    trial1_work_or_dist: float,
    t1_sec: float,
    trial2_work_or_dist: float,
    t2_sec: float,
    *,
    is_power_watts: bool = False,
) -> dict[str, float]:
    """2-参数临界速度/临界功率模型：CS=(D2-D1)/(t2-t1), D'=D1-CS*t1 或 CP/W'。"""
    if t2_sec == t1_sec:
        raise ValueError("Two trials must have different durations.")
    if t1_sec > t2_sec:
        trial1_work_or_dist, trial2_work_or_dist = trial2_work_or_dist, trial1_work_or_dist
        t1_sec, t2_sec = t2_sec, t1_sec

    val1 = trial1_work_or_dist * t1_sec if is_power_watts else trial1_work_or_dist
    val2 = trial2_work_or_dist * t2_sec if is_power_watts else trial2_work_or_dist

    slope = (val2 - val1) / (t2_sec - t1_sec)
    reserve = val1 - slope * t1_sec
    if is_power_watts:
        return {
            "cp_w": round(slope, 1),
            "w_prime_j": round(max(0.0, reserve), 1),
        }
    return {
        "cs_mps": round(slope, 3),
        "cs_pace_sec_per_km": round(1000.0 / slope, 1) if slope > 0 else 0.0,
        "d_prime_m": round(max(0.0, reserve), 1),
    }


def calc_swimming_css(t400_sec: float, t200_sec: float) -> dict[str, float]:
    """游泳临界游速 CSS = (400 - 200) / (T400 - T200) 与百米基准秒数。"""
    diff = t400_sec - t200_sec
    if diff <= 0:
        raise ValueError("T400 must be strictly greater than T200.")
    css_mps = 200.0 / diff
    css_100m_sec = 100.0 / css_mps
    return {
        "css_mps": round(css_mps, 3),
        "css_sec_per_100m": round(css_100m_sec, 2),
    }
