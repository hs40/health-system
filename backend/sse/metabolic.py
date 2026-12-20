"""ACSM 五大运动代谢计算方程、心肺田野测试、FRIEND 常模与体成分计算（纯计算、无 IO）。"""

from __future__ import annotations

from sse.schemas import (
    FitnessAssessmentInput,
    FitnessNormResult,
    MetabolicCalcInput,
    MetabolicCalcOutput,
    Sex,
)

# Spec v3.1.0 §8.1(2) FRIEND 注册库百分位常模表（5th, 10th, 25th, 50th, 75th, 90th, 95th）
_FriendRow = tuple[int, int, tuple[float, float, float, float, float, float, float]]
FRIEND_NORMS: dict[str, list[_FriendRow]] = {
    "male": [
        (20, 29, (29.0, 32.1, 40.1, 48.0, 55.2, 61.8, 66.3)),
        (30, 39, (27.2, 30.2, 35.9, 42.4, 49.2, 56.5, 59.8)),
        (40, 49, (24.2, 26.8, 31.9, 37.8, 45.0, 52.1, 55.6)),
        (50, 59, (20.9, 22.8, 27.1, 32.6, 39.7, 45.6, 50.7)),
        (60, 69, (17.4, 19.8, 23.7, 28.2, 34.5, 40.3, 43.0)),
        (70, 79, (16.3, 17.1, 20.4, 24.4, 30.4, 36.6, 39.7)),
    ],
    "female": [
        (20, 29, (21.7, 23.9, 30.5, 37.6, 44.7, 51.3, 56.0)),
        (30, 39, (19.0, 20.9, 25.3, 30.2, 36.1, 41.4, 45.9)),
        (40, 49, (17.0, 18.8, 22.1, 26.7, 32.4, 38.4, 41.7)),
        (50, 59, (16.0, 17.3, 19.9, 23.4, 27.6, 32.0, 35.9)),
        (60, 69, (13.4, 14.6, 17.2, 20.0, 23.8, 27.0, 29.4)),
        (70, 79, (13.1, 13.6, 15.6, 18.3, 20.8, 23.1, 24.1)),
    ],
}


def calculate_metabolic(inp: MetabolicCalcInput) -> MetabolicCalcOutput:
    """ACSM 五大运动模态毛/净 VO2、METs 与千卡消耗（Spec v3.1.0 §8.3 / T-11）。"""
    m = float(inp.body_mass_kg)
    g = float(inp.grade_decimal)
    valid = True
    note = ""

    if inp.modality == "walking":
        if inp.speed_m_per_min is None:
            raise ValueError("walking 缺少 speed_m_per_min")
        s = float(inp.speed_m_per_min)
        gross_vo2 = 3.5 + 0.1 * s + 1.8 * s * g
        valid = 50.0 <= s <= 100.0
    elif inp.modality == "running":
        if inp.speed_m_per_min is None:
            raise ValueError("running 缺少 speed_m_per_min")
        s = float(inp.speed_m_per_min)
        gross_vo2 = 3.5 + 0.2 * s + 0.9 * s * g
        valid = s >= 80.0
    elif inp.modality == "leg_cycling":
        if inp.work_rate_watts is None:
            raise ValueError("leg_cycling 缺少 work_rate_watts")
        w = float(inp.work_rate_watts)
        gross_vo2 = 7.0 + (10.8 * w) / m
        valid = 50.0 <= w <= 200.0
    elif inp.modality == "arm_cycling":
        if inp.work_rate_watts is None:
            raise ValueError("arm_cycling 缺少 work_rate_watts")
        w = float(inp.work_rate_watts)
        gross_vo2 = 3.5 + (18.0 * w) / m
        valid = 25.0 <= w <= 125.0
    else:  # stepping
        if inp.stepping_freq_per_min is None or inp.step_height_m is None:
            raise ValueError("stepping 缺少 stepping_freq_per_min 或 step_height_m")
        f = float(inp.stepping_freq_per_min)
        h = float(inp.step_height_m)
        gross_vo2 = 3.5 + 0.2 * f + 1.33 * 1.8 * h * f
        valid = 12.0 <= f <= 30.0

    if not valid:
        note = "输入速度/功率超出 ACSM 方程推荐适用区间"

    net_vo2 = max(0.0, gross_vo2 - 3.5)
    mets = gross_vo2 / 3.5
    gross_kcal = (gross_vo2 * m / 1000.0) * 5.0
    net_kcal = (net_vo2 * m / 1000.0) * 5.0
    return MetabolicCalcOutput(
        gross_vo2_ml_kg_min=round(gross_vo2, 2),
        net_vo2_ml_kg_min=round(net_vo2, 2),
        mets=round(mets, 2),
        gross_kcal_per_min=round(gross_kcal, 2),
        net_kcal_per_min=round(net_kcal, 2),
        within_validity_range=valid,
        note=note,
    )


