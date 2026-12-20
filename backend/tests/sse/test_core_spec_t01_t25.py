"""Sports Science Engine v3.1.0 确定性单元测试验收基准（Spec §11.2 T-01 ~ T-25）。"""

from __future__ import annotations

import datetime as dt
import math

import pytest

from sse.acwr import compute_ewma_acwr_7_28, foster_monotony_cv, weekly_spike_pct
from sse.arbitration import (
    ArbitrationContext,
    arbitrate,
    build_recovery_protocol,
    check_vbt_stop_set,
    validate_hiit_control_rules,
)
from sse.baseline import adjust_hr_ex_environment
from sse.environment import evaluate_environment
from sse.load.aerobic import (
    banister_trimp_1s,
    banister_trimp_avg,
    compute_hr_load_with_fallback,
    edwards_trimp,
)
from sse.load.hr import estimate_hr_max, karvonen_target_range
from sse.load.strength import check_two_for_two_progression, nsca_estimate_1rm
from sse.metabolic import calculate_metabolic, evaluate_fitness_norm
from sse.periodization import (
    check_plyometric_guardrails,
    daniels_detraining_retention,
    exponential_taper_volume_factor,
    generate_daily_prescription,
)
from sse.readiness import ReadinessContext, assess_readiness, detect_data_tier
from sse.schemas import (
    AcwrZone,
    AthleteProfile,
    ColdRisk,
    DailyTelemetry,
    DataTier,
    EnvironmentInput,
    FitnessAssessmentInput,
    HeatRisk,
    MetabolicCalcInput,
    OtClassification,
    PrimaryGoal,
    ReadinessZone,
    Sex,
    SportModality,
    StretchType,
    TrainingLevel,
    WellnessInput,
)

D0 = dt.date(2026, 11, 1)


def test_t01_banister_trimp_male_and_female_dual_scale() -> None:
    # McGuigan simplified (a=1.0, b=1.92/1.67): 207.9±1.5 / 171.2±1.5
    m_simp = banister_trimp_avg(
        60.0, 150.0, 180.0, 45.0, sex="male", trimp_scale_mode="mcguigan_simplified"
    )
    f_simp = banister_trimp_avg(
        60.0, 150.0, 180.0, 45.0, sex="female", trimp_scale_mode="mcguigan_simplified"
    )
    assert m_simp == pytest.approx(207.9, abs=1.5)
    assert f_simp == pytest.approx(171.2, abs=1.5)

    # Morton 1990 (a=0.64/0.86, b=1.92/1.67)
    r = 105.0 / 135.0
    m_morton = banister_trimp_avg(
        60.0, 150.0, 180.0, 45.0, sex="male", trimp_scale_mode="morton_1990"
    )
    f_morton = banister_trimp_avg(
        60.0, 150.0, 180.0, 45.0, sex="female", trimp_scale_mode="morton_1990"
    )
    assert m_morton == pytest.approx(60.0 * r * 0.64 * math.exp(1.92 * r), rel=1e-6)
    assert f_morton == pytest.approx(60.0 * r * 0.86 * math.exp(1.67 * r), rel=1e-6)


def test_t02_edwards_trimp_exact() -> None:
    val = edwards_trimp({1: 14, 2: 10, 3: 49, 4: 11, 5: 6})
    assert val == pytest.approx(255.0, abs=1e-6)


def test_t03_acwr_and_monotony_flags() -> None:
    mono = foster_monotony_cv([500.0] * 7)
    assert mono.monotony_alert is True
    assert math.isfinite(mono.monotony)

    loads = {D0 + dt.timedelta(days=i): 100.0 for i in range(28)}
    loads[D0 + dt.timedelta(days=27)] = 450.0
    res_yellow = compute_ewma_acwr_7_28(loads, D0, D0 + dt.timedelta(days=27))
    pt_y = res_yellow[D0 + dt.timedelta(days=27)]
    assert 1.50 <= (pt_y.ratio or 0.0) < 2.00
    assert pt_y.zone is AcwrZone.YELLOW_FLAG

    loads_red = {D0 + dt.timedelta(days=i): 100.0 for i in range(28)}
    for j in range(25, 28):
        loads_red[D0 + dt.timedelta(days=j)] = 650.0
    res_red = compute_ewma_acwr_7_28(loads_red, D0, D0 + dt.timedelta(days=27))
    pt_r = res_red[D0 + dt.timedelta(days=27)]
    assert (pt_r.ratio or 0.0) >= 2.00
    assert pt_r.zone is AcwrZone.RED_FLAG


