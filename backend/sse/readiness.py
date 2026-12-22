"""多源融合准备度评分（T2/T1/T0 自动降级）、APRE 20% 1RM 速度触发与 FOR/NFOR/OTS 状态机。"""

from __future__ import annotations

import math
from dataclasses import dataclass

from sse.baseline import adjust_hr_ex_environment, detect_parasympathetic_saturation, z_score
from sse.schemas import (
    DailyTelemetry,
    DataTier,
    OtClassification,
    ReadinessState,
    ReadinessZone,
)


def _clamp(v: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, float(v)))


def _score_from_z(z: float) -> float:
    return _clamp(75.0 + 15.0 * z)


def _sleep_score_from_hours(hours: float) -> float:
    h = float(hours)
    if h < 5.0:
        return _clamp(35.0 * (h / 5.0))
    if h < 6.0:
        return _clamp(35.0 + (h - 5.0) * 20.0)
    if h >= 8.0:
        return min(100.0, 85.0 + (h - 8.0) * 10.0)
    return 55.0 + (h - 6.0) * 15.0


def _load_score_from_acwr(acwr: float, monotony_7d: float | None = None) -> float:
    a = float(acwr)
    if 0.80 <= a <= 1.30:
        base = 92.5
    elif a < 0.80:
        base = _clamp(65.0 + 25.0 * (a / 0.80))
    elif a < 1.50:
        base = 85.0 - ((a - 1.30) / 0.20) * 20.0
    elif a < 2.00:
        base = 45.0 - ((a - 1.50) / 0.50) * 25.0
    else:
        base = 15.0
    if monotony_7d is not None and monotony_7d > 2.0:
        base -= 10.0
    return _clamp(base)


def detect_data_tier(
    telemetry: DailyTelemetry,
    has_wearable_load: bool = True,
    *,
    has_hrv_baseline: bool = True,
) -> DataTier:
    """自动判定数据降级层级（T2 全源 / T1 穿戴客观 / T0 纯主观降级）。"""
    has_hrv = telemetry.ln_rmssd is not None or telemetry.rmssd_ms is not None
    has_wearable = has_hrv or any(
        v is not None
        for v in (
            telemetry.rhr_bpm,
            telemetry.sleep_score,
            telemetry.sleep_hours,
            telemetry.body_battery_morning,
        )
    )
    if not has_wearable:
        return DataTier.TIER_0_SUBJECTIVE_ONLY
    if has_hrv and has_hrv_baseline and telemetry.wellness is not None and has_wearable_load:
        return DataTier.TIER_2_FULL
    return DataTier.TIER_1_WEARABLE


@dataclass(frozen=True, slots=True)
class ReadinessContext:
    ln_rmssd_baseline_mean: float | None = None
    ln_rmssd_baseline_std: float | None = None
    rhr_baseline_mean: float | None = None
    rhr_baseline_std: float | None = None
    rhr_is_14d_low: bool = False
    acwr_ratio: float | None = None
    monotony_7d: float | None = None
    ambient_temp_delta_c: float = 0.0
    altitude_m: float = 0.0
    hooper_low_fatigue_days: int = 0
    performance_drop_pct: float = 0.0
    deload_2w_failed: bool = False
    has_wearable_load: bool = True
    consecutive_rhr_elevated_days: int = 0