def evaluate_fitness_norm(inp: FitnessAssessmentInput) -> FitnessNormResult:
    """估算 VO2max 并查 FRIEND 常模表评级（Spec v3.1.0 §8.1 / T-13）。"""
    if inp.measured_vo2max is not None:
        vo2, method = float(inp.measured_vo2max), "cpet_measured"
    elif inp.run_1_5mi_time_min is not None and inp.run_1_5mi_time_min > 0:
        vo2 = 3.5 + 483.0 / float(inp.run_1_5mi_time_min)
        method = "run_1_5mi"
    elif inp.cooper_12min_distance_m is not None:
        vo2 = (float(inp.cooper_12min_distance_m) - 504.9) / 44.73
        method = "cooper_12min"
    elif inp.balke_15min_distance_m is not None:
        vo2 = ((float(inp.balke_15min_distance_m) / 15.0) - 133.0) * 0.172 + 33.3
        method = "balke_15min"
    elif inp.rockport_1mi_time_min is not None and inp.rockport_end_hr_bpm is not None:
        sex_num = 1.0 if inp.sex is Sex.MALE else 0.0
        vo2 = (
            132.853
            - 0.1695 * float(inp.body_mass_kg)
            - 0.3877 * float(inp.age)
            + 6.315 * sex_num
            - 3.2649 * float(inp.rockport_1mi_time_min)
            - 0.1565 * float(inp.rockport_end_hr_bpm)
        )
        method = "rockport_1mi"
    else:
        raise ValueError("缺少有效心肺测试输入")

    sex_key = "female" if inp.sex is Sex.FEMALE else "male"
    row = next(
        (vals for lo, hi, vals in FRIEND_NORMS[sex_key] if lo <= inp.age <= hi),
        FRIEND_NORMS[sex_key][-1][2],
    )
    p5, p10, p25, p50, p75, p90, p95 = row
    if vo2 >= p95:
        cls_name, band = "Superior", ">=95th"
    elif vo2 >= p90:
        cls_name, band = "Excellent", "90th-94th"
    elif vo2 >= p75:
        cls_name, band = "Good", "75th-89th"
    elif vo2 >= p50:
        cls_name, band = "Above Average", "50th-74th"
    elif vo2 >= p25:
        cls_name, band = "Average", "25th-49th"
    elif vo2 >= p10:
        cls_name, band = "Below Average", "10th-24th"
    else:
        cls_name, band = ("Poor", "<10th" if vo2 >= p5 else "<5th")

    return FitnessNormResult(
        vo2max_ml_kg_min=round(vo2, 2),
        crf_classification=cls_name,
        percentile_band=band,
        method=method,
    )


def jackson_pollock_3site_body_fat(
    sex: Sex | str,
    age: int,
    sum_3_skinfolds_mm: float,
) -> tuple[float, float]:
    """Jackson-Pollock 3 点皮褶体密度 + Siri 公式估算体脂率（Core Spec §8.2）。

    返回 ``(body_density_g_cm3, body_fat_pct)``。
    """
    s = max(1.0, float(sum_3_skinfolds_mm))
    a = max(10.0, float(age))
    is_female = str(sex.value if isinstance(sex, Sex) else sex).lower() == "female"
    if is_female:
        db = 1.0994921 - 0.0009929 * s + 0.0000023 * (s**2) - 0.0001392 * a
    else:
        db = 1.10938 - 0.0008267 * s + 0.0000016 * (s**2) - 0.0002574 * a
    bf_pct = (495.0 / db) - 450.0
    return round(db, 5), round(max(2.0, min(60.0, bf_pct)), 2)


def classify_blood_pressure_acc_aha(systolic_mmhg: float, diastolic_mmhg: float) -> str:
    """ACC/AHA 血压分级（Core Spec §8.2）。"""
    sbp, dbp = float(systolic_mmhg), float(diastolic_mmhg)
    if sbp > 180.0 or dbp > 120.0:
        return "Hypertensive Crisis"
    if sbp >= 140.0 or dbp >= 90.0:
        return "Hypertension Stage 2"
    if sbp >= 130.0 or dbp >= 80.0:
        return "Hypertension Stage 1"
    if sbp >= 120.0 and dbp < 80.0:
        return "Elevated"
    return "Normal"


__all__ = [
    "FRIEND_NORMS",
    "calculate_metabolic",
    "classify_blood_pressure_acc_aha",
    "evaluate_fitness_norm",
    "jackson_pollock_3site_body_fat",
]