def test_t04_graceful_degradation_t2_to_t0() -> None:
    tel = DailyTelemetry(
        telemetry_date=D0,
        wellness=WellnessInput(
            fatigue_1_to_7=1.0, stress_1_to_7=1.0, soreness_1_to_7=1.0, sleep_quality_1_to_7=7.0
        ),
    )
    # T0 权重严格为 Wellness 65% + ACWR 35%（Wellness=100, ACWR=1.65 -> load_score=37.5 -> 78.1）
    st = assess_readiness(tel, ReadinessContext(has_wearable_load=False, acwr_ratio=1.65))
    assert st.data_tier is DataTier.TIER_0_SUBJECTIVE_ONLY
    assert st.score == pytest.approx(78.1, abs=0.2)
    assert "RPE" in st.intensity_anchor

    # v5.0.8 P1-2: 无 HRV（仅 RHR/睡眠/主观）不得误判为 T2，应降级为 T1
    tel_no_hrv = DailyTelemetry(
        telemetry_date=D0,
        rhr_bpm=54.0,
        sleep_score=82.0,
        wellness=WellnessInput(
            fatigue_1_to_7=2.0, stress_1_to_7=2.0, soreness_1_to_7=2.0, sleep_quality_1_to_7=6.0
        ),
    )
    assert detect_data_tier(tel_no_hrv, has_wearable_load=True) is DataTier.TIER_1_WEARABLE

    # v5.0.8 P1-2: 已有 sleep_score 时 body_battery_morning 不得再叠加 0.15 权重（严格保持 1.00）
    ctx_t2 = ReadinessContext(
        ln_rmssd_baseline_mean=4.0,
        ln_rmssd_baseline_std=0.15,
        rhr_baseline_mean=52.0,
        rhr_baseline_std=3.0,
        acwr_ratio=1.05,
        has_wearable_load=True,
    )
    tel_base = DailyTelemetry(
        telemetry_date=D0,
        ln_rmssd=4.0,
        rhr_bpm=52.0,
        sleep_score=85.0,
        body_battery_morning=None,
        wellness=WellnessInput(
            fatigue_1_to_7=2.0, stress_1_to_7=2.0, soreness_1_to_7=2.0, sleep_quality_1_to_7=6.0
        ),
    )
    tel_with_low_bb = DailyTelemetry(
        telemetry_date=D0,
        ln_rmssd=4.0,
        rhr_bpm=52.0,
        sleep_score=85.0,
        body_battery_morning=20.0,
        wellness=WellnessInput(
            fatigue_1_to_7=2.0, stress_1_to_7=2.0, soreness_1_to_7=2.0, sleep_quality_1_to_7=6.0
        ),
    )
    st_base = assess_readiness(tel_base, ctx_t2)
    st_low_bb = assess_readiness(tel_with_low_bb, ctx_t2)
    assert st_base.data_tier is DataTier.TIER_2_FULL
    assert st_low_bb.score == st_base.score

    # 仅在 sleep_score 和 sleep_hours 均缺失时，body_battery_morning 兜底睡眠/恢复槽位
    tel_no_sleep_no_bb = DailyTelemetry(
        telemetry_date=D0,
        ln_rmssd=4.0,
        rhr_bpm=52.0,
        sleep_score=None,
        sleep_hours=None,
        body_battery_morning=None,
        wellness=WellnessInput(
            fatigue_1_to_7=2.0, stress_1_to_7=2.0, soreness_1_to_7=2.0, sleep_quality_1_to_7=6.0
        ),
    )
    tel_no_sleep_low_bb = DailyTelemetry(
        telemetry_date=D0,
        ln_rmssd=4.0,
        rhr_bpm=52.0,
        sleep_score=None,
        sleep_hours=None,
        body_battery_morning=20.0,
        wellness=WellnessInput(
            fatigue_1_to_7=2.0, stress_1_to_7=2.0, soreness_1_to_7=2.0, sleep_quality_1_to_7=6.0
        ),
    )
    st_no_sleep = assess_readiness(tel_no_sleep_no_bb, ctx_t2)
    st_fallback_bb = assess_readiness(tel_no_sleep_low_bb, ctx_t2)
    assert st_fallback_bb.score < st_no_sleep.score


def test_t05_p0_medical_circuit_breaker_overrides_green() -> None:
    prof = AthleteProfile()
    tel = DailyTelemetry(telemetry_date=D0, is_ill=True)
    rd = assess_readiness(
        DailyTelemetry(telemetry_date=D0, sleep_score=92.0, body_battery_morning=90.0)
    )
    assert rd.zone is ReadinessZone.GREEN
    arb = arbitrate(prof, tel, rd, enable_p0=True)
    assert arb.highest_priority == "P0"
    assert arb.volume_multiplier == 0.0
    assert arb.main_blocks_cleared is True
    assert any("P0" in n for n in arb.arbitration_notes)


