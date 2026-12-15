"""S3.3 5 大器械 + 第 6 居家无器械适配器（功率车扭矩比/划船机 D-2 引子/泳池/SkiErg/居家）。"""

from __future__ import annotations

from sse_specialized.contracts import GuardrailViolationError


def treadmill_session_adapter(
    mas_mps: float,
    work_sec: int,
    intensity_pct_mas: float,
    incline_pct: float = 1.0,
) -> dict[str, object]:
    """跑步机适配器：默认 1% 坡度补偿户外风阻，短间歇严禁依靠瞬时心率。"""
    target_mps = mas_mps * (intensity_pct_mas / 100.0)
    return {
        "equipment": "treadmill",
        "speed_kmh": round(target_mps * 3.6, 1),
        "incline_pct": incline_pct,
        "work_sec": work_sec,
        "pacing_note": "提前 5 秒上带调速，仅盯速度与时长，不看心率表",
    }


def power_bike_torque_ratio(
    cadence_low_rpm: float = 60.0,
    cadence_high_rpm: float = 120.0,
) -> float:
    """恒定功率 P = Torque * ω 下，低踏频(60) vs 高踏频(120) 曲柄扭矩比值必为 2.0。"""
    if cadence_low_rpm <= 0 or cadence_high_rpm <= 0:
        raise ValueError("Cadence RPM must be positive.")
    return round(cadence_high_rpm / cadence_low_rpm, 3)


def power_bike_session_adapter(
    map_w: float,
    work_sec: int,
    intensity_pct_map: float = 100.0,
    cadence_rpm: int = 95,
) -> dict[str, object]:
    """功率车适配器（无离心冲击，适合力量前 24h CR-06 下肢保护）。"""
    target_w = round(map_w * (intensity_pct_map / 100.0), 1)
    return {
        "equipment": "power_bike",
        "target_watts": target_w,
        "cadence_rpm": cadence_rpm,
        "torque_ratio_vs_120rpm": power_bike_torque_ratio(float(cadence_rpm), 120.0),
        "work_sec": work_sec,
    }


def rower_taper_workout(
    days_to_race: int,
    cp_w: float = 280.0,
    requested_weapon: str | None = None,
) -> dict[str, object]:
    """划船机 Holt 范式与赛前 Taper：赛前<=14天禁长间歇；D-2 自动推送 Plews 引子课。"""
    if days_to_race <= 14 and requested_weapon == "LONG_HIIT":
        raise GuardrailViolationError(
            "HIIT-ROWER-TAPER",
            f"赛前 D-{days_to_race} 减量期严禁安排 LONG_HIIT 长间歇耗竭课。",
            safe_fallback={"weapon": "SHORT_HIIT", "primer": "3x3min@102%CP"},
        )
    if days_to_race == 2:
        return {
            "equipment": "rower",
            "protocol": "PLEWS_D2_PRIMER",
            "intervals": "3 x 3 min @ 102% CP + 4 min rest",
            "target_watts": round(cp_w * 1.02, 1),
            "intensity_pct_cp": 102.0,
            "forbid_long_hiit": True,
        }
    return {
        "equipment": "rower",
        "protocol": "HOLT_4MIN_MAX_INTERVAL" if days_to_race > 14 else "SHORT_HIIT_PRIMER",
        "target_watts": round(cp_w * (1.05 if days_to_race > 14 else 1.0), 1),
        "forbid_long_hiit": days_to_race <= 14,
    }


def pool_css_session_adapter(
    css_sec_per_100m: float,
    reps: int = 8,
    rep_dist_m: int = 100,
    offset_sec_per_100m: float = 0.0,
    rest_sec: int = 15,
) -> dict[str, object]:
    """泳池 CSS 间歇适配器：支持按 CSS±偏移秒数输出每百米配速靶心。"""
    target_100m = max(35.0, css_sec_per_100m + offset_sec_per_100m)
    return {
        "equipment": "swimming_pool",
        "reps": reps,
        "rep_distance_m": rep_dist_m,
        "target_sec_per_100m": round(target_100m, 1),
        "rest_sec": rest_sec,
    }


def skierg_session_adapter(cp_w: float = 220.0, work_sec: int = 30) -> dict[str, object]:
    """SkiErg 上肢主导无冲击适配器（CR-06 保护下肢深蹲日）。"""
    return {
        "equipment": "skierg",
        "target_watts": round(cp_w * 1.10, 1),
        "work_sec": work_sec,
        "impact_level": "zero_lower_limb_eccentric",
    }


def home_no_equipment_hiit(
    work_sec: int = 20,
    relief_sec: int = 40,
    rounds: int = 12,
    low_impact_mode: bool = False,
    hr_anchor_allowed: bool | None = None,
) -> dict[str, object]:
    """第 6 适配器：居家无器械 HIIT（供宿主 PersonalPolicyOverlay 无器械场景无缝调用）。"""
    if low_impact_mode:
        movements = ["shadow_boxing_fast", "plank_shoulder_taps", "speed_squat_no_jump"]
    else:
        movements = ["burpee_step_back", "high_knees_sprint_in_place", "mountain_climbers"]
    return {
        "equipment": "home_no_equipment",
        "work_sec": work_sec,
        "relief_sec": relief_sec,
        "rounds": rounds,
        "movements": movements,
        "hr_anchor_allowed": (
            hr_anchor_allowed if hr_anchor_allowed is not None else (work_sec >= 90)
        ),
        "pacing_anchor": "RPE 8-9 / 最大可控动作频率（禁止心率区控强）",
    }
