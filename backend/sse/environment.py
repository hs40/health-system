"""确定性环境修正子引擎（WBGT 6级、10-14天热习服、Lambert 热心率漂移、高原衰减、风寒 WCT）。"""

from __future__ import annotations

from sse.schemas import (
    AltitudeZone,
    ColdRisk,
    EnvironmentAdjustment,
    EnvironmentInput,
    HeatRisk,
)


def classify_wbgt(wbgt_c: float | None, ambient_temp_c: float | None) -> HeatRisk:
    if wbgt_c is not None:
        w = float(wbgt_c)
        if w >= 30.1:
            return HeatRisk.EXTREME
        if w >= 27.9:
            return HeatRisk.VERY_HIGH
        if w >= 25.7:
            return HeatRisk.HIGH
        if w >= 22.3:
            return HeatRisk.MODERATE
        if w >= 18.4:
            return HeatRisk.CAUTION
        return HeatRisk.NORMAL
    if ambient_temp_c is not None and ambient_temp_c >= 28.0:
        return HeatRisk.MODERATE
    return HeatRisk.NORMAL


def lambert_heat_drift(ambient_temp_c: float | None) -> tuple[tuple[int, int], bool]:
    """Lambert (1998) 高温心率漂移允许区间与节奏/间歇取消线。"""
    if ambient_temp_c is None:
        return (0, 0), False
    t = float(ambient_temp_c)
    if t > 26.5:
        return (5, 8), True
    if t >= 21.0:
        return (5, 8), False
    if t >= 15.5:
        return (2, 4), False
    return (0, 0), False


def evaluate_environment(env: EnvironmentInput) -> EnvironmentAdjustment:
    """Spec v3.1.0 §4.3 全确定性环境修正计算。"""
    heat_risk = classify_wbgt(env.wbgt_c, env.ambient_temp_c)
    pace_mult = 1.0
    vol_mult = 1.0
    rest_mult = 1.0
    warmup_ext = 0
    force_indoor = False
    switch_anchor = False
    cap_zone: str | None = None
    advisories: list[str] = []

    # 1) 高温热应力 + 10-14天热习服
    if heat_risk is HeatRisk.CAUTION:
        advisories.append("WBGT CAUTION：每 15-20 min 补液并监控心率漂移")
    elif heat_risk is HeatRisk.MODERATE:
        pace_mult = min(pace_mult, 0.95)
        rest_mult = max(rest_mult, 1.25)
        switch_anchor = True
        advisories.append("WBGT MODERATE：配速/功率 ×0.95，组间歇 +25%，切换 HR/RPE 锚定")
    elif heat_risk is HeatRisk.HIGH:
        pace_mult = min(pace_mult, 0.90)
        vol_mult = min(vol_mult, 0.85)
        switch_anchor = True
        advisories.append("WBGT HIGH：配速/功率 ×0.90，容量 ×0.85")
    elif heat_risk is HeatRisk.VERY_HIGH:
        switch_anchor = True
        if env.heat_acclimatization_days < 10:
            cap_zone = "Z2"
            advisories.append(
                "WBGT VERY_HIGH 且未完成热习服：取消户外 Z4-Z6 高强课，降级至 Z2 或转室内"
            )
        else:
            vol_mult = min(vol_mult, 0.75)
            advisories.append("WBGT VERY_HIGH（已习服）：容量 ×0.75")
    elif heat_risk is HeatRisk.EXTREME:
        force_indoor = True
        advisories.append("WBGT EXTREME (>=30.1°C)：熔断户外剧烈耐力/HIIT，强制转室内")

    if heat_risk in (HeatRisk.MODERATE, HeatRisk.HIGH, HeatRisk.VERY_HIGH):
        d = int(env.heat_acclimatization_days)
        if d <= 3:
            vol_mult = min(vol_mult, 0.65)
            cap_zone = "Z2"
            advisories.append(f"热习服 Day {d} (0-3)：户外有氧容量 ×0.65，锁定 <=Z2")
        elif d <= 7:
            vol_mult = min(vol_mult, 0.80)
            if cap_zone is None:
                cap_zone = "Z3"
            advisories.append(f"热习服 Day {d} (4-7)：户外有氧容量 ×0.80，锁定 <=Z3")
        elif d <= 10:
            vol_mult = min(vol_mult, 0.90)
            advisories.append(f"热习服 Day {d} (8-10)：户外有氧容量 ×0.90")

    drift_bpm, cancel_tempo = lambert_heat_drift(env.ambient_temp_c)
    if cancel_tempo:
        advisories.append("气温 >26.5°C（Lambert）：取消间歇/节奏配速考核，改轻松跑")

    # 2) 高海拔低氧修正
    alt = float(env.altitude_m or 0.0)
    vo2_factor = round(max(0.55, 1.0 - 0.0001 * max(0.0, alt - 1500.0)), 4)
    if alt < 1500.0:
        alt_zone = AltitudeZone.SEA_LEVEL
    elif alt <= 2500.0:
        alt_zone = AltitudeZone.MODERATE
    elif alt <= 3500.0:
        alt_zone = AltitudeZone.HIGH
        if env.altitude_acclimatization_days < 7:
            vol_mult = min(vol_mult, 0.80)
            advisories.append("高海拔(2500-3500m)前7天：禁止 Z5-Z6，容量 ×0.80")
    else:
        alt_zone = AltitudeZone.VERY_HIGH
        if env.altitude_acclimatization_days < 14:
            vol_mult = min(vol_mult, 0.65)
            advisories.append("极高海拔(>3500m)前14天：仅允许低中强有氧，容量 ×0.65")

    if alt >= 1500.0 and env.altitude_acclimatization_days < 7:
        pace_mult = min(pace_mult, vo2_factor)
        switch_anchor = True
        advisories.append(f"海拔 {alt:.0f}m 未习服：VO2max 折算 {vo2_factor:.2f}，切换 HR/RPE 锚定")

    # 3) 严寒 WCT 修正
    cold_risk = ColdRisk.NORMAL
    if env.wind_chill_c is not None:
        wct = float(env.wind_chill_c)
        if wct <= -27.0:
            cold_risk = ColdRisk.EXTREME
            warmup_ext = max(warmup_ext, 8)
            force_indoor = True
            advisories.append("风寒 EXTREME (WCT <= -27°C)：强制转室内有氧/力量，延长热身 >=8 min")
        elif wct <= -15.0:
            cold_risk = ColdRisk.CAUTION
            warmup_ext = max(warmup_ext, 8)
            advisories.append("风寒 CAUTION (WCT <= -15°C)：延长热身 +8 min，注意 EIB 呼吸防护")

    return EnvironmentAdjustment(
        heat_risk=heat_risk,
        cold_risk=cold_risk,
        altitude_zone=alt_zone,
        pace_power_multiplier=round(pace_mult, 4),
        volume_multiplier=round(vol_mult, 4),
        vo2max_altitude_factor=vo2_factor,
        lambert_hr_drift_bpm=drift_bpm,
        warm_up_extension_min=warmup_ext,
        rest_interval_multiplier=round(rest_mult, 2),
        switch_to_hr_rpe_anchor=switch_anchor,
        cancel_outdoor_tempo_interval=cancel_tempo,
        force_indoor_cardio=force_indoor,
        intensity_cap_zone=cap_zone,
        advisories=advisories,
    )


__all__ = ["classify_wbgt", "evaluate_environment", "lambert_heat_drift"]