def test_t06_hypertrophy_cwi_blunting_guardrail() -> None:
    prof = AthleteProfile(primary_goal=PrimaryGoal.HYPERTROPHY)
    rd = assess_readiness(DailyTelemetry(telemetry_date=D0, sleep_score=85.0))
    rec = build_recovery_protocol(prof, rd, completed_strength=True)
    assert not any("CWI" in m or "冷水" in m for m in rec.physical_modalities)
    assert any("冷水" in c or "冰浴" in c for c in rec.contraindications)


def test_t07_concurrent_interference_s_before_e_and_gap() -> None:
    prof = AthleteProfile(primary_goal=PrimaryGoal.STRENGTH_MAX)
    tel = DailyTelemetry(telemetry_date=D0, sleep_score=85.0)
    rd = assess_readiness(tel)
    arb = arbitrate(
        prof,
        tel,
        rd,
        ctx=ArbitrationContext(concurrent_endurance_before_strength_hours=2.0),
    )
    assert arb.highest_priority == "P3"
    assert arb.recommended_order == "S -> E"
    assert any("CR-01/CR-02" in n for n in arb.arbitration_notes)


def test_t08_exponential_taper_curve() -> None:
    f0 = exponential_taper_volume_factor(0, 14, r_min=0.45)
    f7 = exponential_taper_volume_factor(7, 14, r_min=0.45)
    f14 = exponential_taper_volume_factor(14, 14, r_min=0.45)
    assert f0 == pytest.approx(1.0, abs=1e-4)
    assert f0 > f7 > f14
    assert f14 == pytest.approx(0.48, abs=0.01)


def test_t09_sprint_passive_vs_vo2max_active_rest() -> None:
    prof = AthleteProfile(primary_goal=PrimaryGoal.ENDURANCE_PERFORMANCE)
    rd = assess_readiness(DailyTelemetry(telemetry_date=D0, sleep_score=85.0))
    sprint_rec = build_recovery_protocol(prof, rd, sprint_duration_sec=5.0)
    vo2_rec = build_recovery_protocol(prof, rd, interval_duration_sec=240.0)
    assert "passive" in sprint_rec.active_recovery_advice.lower()
    assert "active" in vo2_rec.active_recovery_advice.lower()


def test_t10_deterministic_workout_and_equipment_injury_filter() -> None:
    prof = AthleteProfile(
        athlete_id="u_det",
        available_equipment=("NONE_BODYWEIGHT",),
        injury_flags=("knee_pain",),
    )
    tel = DailyTelemetry(telemetry_date=D0, sleep_score=85.0, body_battery_morning=80.0)
    p1 = generate_daily_prescription(prof, tel, D0)
    p2 = generate_daily_prescription(prof, tel, D0)
    assert p1.model_dump_json() == p2.model_dump_json()
    ids = {b.exercise_id for b in p1.main_blocks}
    assert "barbell_back_squat" not in ids
    assert "bw_air_squat" not in ids
    assert "bw_reverse_lunge" not in ids


def test_t11_acsm_metabolic_equations() -> None:
    walk = calculate_metabolic(
        MetabolicCalcInput(
            modality="walking", speed_m_per_min=80.4, grade_decimal=0.04, body_mass_kg=70.0
        )
    )
    assert walk.gross_vo2_ml_kg_min == pytest.approx(17.33, abs=0.05)
    assert walk.mets == pytest.approx(4.95, abs=0.05)
    assert walk.within_validity_range is True

    bike = calculate_metabolic(
        MetabolicCalcInput(modality="leg_cycling", work_rate_watts=100.0, body_mass_kg=80.0)
    )
    assert bike.gross_vo2_ml_kg_min == pytest.approx(20.50, abs=0.01)
    assert bike.mets == pytest.approx(5.86, abs=0.02)
    assert bike.gross_kcal_per_min == pytest.approx(8.20, abs=0.02)


def test_t12_karvonen_hrr_target_range() -> None:
    hr_max = estimate_hr_max(40, formula="tanaka")
    assert hr_max == 180
    lo, hi = karvonen_target_range(hr_max, 60, 0.40, 0.59)
    assert lo == pytest.approx(108.0, abs=0.1)
    assert hi == pytest.approx(130.8, abs=0.1)