def assess_readiness(
    telemetry: DailyTelemetry,
    ctx: ReadinessContext | None = None,
) -> ReadinessState:
    """融合可用维度计算准备度（0–100）、分级信号灯、速度触发与过度训练分类。"""
    c = ctx or ReadinessContext()
    tier = detect_data_tier(
        telemetry,
        has_wearable_load=c.has_wearable_load,
        has_hrv_baseline=(c.ln_rmssd_baseline_mean is not None),
    )
    notes: list[str] = []

    sub_scores: list[tuple[float, float]] = []
    eff_ln_rmssd = telemetry.ln_rmssd
    if eff_ln_rmssd is None and telemetry.rmssd_ms is not None and telemetry.rmssd_ms > 0:
        eff_ln_rmssd = math.log(float(telemetry.rmssd_ms))

    ln_z: float | None = None
    if eff_ln_rmssd is not None and c.ln_rmssd_baseline_mean is not None:
        ln_z = z_score(
            eff_ln_rmssd,
            c.ln_rmssd_baseline_mean,
            c.ln_rmssd_baseline_std if c.ln_rmssd_baseline_std is not None else 0.15,
            lower_is_better=False,
            std_floor=0.05,
        )

    # 副交感神经饱和检测（T-18）：提前至 HRV 评分前，命中后豁免低 HRV 扣分
    wellness_good = (
        telemetry.wellness is None or telemetry.wellness.hooper_positive_sum >= 16.0
    )
    para_sat = detect_parasympathetic_saturation(
        ln_rmssd_z=ln_z,
        rhr_bpm=telemetry.rhr_bpm,
        rhr_baseline=c.rhr_baseline_mean,
        rhr_is_14d_low=c.rhr_is_14d_low,
        wellness_good=wellness_good,
    )
    if para_sat:
        notes.append("识别为副交感神经饱和（Parasympathetic Saturation）：排除假红旗过度训练误判")

    if tier is DataTier.TIER_2_FULL:
        w_hrv, w_rhr, w_sleep, w_wellness, w_acwr = 0.30, 0.15, 0.15, 0.25, 0.15
    elif tier is DataTier.TIER_1_WEARABLE:
        w_hrv, w_rhr, w_sleep, w_wellness, w_acwr = 0.0, 0.20, 0.20, 0.40, 0.20
    else:
        w_hrv, w_rhr, w_sleep, w_wellness, w_acwr = 0.0, 0.0, 0.0, 0.65, 0.35

    if ln_z is not None and w_hrv > 0:
        if para_sat:
            s_hrv = 80.0
        else:
            s_hrv = _score_from_z(ln_z)
            if (
                ln_z <= -1.0
                and telemetry.rhr_bpm is not None
                and c.rhr_baseline_mean is not None
                and telemetry.rhr_bpm - c.rhr_baseline_mean > 3.0
            ):
                s_hrv = _clamp(s_hrv - 10.0)
        sub_scores.append((w_hrv, s_hrv))

    if telemetry.rhr_bpm is not None and c.rhr_baseline_mean is not None and w_rhr > 0:
        rhr_z = z_score(
            telemetry.rhr_bpm,
            c.rhr_baseline_mean,
            c.rhr_baseline_std if c.rhr_baseline_std is not None else 3.0,
            lower_is_better=True,
            std_floor=2.0,
        )
        sub_scores.append((w_rhr, _score_from_z(rhr_z)))

    if w_sleep > 0:
        if telemetry.sleep_score is not None and telemetry.sleep_hours is not None:
            capped_sleep = min(
                _clamp(telemetry.sleep_score), _sleep_score_from_hours(telemetry.sleep_hours)
            )
            sub_scores.append((w_sleep, capped_sleep))
        elif telemetry.sleep_score is not None:
            sub_scores.append((w_sleep, _clamp(telemetry.sleep_score)))
        elif telemetry.sleep_hours is not None:
            sub_scores.append((w_sleep, _sleep_score_from_hours(telemetry.sleep_hours)))
        elif telemetry.body_battery_morning is not None:
            sub_scores.append((w_sleep, _clamp(telemetry.body_battery_morning)))

    if telemetry.wellness is not None and w_wellness > 0:
        w_abs = _clamp((telemetry.wellness.hooper_positive_sum - 4.0) / 24.0 * 100.0)
        sub_scores.append((w_wellness, w_abs))

    if c.acwr_ratio is not None and w_acwr > 0:
        sub_scores.append((w_acwr, _load_score_from_acwr(c.acwr_ratio, c.monotony_7d)))

    if sub_scores:
        w_sum = sum(w for w, _ in sub_scores)
        score = round(sum(w * s for w, s in sub_scores) / w_sum, 1)
    else:
        score = 75.0
        notes.append("无有效生理维度，默认中性准备度 75.0")

    # 亚极量心率环境热漂移与高海拔校正（先于 ENDURANCE_OT 判定）
    hr_ex_res = None
    hr_ex_corrected_delta_bpm: float | None = None
    if telemetry.hr_ex_bpm is not None and telemetry.hr_ex_baseline_bpm is not None:
        hr_ex_res = adjust_hr_ex_environment(
            telemetry.hr_ex_bpm,
            telemetry.hr_ex_baseline_bpm,
            temp_delta_c=c.ambient_temp_delta_c,
            altitude_m=c.altitude_m,
        )
        hr_ex_corrected_delta_bpm = (
            hr_ex_res.temp_corrected_pct_change / 100.0 * float(telemetry.hr_ex_baseline_bpm)
        )

    # 过度训练分级状态机（T-19 / T-18）
    ot_class = OtClassification.NONE
    if c.deload_2w_failed:
        ot_class = OtClassification.OTS
        notes.append("减量 2 周仍未回升：疑似 OTS，熔断高强处方")
    elif (
        telemetry.testosterone_cortisol_ratio_change_pct is not None
        and telemetry.testosterone_cortisol_ratio_change_pct <= -30.0
    ):
        ot_class = OtClassification.HIGH_VOLUME_OT
        notes.append("T/C 比值下降 >30%：分类为高容量型过度训练 (HIGH_VOLUME_OT)")
    elif (
        (
            telemetry.sj_20pct_1rm_peak_velocity_ms is not None
            and telemetry.sj_baseline_3d_velocity_ms is not None
            and telemetry.sj_baseline_3d_velocity_ms > 0
            and (
                (telemetry.sj_20pct_1rm_peak_velocity_ms - telemetry.sj_baseline_3d_velocity_ms)
                / telemetry.sj_baseline_3d_velocity_ms
                <= -0.10
            )
        )
        or (
            telemetry.sprint_velocity_change_pct is not None
            and telemetry.sprint_velocity_change_pct <= -5.0
        )
    ):
        ot_class = OtClassification.HIGH_INTENSITY_OT
        notes.append("爆发速度/冲刺速度先于 1RM 下滑：预警高强度型过度训练 (HIGH_INTENSITY_OT)")
    elif (
        (
            telemetry.rhr_bpm is not None
            and c.rhr_baseline_mean is not None
            and telemetry.rhr_bpm - c.rhr_baseline_mean >= 5.0
            and (c.consecutive_rhr_elevated_days >= 3 or c.hooper_low_fatigue_days >= 3)
        )
        or (hr_ex_corrected_delta_bpm is not None and hr_ex_corrected_delta_bpm > 7.0)
    ):
        ot_class = OtClassification.ENDURANCE_OT
        notes.append("连续 >=3 天晨脉 >=+5 bpm 或次最大心率 >+7 bpm：触发耐力过度训练拦截")
    elif c.hooper_low_fatigue_days > 7 or c.performance_drop_pct >= 10.0:
        ot_class = OtClassification.NFOR
        notes.append("持续高疲劳 >7 天或性能下降 >=10%：判定 NFOR 风险")

    if hr_ex_res is not None and hr_ex_res.altitude_red_flag:
        notes.append(hr_ex_res.note)
        if ot_class is OtClassification.NONE:
            ot_class = OtClassification.ENDURANCE_OT

    # APRE 20% 1RM 蹲跳峰值速度触发器（±3%）
    vel_drop = vel_boost = False
    vel_mult_adj = 1.0
    if (
        telemetry.sj_20pct_1rm_peak_velocity_ms is not None
        and telemetry.sj_baseline_3d_velocity_ms is not None
        and telemetry.sj_baseline_3d_velocity_ms > 0
    ):
        pct = (
            (telemetry.sj_20pct_1rm_peak_velocity_ms - telemetry.sj_baseline_3d_velocity_ms)
            / telemetry.sj_baseline_3d_velocity_ms
        )
        if pct <= -0.03:
            vel_drop = True
            vel_mult_adj = 0.75
            notes.append(
                f"20% 1RM 蹲跳速度下降 {pct * 100:.1f}% (<= -3%)：当日爆发/大重量组数下调 25%"
            )
        elif pct >= 0.03:
            vel_boost = True
            notes.append(f"20% 1RM 蹲跳速度上升 +{pct * 100:.1f}% (>= +3%)：神经准备度优良")

    # 分级信号灯
    if score >= 80.0:
        zone, vol_mult, cap = ReadinessZone.GREEN, 1.00, "无限制（允许 Z4-Z5 / >=85% 1RM）"
    elif score >= 65.0:
        zone, vol_mult, cap = ReadinessZone.YELLOW, 0.85, "微降 5%（RIR+1）"
    elif score >= 45.0:
        zone, vol_mult, cap = ReadinessZone.ORANGE, 0.55, "<= Z2 (<=75% HRmax) / <= 70% 1RM"
    else:
        zone, vol_mult, cap = ReadinessZone.RED, 0.0, "强制休息或 <= 20 min 极低强散步/拉伸"

    if vel_drop:
        vol_mult = round(min(vol_mult, vel_mult_adj), 2)

    anchor = "RPE / RIR" if tier is DataTier.TIER_0_SUBJECTIVE_ONLY else "HR / Pace / %1RM"
    return ReadinessState(
        score=score,
        zone=zone,
        data_tier=tier,
        volume_multiplier=vol_mult,
        intensity_cap=cap,
        ot_classification=ot_class,
        parasympathetic_saturation=para_sat,
        velocity_drop_triggered=vel_drop,
        velocity_boost_triggered=vel_boost,
        intensity_anchor=anchor,
        notes=notes,
    )


__all__ = ["ReadinessContext", "assess_readiness", "detect_data_tier"]