def test_t13_friend_norm_classification() -> None:
    res = evaluate_fitness_norm(
        FitnessAssessmentInput(sex=Sex.MALE, age=35, run_1_5mi_time_min=10.5)
    )
    assert res.vo2max_ml_kg_min == pytest.approx(49.50, abs=0.05)
    assert res.crf_classification == "Good"


def test_t14_nsca_1rm_and_two_for_two() -> None:
    est = nsca_estimate_1rm(100.0, 5)
    assert est == pytest.approx(114.94, abs=0.05)
    triggered, new_load, note = check_two_for_two_progression(
        [(8, 10), (8, 10)], 100.0, is_lower_or_compound=True
    )
    assert triggered is True
    assert new_load == pytest.approx(107.5, abs=2.5)
    assert note is not None


def test_t15_plyometric_guardrails() -> None:
    p_weak = AthleteProfile(
        body_mass_kg=80.0,
        training_level=TrainingLevel.ADVANCED,
        one_rm_estimates_kg={"back_squat": 100.0},
    )
    g1 = check_plyometric_guardrails(p_weak)
    assert g1.allow_drop_jump is False

    p_heavy = AthleteProfile(
        body_mass_kg=105.0,
        training_level=TrainingLevel.ADVANCED,
        one_rm_estimates_kg={"back_squat": 180.0},
    )
    g2 = check_plyometric_guardrails(p_heavy)
    assert g2.allow_drop_jump is True
    assert g2.max_box_height_cm == 46

    p_beg = AthleteProfile(training_level=TrainingLevel.BEGINNER)
    g3 = check_plyometric_guardrails(p_beg)
    assert g3.max_foot_contacts <= 100


def test_t16_environment_wbgt_altitude_wct() -> None:
    e_heat = evaluate_environment(EnvironmentInput(wbgt_c=31.0))
    assert e_heat.heat_risk is HeatRisk.EXTREME
    assert e_heat.force_indoor_cardio is True

    e_alt = evaluate_environment(
        EnvironmentInput(altitude_m=2500.0, altitude_acclimatization_days=2)
    )
    assert e_alt.vo2max_altitude_factor == pytest.approx(0.90, abs=1e-4)
    assert e_alt.switch_to_hr_rpe_anchor is True

    e_cold = evaluate_environment(EnvironmentInput(wind_chill_c=-28.0))
    assert e_cold.cold_risk is ColdRisk.EXTREME
    assert e_cold.warm_up_extension_min >= 5
    assert e_cold.force_indoor_cardio is True


def test_t17_per_second_trimp_gap_and_fallback_chain() -> None:
    steady = [(float(t), 145.0) for t in range(0, 1801)]
    t_steady, sec_steady = banister_trimp_1s(
        steady, 180.0, 45.0, sex="male", trimp_scale_mode="mcguigan_simplified"
    )
    assert sec_steady == pytest.approx(1800.0)
    assert t_steady == pytest.approx(92.14, abs=0.25)

    # 15min 172 bpm + 60s 断连缺口 + 15min 118 bpm
    intervals = [(float(t), 172.0) for t in range(0, 901)] + [
        (float(960 + t), 118.0) for t in range(0, 901)
    ]
    t_int, sec_int = banister_trimp_1s(
        intervals, 180.0, 45.0, sex="male", trimp_scale_mode="mcguigan_simplified"
    )
    assert sec_int == pytest.approx(1800.0)
    assert t_int == pytest.approx(108.81, abs=0.35)
    assert t_int > t_steady * 1.15

    # 三级回退链：1s -> Edwards -> avg Banister
    r1 = compute_hr_load_with_fallback(
        hr_max=180,
        hr_rest=45,
        sex="male",
        trimp_scale_mode="mcguigan_simplified",
        hr_samples=steady,
        hr_zone_minutes={1: 14, 2: 10, 3: 49, 4: 11, 5: 6},
        avg_hr_bpm=145.0,
        duration_min=30.0,
    )
    assert r1.method == "banister_1s"

    r2 = compute_hr_load_with_fallback(
        hr_max=180,
        hr_rest=45,
        sex="male",
        trimp_scale_mode="mcguigan_simplified",
        hr_samples=None,
        hr_zone_minutes={1: 14, 2: 10, 3: 49, 4: 11, 5: 6},
        avg_hr_bpm=145.0,
        duration_min=30.0,
    )
    assert r2.method == "edwards_zones"
    assert r2.trimp_value == pytest.approx(255.0)

    r3 = compute_hr_load_with_fallback(
        hr_max=180,
        hr_rest=45,
        sex="male",
        trimp_scale_mode="mcguigan_simplified",
        hr_samples=None,
        hr_zone_minutes=None,
        avg_hr_bpm=145.0,
        duration_min=30.0,
    )
    assert r3.method == "banister_avg"
    assert r3.trimp_value == pytest.approx(92.14, abs=0.25)


def test_t18_parasympathetic_saturation_and_hr_ex_env() -> None:
    tel = DailyTelemetry(
        telemetry_date=D0,
        ln_rmssd=3.70,
        rhr_bpm=44.0,
        sleep_score=82.0,
        wellness=WellnessInput(
            fatigue_1_to_7=2.0, stress_1_to_7=2.0, soreness_1_to_7=2.0, sleep_quality_1_to_7=6.0
        ),
    )
    rd = assess_readiness(
        tel,
        ReadinessContext(
            ln_rmssd_baseline_mean=4.0,
            ln_rmssd_baseline_std=0.18,
            rhr_baseline_mean=50.0,
            rhr_is_14d_low=True,
        ),
    )
    assert rd.parasympathetic_saturation is True
    assert rd.ot_classification is OtClassification.NONE

    hr_heat = adjust_hr_ex_environment(151.5, 150.0, temp_delta_c=10.0, altitude_m=0.0)
    assert hr_heat.temp_corrected_pct_change == pytest.approx(0.0, abs=0.05)

    hr_alt = adjust_hr_ex_environment(157.5, 150.0, temp_delta_c=0.0, altitude_m=2200.0)
    assert hr_alt.altitude_red_flag is True

    # 高海拔 HRex 红旗联动仲裁触发 P1
    tel_alt = DailyTelemetry(
        telemetry_date=D0,
        sleep_score=85.0,
        hr_ex_bpm=157.5,
        hr_ex_baseline_bpm=150.0,
    )
    rd_alt = assess_readiness(tel_alt, ReadinessContext(altitude_m=2200.0))
    assert rd_alt.ot_classification is OtClassification.ENDURANCE_OT
    arb_alt = arbitrate(AthleteProfile(), tel_alt, rd_alt)
    assert arb_alt.highest_priority == "P1"


def test_t19_resistance_ot_dual_typing() -> None:
    rd_hv = assess_readiness(
        DailyTelemetry(telemetry_date=D0, testosterone_cortisol_ratio_change_pct=-35.0)
    )
    assert rd_hv.ot_classification is OtClassification.HIGH_VOLUME_OT

    rd_hi = assess_readiness(
        DailyTelemetry(
            telemetry_date=D0,
            sj_20pct_1rm_peak_velocity_ms=0.84,
            sj_baseline_3d_velocity_ms=1.00,
            sprint_velocity_change_pct=-6.0,
            testosterone_cortisol_ratio_change_pct=0.0,
        )
    )
    assert rd_hi.ot_classification is OtClassification.HIGH_INTENSITY_OT


def test_t20_vbt_stop_set_and_apre_jump_readiness() -> None:
    stop_p, loss_p, _ = check_vbt_stop_set(
        [1.10, 1.05, 1.01, 0.97], goal=PrimaryGoal.POWER_EXPLOSIVE
    )
    assert stop_p is True and loss_p > 10.0

    stop_s, _, _ = check_vbt_stop_set([0.45, 0.36, 0.28], goal=PrimaryGoal.STRENGTH_MAX)
    assert stop_s is True

    rd = assess_readiness(
        DailyTelemetry(
            telemetry_date=D0,
            sleep_score=85.0,
            sj_20pct_1rm_peak_velocity_ms=0.965,
            sj_baseline_3d_velocity_ms=1.00,
        )
    )
    assert rd.velocity_drop_triggered is True
    assert 0.70 <= rd.volume_multiplier <= 0.80


def test_t21_hiit_hr_lag_and_fixed_hr_drop_ban() -> None:
    anchor, _, notes = validate_hiit_control_rules(
        work_interval_sec=30.0, intensity_pct_mas=110.0, requested_anchor="HR"
    )
    assert anchor != "HR"
    assert notes

    # 4 x 30s SIT 用例：必须禁用 HR 锚定，切换速度/功率/RPE
    sit_anchor, _, sit_notes = validate_hiit_control_rules(
        work_interval_sec=30.0, intensity_pct_mas=150.0, requested_anchor="HR"
    )
    assert sit_anchor != "HR"
    assert sit_notes

    with pytest.raises(ValueError):
        validate_hiit_control_rules(
            work_interval_sec=180.0,
            intensity_pct_mas=95.0,
            rest_trigger_mode="hr_drop_to_120bpm",
        )


def test_t22_concurrent_cr06_and_cr07() -> None:
    prof_base = AthleteProfile(has_regular_strength_base_8w=False)
    tel = DailyTelemetry(telemetry_date=D0, sleep_score=85.0)
    rd = assess_readiness(tel)

    arb_cr06 = arbitrate(
        prof_base,
        tel,
        rd,
        ctx=ArbitrationContext(
            planned_modality=SportModality.RUNNING,
            next_heavy_squat_in_hours=18.0,
        ),
    )
    assert "RUNNING_HIIT_BEFORE_STRENGTH" in arb_cr06.blocked_modalities

    arb_cr07 = arbitrate(
        prof_base,
        tel,
        rd,
        ctx=ArbitrationContext(
            planned_modality=SportModality.STRENGTH,
            target_race_weeks_away=8,
        ),
    )
    assert "NEW_STRENGTH_PLAN_PRE_RACE_10W" in arb_cr07.blocked_modalities


def test_t23_injury_72h_lock_ballistic_and_isometric_guards() -> None:
    prof = AthleteProfile()
    tel_inj = DailyTelemetry(telemetry_date=D0, acute_soft_tissue_injury_hours_ago=36.0)
    rd = assess_readiness(tel_inj)
    arb_inj = arbitrate(prof, tel_inj, rd, enable_p0=True)
    assert arb_inj.allow_stretching is False
    assert "P.R.I.N.C.E." in " ".join(arb_inj.recovery_protocol.physical_modalities)

    tel_ok = DailyTelemetry(telemetry_date=D0, sleep_score=85.0)
    arb_bal = arbitrate(
        prof, tel_ok, rd, ctx=ArbitrationContext(requested_stretch_type=StretchType.BALLISTIC)
    )
    assert "STRETCH_BALLISTIC" in arb_bal.blocked_modalities

    arb_adol = arbitrate(
        AthleteProfile(is_adolescent=True),
        tel_ok,
        rd,
        ctx=ArbitrationContext(requested_stretch_type=StretchType.ISOMETRIC),
    )
    assert "STRETCH_ISOMETRIC" in arb_adol.blocked_modalities

    arb_cd = arbitrate(
        prof,
        tel_ok,
        rd,
        ctx=ArbitrationContext(
            requested_stretch_type=StretchType.ISOMETRIC,
            hours_since_same_muscle_isometric=24.0,
        ),
    )
    assert "STRETCH_ISOMETRIC_48H_COOLDOWN" in arb_cd.blocked_modalities


def test_t24_starrett_120s_nerve_p0_and_hypermobile() -> None:
    tel_ok = DailyTelemetry(telemetry_date=D0, sleep_score=85.0)
    rd = assess_readiness(tel_ok)
    arb_dose = arbitrate(
        AthleteProfile(), tel_ok, rd, ctx=ArbitrationContext(mobility_dose_sec_per_side=60)
    )
    assert any("120s" in n for n in arb_dose.arbitration_notes)
    assert arb_dose.mobility_dose_sec_per_side == 120

    arb_nerve = arbitrate(
        AthleteProfile(),
        DailyTelemetry(telemetry_date=D0, nerve_or_pinch_red_flag=True),
        rd,
        enable_p0=True,
    )
    assert arb_nerve.highest_priority == "P0"

    arb_hyp = arbitrate(AthleteProfile(is_hypermobile=True), tel_ok, rd)
    assert "BANDED_FLOSSING" in arb_hyp.blocked_modalities
    assert "JOINT_DISTRACTION" in arb_hyp.blocked_modalities


def test_t25_flight_24h_weekly_spike_30pct_and_daniels_detraining() -> None:
    tel_flt = DailyTelemetry(telemetry_date=D0, sleep_score=85.0, long_haul_flight_in_hours=16.0)
    rd = assess_readiness(tel_flt)
    arb_flt = arbitrate(AthleteProfile(), tel_flt, rd)
    assert "HIIT_TYPE_4" in arb_flt.blocked_modalities
    assert "HIIT_TYPE_5" in arb_flt.blocked_modalities

    spike_pct, is_cliff = weekly_spike_pct(135.0, 100.0)
    assert spike_pct == pytest.approx(35.0)
    assert is_cliff is True
    arb_sp = arbitrate(
        AthleteProfile(),
        DailyTelemetry(telemetry_date=D0, sleep_score=85.0),
        rd,
        ctx=ArbitrationContext(weekly_load_spike_pct=spike_pct),
    )
    assert arb_sp.highest_priority == "P2"
    assert arb_sp.volume_multiplier < 1.0

    assert daniels_detraining_retention(
        75, has_lower_body_cross_training=True
    ) == pytest.approx(0.900)
    assert daniels_detraining_retention(
        75, has_lower_body_cross_training=False
    ) == pytest.approx(0.800)


def test_v502_phase1_core_readiness_and_arbitration_fixes(monkeypatch: pytest.MonkeyPatch) -> None:
    """v5.0.2 Phase 1 回归锁定：RHR单日不误杀、饱和不扣分、rmssd_ms、睡眠封顶与CR-09。"""
    # 1. 单日 RHR +5.1 bpm + 正常 HRV/8h 睡眠不触发 ENDURANCE_OT / P1；连续 3 日 > +5 bpm 触发
    tel_rhr1 = DailyTelemetry(
        telemetry_date=D0,
        ln_rmssd=4.0,
        rhr_bpm=55.1,
        sleep_hours=8.0,
        sleep_score=85.0,
    )
    rd_1d = assess_readiness(
        tel_rhr1,
        ReadinessContext(
            ln_rmssd_baseline_mean=4.0,
            ln_rmssd_baseline_std=0.15,
            rhr_baseline_mean=50.0,
            rhr_baseline_std=2.5,
            consecutive_rhr_elevated_days=1,
        ),
    )
    assert rd_1d.ot_classification is OtClassification.NONE
    arb_1d = arbitrate(AthleteProfile(), tel_rhr1, rd_1d, enable_p0=False)
    assert arb_1d.highest_priority != "P1"

    rd_3d = assess_readiness(
        tel_rhr1,
        ReadinessContext(
            ln_rmssd_baseline_mean=4.0,
            ln_rmssd_baseline_std=0.15,
            rhr_baseline_mean=50.0,
            rhr_baseline_std=2.5,
            consecutive_rhr_elevated_days=3,
        ),
    )
    assert rd_3d.ot_classification is OtClassification.ENDURANCE_OT
    arb_3d = arbitrate(AthleteProfile(), tel_rhr1, rd_3d, enable_p0=False)
    assert arb_3d.highest_priority == "P1"

    # 2. 副交感神经饱和：极低 ln_z (-3.87) + rhr=-3 + 14d_low=True + sleep_score=60 不跌入 ORANGE/P2
    rd_sat = assess_readiness(
        DailyTelemetry(
            telemetry_date=D0,
            ln_rmssd=3.42,
            rhr_bpm=47.0,
            sleep_score=60.0,
        ),
        ReadinessContext(
            ln_rmssd_baseline_mean=4.0,
            ln_rmssd_baseline_std=0.15,
            rhr_baseline_mean=50.0,
            rhr_baseline_std=2.0,
            rhr_is_14d_low=True,
        ),
    )
    assert rd_sat.parasympathetic_saturation is True
    assert rd_sat.zone in (ReadinessZone.GREEN, ReadinessZone.YELLOW)
    assert rd_sat.score >= 65.0

    # 3. 仅传 rmssd_ms（ln_rmssd=None）自动换算 ln(rmssd_ms) 参与评分与饱和检测
    rd_ms = assess_readiness(
        DailyTelemetry(
            telemetry_date=D0,
            ln_rmssd=None,
            rmssd_ms=math.exp(3.42),
            rhr_bpm=47.0,
            sleep_score=60.0,
        ),
        ReadinessContext(
            ln_rmssd_baseline_mean=4.0,
            ln_rmssd_baseline_std=0.15,
            rhr_baseline_mean=50.0,
            rhr_baseline_std=2.0,
            rhr_is_14d_low=True,
        ),
    )
    assert rd_ms.parasympathetic_saturation is True
    assert rd_ms.score == rd_sat.score

    # 4. 5.5h + sleep_score=70 受 <6h <= 55 硬封顶约束（(35 + 0.5*20)=45，而非 70）
    rd_sleep_cap = assess_readiness(
        DailyTelemetry(telemetry_date=D0, sleep_hours=5.5, sleep_score=70.0)
    )
    assert rd_sleep_cap.score == pytest.approx(45.0, abs=0.1)

    # 5. 纯 sse 规范：YELLOW (65-79) 触发 P2 且 volume_multiplier=0.85
    rd_yel = assess_readiness(DailyTelemetry(telemetry_date=D0, sleep_score=72.0))
    assert rd_yel.zone is ReadinessZone.YELLOW
    arb_yel = arbitrate(
        AthleteProfile(), DailyTelemetry(telemetry_date=D0), rd_yel, enable_p0=False
    )
    assert arb_yel.highest_priority == "P2"
    assert arb_yel.volume_multiplier == pytest.approx(0.85)

    # 6. CR-09 激活（力量后 <5min CWI）
    arb_cr09 = arbitrate(
        AthleteProfile(),
        DailyTelemetry(telemetry_date=D0, sleep_score=85.0),
        assess_readiness(DailyTelemetry(telemetry_date=D0, sleep_score=85.0)),
        ctx=ArbitrationContext(post_strength_cwi_minutes=3.0),
    )
    assert arb_cr09.highest_priority == "P3"
    assert any("CR-09" in n for n in arb_cr09.arbitration_notes)
    assert "POST_STRENGTH_CWI" in arb_cr09.blocked_modalities

    # 7. 低铁蛋白 < 25：力量日不清零主块，跑步日触发 P1
    tel_fe = DailyTelemetry(telemetry_date=D0, ferritin_ng_ml=18.0, sleep_score=85.0)
    rd_fe = assess_readiness(tel_fe)
    arb_fe_str = arbitrate(
        AthleteProfile(),
        tel_fe,
        rd_fe,
        ctx=ArbitrationContext(planned_modality=SportModality.STRENGTH),
    )
    assert arb_fe_str.highest_priority != "P1"
    assert arb_fe_str.main_blocks_cleared is False
    assert arb_fe_str.volume_multiplier > 0.0

    arb_fe_run = arbitrate(
        AthleteProfile(),
        tel_fe,
        rd_fe,
        ctx=ArbitrationContext(planned_modality=SportModality.RUNNING),
    )
    assert arb_fe_run.highest_priority == "P1"
    assert arb_fe_run.volume_multiplier == 0.0
    assert arb_fe_run.main_blocks_cleared is True

    # 8. estimate_hr_max 尊重 sex="female"
    assert estimate_hr_max(30, sex="female") == 180
    assert estimate_hr_max(30, sex="male") == 187

    # 9. generate_daily_prescription 无放回抽样 + bw_plank 输出秒数保持而非 reps
    import sse.periodization as per_mod

    presc = generate_daily_prescription(
        AthleteProfile(athlete_id="u_unique", available_equipment=("NONE_BODYWEIGHT",)),
        DailyTelemetry(telemetry_date=D0, sleep_score=85.0),
        D0,
    )
    assert len(presc.main_blocks) == 3
    assert len({b.exercise_id for b in presc.main_blocks}) == 3

    monkeypatch.setattr(
        per_mod,
        "_load_merged_catalog",
        lambda: [
            {
                "exercise_id": "bw_plank",
                "name": "平板支撑",
                "modality": SportModality.STRENGTH,
                "equipment": "NONE_BODYWEIGHT",
                "contraindicated": (),
            }
        ],
    )
    plank_rx = generate_daily_prescription(
        AthleteProfile(athlete_id="u_plank", available_equipment=("NONE_BODYWEIGHT",)),
        DailyTelemetry(telemetry_date=D0, sleep_score=85.0),
        D0,
    )
    assert len(plank_rx.main_blocks) == 1
    assert plank_rx.main_blocks[0].exercise_id == "bw_plank"
    assert "hold" in plank_rx.main_blocks[0].reps_or_duration
    assert "reps" not in plank_rx.main_blocks[0].reps_or_duration

    # 10. 连续 3 日静息心率 >= +5.0 bpm 精确边界（55.0 -> ENDURANCE_OT，54.9 -> NONE）且 P1 放行拉伸
    rhr_ctx = ReadinessContext(
        rhr_baseline_mean=50.0,
        rhr_baseline_std=2.0,
        consecutive_rhr_elevated_days=3,
    )
    rd_55 = assess_readiness(
        DailyTelemetry(telemetry_date=D0, rhr_bpm=55.0, sleep_score=85.0),
        rhr_ctx,
    )
    assert rd_55.ot_classification is OtClassification.ENDURANCE_OT
    arb_p1 = arbitrate(
        AthleteProfile(),
        DailyTelemetry(telemetry_date=D0, rhr_bpm=55.0, sleep_score=85.0),
        rd_55,
        enable_p0=False,
    )
    assert arb_p1.highest_priority == "P1"
    assert arb_p1.allow_stretching is True

    rd_549 = assess_readiness(
        DailyTelemetry(telemetry_date=D0, rhr_bpm=54.9, sleep_score=85.0),
        rhr_ctx,
    )
    assert rd_549.ot_classification is OtClassification.NONE
