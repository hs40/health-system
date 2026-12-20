"""专项运动训练算法与工程开发规格书 v1.1.0 验收测试 ST-01 ~ ST-22 与 6 大词库完整性。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from sse_specialized._catalog_loader import load_catalog, verify_catalog_sha256
from sse_specialized.contracts import GuardrailViolationError
from sse_specialized.hiit import (
    HIITPhysioProfile,
    HIITPrescriptionRequest,
    HIITType,
    HIITWeapon,
    calc_asr_apr_target,
    calc_cs_cp_model,
    calc_ift_distance,
    calc_mas_map,
    calc_swimming_css,
    home_no_equipment_hiit,
    power_bike_torque_ratio,
    prescribe_hiit_session,
    rower_taper_workout,
)
from sse_specialized.mobility import (
    MobilityDiagnosisRequest,
    StretchTimingContext,
    StretchType,
    route_mobility_diagnosis,
    run_starrett_5step_funnel,
    validate_stretch_prescription,
)
from sse_specialized.running import (
    RunningMethodology,
    RunningWeekPlan,
    RunSessionSpec,
    VdotCalcRequest,
    allocate_daniels_phases,
    comeback_vdot,
    compute_vdot_profile,
    generate_hansons_week,
    generate_pfitzinger_week,
    lookup_treadmill_equivalent_pace,
    lookup_vdot_entry,
    multiple_marathoning_plan,
    post_race_5w_recovery,
    remediate_missed_days,
    route_running_methodology,
)
from sse_specialized.strength import (
    BarbellExercise,
    BarbellNLPStateInput,
    BodyweightProgressionInput,
    PARCEvaluation,
    SPSTBiomechRequest,
    VBTGoal,
    YayogGateTestInput,
    YayogPlanRequest,
    YayogTier,
    advance_nlp_state,
    audit_contreras_balance,
    autoregulate_interval_reps,
    calc_allometric_score,
    calc_esd,
    calc_hill_power_anchors,
    calc_ies_and_gradients,
    check_core_movement_blacklist,
    determine_yayog_tier,
    evaluate_bodyweight_step,
    evaluate_spst_vbt,
    generate_ss_warmup_ladder,
    generate_yayog_week,
    get_ladder_duration_sec,
    substitute_yayog_exercise,
)


class TestStaticCatalogsIntegrity:
    @pytest.mark.parametrize(
        "name",
        [
            "vdot_tables",
            "treadmill_grade_table_7_1",
            "strength_exercises_unified",
            "yayog_133_exercises",
            "walker_135_stretches",
            "walker_37_injuries_sports",
            "starrett_14_areas_18_pains",
        ],
    )
    def test_specialized_catalog_sha256_valid(self, name: str) -> None:
        assert verify_catalog_sha256(name) is True

    def test_core_catalog_blacklisted_items(self) -> None:
        with pytest.raises(GuardrailViolationError) as exc:
            check_core_movement_blacklist("half_squat")
        assert exc.value.guardrail_code == "SS3-BLACKLIST"


class TestS1RunningST01ToST06:
    def test_st01_vdot_tables_6s_rule_and_comeback_detraining(self) -> None:
        e50 = lookup_vdot_entry(50)
        e55 = lookup_vdot_entry(55)
        # VDOT 50 E/M/T/I/R 存在且单调递增（VDOT 55 配速快于 VDOT 50）
        assert e55["t_sec_km"] < e50["t_sec_km"]
        assert abs((e50["i_400m_sec"] - e50["r_400m_sec"]) - 6.0) <= 2.5
        assert abs((e50["t_400m_sec"] - e50["i_400m_sec"]) - 6.0) <= 3.0

        # 勘误验证：VDOT 30 全马 = 4:49:17 (17357 s)
        e30 = lookup_vdot_entry(30)
        assert e30["marathon_sec"] == 17357

        # 停训 42 天 + 无交叉 + 体重 70->74kg
        cb_vdot = comeback_vdot(
            55.0, days_off=42, has_lower_xt=False, weight_pre_kg=70.0, weight_cur_kg=74.0
        )
        assert 44.0 <= cb_vdot <= 51.0
        # Spec §6.2 精确停训复出断言：VDOT 50, 75d, 下肢交叉, 70->73.5kg -> 42.86
        assert comeback_vdot(
            50.0, days_off=75, has_lower_xt=True, weight_pre_kg=70.0, weight_cur_kg=73.5
        ) == pytest.approx(42.86, abs=0.05)
        # 跑步机坡度表 + ACSM 域外反解：+3% 坡度平路等效配速比 0% 更快（sec/km 更小）
        flat_eq = lookup_treadmill_equivalent_pace(12.0, 0.0)
        incline_eq = lookup_treadmill_equivalent_pace(12.0, 3.0)
        assert incline_eq < flat_eq
        # ACSM 域外（<9.7 km/h 或 >19.3 km/h）平路等效配速单调且符合氧耗反解
        slow_inc = lookup_treadmill_equivalent_pace(8.0, 6.0)
        slow_flat = lookup_treadmill_equivalent_pace(8.0, 0.0)
        assert slow_inc < slow_flat
        assert abs(slow_inc - (3600.0 / (8.0 * (1.0 + 4.5 * 0.06)))) < 1.0
        fast_inc = lookup_treadmill_equivalent_pace(21.0, 4.0)
        assert fast_inc < (3600.0 / 21.0)

        # v5.0.8 P2-4: 高温配速放慢对齐 Hansons 阶梯口径（18°C:+3, 23°C:+6, 28°C:+9 s/km）
        base_prof = compute_vdot_profile(VdotCalcRequest(vdot=50.0, ambient_temp_c=14.0))
        p_18 = compute_vdot_profile(VdotCalcRequest(vdot=50.0, ambient_temp_c=18.0))
        p_23 = compute_vdot_profile(VdotCalcRequest(vdot=50.0, ambient_temp_c=23.0))
        p_28 = compute_vdot_profile(VdotCalcRequest(vdot=50.0, ambient_temp_c=28.0))
        assert p_18.m_pace_sec_km == pytest.approx(base_prof.m_pace_sec_km + 3.0, abs=0.1)
        assert p_23.m_pace_sec_km == pytest.approx(base_prof.m_pace_sec_km + 6.0, abs=0.1)
        assert p_28.m_pace_sec_km == pytest.approx(base_prof.m_pace_sec_km + 9.0, abs=0.1)
        assert p_28.t_pace_sec_km == pytest.approx(base_prof.t_pace_sec_km + 9.0, abs=0.1)

    def test_st02_daniels_16w_trim_order_and_2q_r06_r08(self) -> None:
        phases = allocate_daniels_phases(16)
        phase_map = {p["phase"]: p["weeks"] for p in phases}
        # 24 -> 16 减 8 周：I 与 IV 优先裁减，Phase III (关键质量期) 保留最多/未先被砍
        assert sum(phase_map.values()) == 16
        assert phase_map["Phase III"] >= phase_map["Phase I"]
        assert phase_map["Phase III"] >= phase_map["Phase IV"]

        # R-06: T 配速周量超过 min(10% 周跑量, 24 km) 被拒绝
        bad_sessions = [
            RunSessionSpec(day_index=0, run_type="T", distance_km=10.0, duration_min=45),
            RunSessionSpec(day_index=1, run_type="E", distance_km=10.0, duration_min=55),
            RunSessionSpec(day_index=2, run_type="E", distance_km=10.0, duration_min=55),
            RunSessionSpec(day_index=3, run_type="E", distance_km=10.0, duration_min=55),
            RunSessionSpec(day_index=4, run_type="E", distance_km=10.0, duration_min=55),
            RunSessionSpec(day_index=5, run_type="OFF", distance_km=0.0, duration_min=0),
            RunSessionSpec(day_index=6, run_type="LONG", distance_km=10.0, duration_min=55),
        ]
        with pytest.raises(ValueError, match="R-06"):
            RunningWeekPlan(
                methodology=RunningMethodology.DANIELS_24W,
                week_number=4,
                weekly_distance_km=60.0,
                sessions=bad_sessions,
            )

    def test_st03_daniels_low_vdot_gates_r09_r10(self) -> None:
        # R-09: 1000m I-rep 需 VDOT >= 37；R-10: 600m R-rep 需 VDOT >= 56
        s_i = [
            RunSessionSpec(
                day_index=i,
                run_type="I" if i == 1 else ("OFF" if i == 5 else "E"),
                distance_km=0.0 if i == 5 else (3.0 if i == 1 else 7.4),
                target_vdot=34.0 if i == 1 else None,
                interval_rep_meters=1000 if i == 1 else None,
            )
            for i in range(7)
        ]
        with pytest.raises(ValueError, match="R-09"):
            RunningWeekPlan(
                methodology=RunningMethodology.DANIELS_24W,
                week_number=3,
                weekly_distance_km=40.0,
                sessions=s_i,
            )

        s_r = [
            RunSessionSpec(
                day_index=i,
                run_type="R" if i == 1 else ("OFF" if i == 5 else "E"),
                distance_km=0.0 if i == 5 else (1.5 if i == 1 else 9.7),
                target_vdot=45.0 if i == 1 else None,
                interval_rep_meters=600 if i == 1 else None,
            )
            for i in range(7)
        ]
        with pytest.raises(ValueError, match="R-10"):
            RunningWeekPlan(
                methodology=RunningMethodology.DANIELS_24W,
                week_number=5,
                weekly_distance_km=50.0,
                sessions=s_r,
            )

        # R-04: Hansons 单次长距离不得超过 25.7 km（传入 29.0 km 拒收）
        s_long = [
            RunSessionSpec(
                day_index=i,
                run_type="LONG" if i == 6 else ("OFF" if i == 2 else "E"),
                distance_km=29.0 if i == 6 else (0.0 if i == 2 else 10.0),
                is_sos_or_hard=(i == 6),
            )
            for i in range(7)
        ]
        with pytest.raises(ValueError, match="R-04"):
            RunningWeekPlan(
                methodology=RunningMethodology.HANSONS_FULL,
                week_number=10,
                weekly_distance_km=79.0,
                sessions=s_long,
            )

        # R-02: 严禁连续两日安排 SOS 硬课
        s_consec_sos = [
            RunSessionSpec(
                day_index=i,
                run_type="T" if i in (1, 2) else ("OFF" if i == 5 else "E"),
                distance_km=0.0 if i == 5 else 8.0,
                is_sos_or_hard=(i in (1, 2)),
            )
            for i in range(7)
        ]
        with pytest.raises(ValueError, match="R-02"):
            RunningWeekPlan(
                methodology=RunningMethodology.HANSONS_FULL,
                week_number=8,
                weekly_distance_km=48.0,
                sessions=s_consec_sos,
            )

    def test_st04_hansons_w10_speed_to_w11_strength_and_25_7_cap(self) -> None:
        w10 = generate_hansons_week(week_number=10, weekly_peak_km=100.0)
        w11 = generate_hansons_week(week_number=11, weekly_peak_km=100.0)
        assert w10.sessions[1].run_type == "SPEED"
        assert w11.sessions[1].run_type == "STRENGTH"
        assert "MP - 6 s/km" in w11.sessions[1].target_pace_note
        long_w11 = [s for s in w11.sessions if s.run_type == "LONG"][0]
        assert long_w11.distance_km <= 25.7
        # 不得出现连续两天 SOS
        sos_days = [s.day_index for s in w11.sessions if s.is_sos_or_hard]
        for a, b in zip(sos_days, sos_days[1:], strict=False):
            assert b - a > 1

        # Pfitzinger R-12 (<=120.7km 禁双练)、R-11 (mp_sessions=5 拒收)、R-03 (days=7 禁 VO2MAX)
        w_low = generate_pfitzinger_week(week_number=6, weekly_km=110.0)
        assert not any(s.is_double_session for s in w_low.sessions)
        with pytest.raises(ValueError, match="R-12"):
            RunningWeekPlan(
                methodology=RunningMethodology.PFITZINGER_18W,
                week_number=6,
                weekly_distance_km=110.0,
                sessions=[
                    RunSessionSpec(
                        day_index=i,
                        run_type="E" if i != 0 else "OFF",
                        distance_km=0.0 if i == 0 else 18.0,
                        is_double_session=(i == 2),
                    )
                    for i in range(7)
                ],
            )
        with pytest.raises(ValueError, match="R-11"):
            RunningWeekPlan(
                methodology=RunningMethodology.PFITZINGER_18W,
                week_number=10,
                weekly_distance_km=90.0,
                mp_sessions_used_in_cycle=5,
                sessions=[
                    RunSessionSpec(
                        day_index=i,
                        run_type="OFF" if i == 0 else "E",
                        distance_km=0.0 if i == 0 else 15.0,
                    )
                    for i in range(7)
                ],
            )
        with pytest.raises(ValueError, match="R-03"):
            RunningWeekPlan(
                methodology=RunningMethodology.PFITZINGER_18W,
                week_number=17,
                weekly_distance_km=50.0,
                sessions=[
                    RunSessionSpec(
                        day_index=i,
                        run_type="VO2MAX" if i == 2 else ("OFF" if i == 0 else "E"),
                        distance_km=0.0 if i == 0 else 8.0,
                        is_sos_or_hard=(i == 2),
                        days_to_race=7 if i == 2 else None,
                    )
                    for i in range(7)
                ],
            )

    def test_st05_pfitzinger_doubles_and_5w_recovery(self) -> None:
        w_high = generate_pfitzinger_week(week_number=10, weekly_km=125.0)
        assert any(s.is_double_session for s in w_high.sessions)
        rec = post_race_5w_recovery(peak_weekly_km=88.5)
        assert len(rec) == 5
        assert rec[0]["ratio"] < rec[4]["ratio"]
        assert rec[0]["sos_allowed"] is False

        # Table 7.2 漏训 8 天禁补课叠加 + 6 周双马衔接模板
        rem = remediate_missed_days(8, weeks_to_race=10)
        assert rem["forbid_makeup_stacking"] is True
        assert rem["action"] == "direct_resume"
        dbl = multiple_marathoning_plan(6)
        assert dbl["weeks_between"] == 6
        assert len(dbl["schedule"]) == 6
        assert dbl["recovery_weeks"] == 2 and dbl["taper_weeks"] == 2

    def test_st06_running_methodology_deterministic_router(self) -> None:
        m = route_running_methodology(
            goal_distance="marathon",
            available_days_per_week=6,
            weekly_distance_km=90.0,
            max_long_run_tolerant_hours=2.5,
        )
        assert m is RunningMethodology.HANSONS_FULL

        m_pfitz = route_running_methodology(
            goal_distance="marathon",
            available_days_per_week=6,
            weekly_distance_km=105.0,
            max_long_run_tolerant_hours=3.5,
        )
        assert m_pfitz is RunningMethodology.PFITZINGER_18W


class TestS2StrengthST07ToST12AndST21ST22:
    def test_st07_spst_esd_and_hill_power_anchors(self) -> None:
        res_def = calc_esd(800.0, 2000.0)
        assert res_def.esd_pct == 60.0
        assert res_def.has_deficit is True
        assert res_def.training_focus == "RFD_EXPLOSIVE"

        res_ok = calc_esd(1200.0, 2000.0)
        assert res_ok.esd_pct == 40.0
        assert res_ok.has_deficit is False
        assert res_ok.training_focus == "MAX_STRENGTH"

        f_opt, v_opt, p_max = calc_hill_power_anchors(3000.0, 3.0)
        assert f_opt == 1500.0
        assert v_opt == 1.0
        assert p_max == 1500.0
        assert calc_allometric_score(3000.0, 80.0) > 0

        # v5.0.8 P2-1: IES = F_mm / T_m 与相对体重 IES/BM 量纲校验
        ies = calc_ies_and_gradients(2000.0, 400.0, body_mass_kg=80.0)
        assert ies["ies_n_per_s"] == 5000.0
        assert ies["ies_n_per_s_per_kg"] == 62.5
        ies_zero = calc_ies_and_gradients(2000.0, 400.0, body_mass_kg=0.0)
        assert ies_zero["ies_n_per_s_per_kg"] is None

    def test_st08_vbt_stop_and_l3_flexion_alert(self) -> None:
        rep = evaluate_spst_vbt(
            SPSTBiomechRequest(
                peak_force_n=2800.0,
                force_at_200ms_n=1200.0,
                first_rep_vel_mps=0.80,
                mean_concentric_vel_mps=0.70,  # 12.5% 损失
                vbt_goal=VBTGoal.POWER,
                torso_flexion_deg=50.0,
                external_load_kg=120.0,
                body_mass_kg=75.0,
                use_belt=False,
                valsalva_iap=False,
                left_limb_metric=2000.0,
                right_limb_metric=2400.0,  # 16.7% 失衡
            )
        )
        assert rep.vbt_should_stop is True
        assert rep.vbt_stop_reason == "VELOCITY_LOSS_EXCEEDS_10_PCT"
        assert "FLEXION_RELAXATION_ALERT" in rep.alert_codes
        assert "IAP_PROTECTION_LOST_20_PCT" in rep.alert_codes
        assert "ASYMMETRY_HIGH_RISK" in rep.alert_codes

    def test_st09_ss3_warmup_micro_loading_and_guardrails(self) -> None:
        ladder = generate_ss_warmup_ladder(100.0)
        assert ladder[0]["weight_kg"] == 20.0 and ladder[0]["sets"] == 2
        assert ladder[-2]["reps"] <= 2

        with pytest.raises((ValidationError, GuardrailViolationError)):
            BarbellNLPStateInput(
                exercise=BarbellExercise.BENCH_PRESS,
                working_weight_kg=60.0,
                thumbless_grip=True,
            )
        with pytest.raises((ValidationError, GuardrailViolationError)):
            BarbellNLPStateInput(
                exercise=BarbellExercise.POWER_CLEAN,
                working_weight_kg=60.0,
                reps_per_set=5,
            )
        with pytest.raises((ValidationError, GuardrailViolationError)):
            BarbellNLPStateInput(
                exercise=BarbellExercise.SQUAT,
                working_weight_kg=120.0,
                goodmorning_weight_kg=50.0,
                squat_1rm_or_work_kg=120.0,
            )

        nlp = advance_nlp_state(
            BarbellNLPStateInput(
                exercise=BarbellExercise.OVERHEAD_PRESS,
                working_weight_kg=52.5,
                consecutive_stalls=1,
            )
        )
        assert nlp.micro_loading_active is True
        assert 0.25 <= nlp.increment_kg <= 1.0

    def test_st10_cc1_parc_and_bridge_unlock(self) -> None:
        with pytest.raises(GuardrailViolationError) as exc:
            evaluate_bodyweight_step(
                BodyweightProgressionInput(
                    chain="bridge",
                    target_step=1,
                    parc=PARCEvaluation(
                        pain_free=True, form_perfect=True, rom_full=True, regularity_rate=0.95
                    ),
                    cc1_progress={"squat": 5, "leg_raise": 6},
                )
            )
        assert exc.value.guardrail_code == "CC1-BRIDGE-GATE"

        res = evaluate_bodyweight_step(
            BodyweightProgressionInput(
                chain="pushup",
                target_step=7,
                parc=PARCEvaluation(
                    pain_free=True, form_perfect=True, rom_full=True, regularity_rate=0.80
                ),
            )
        )
        assert res.can_upgrade is False
        assert "regularity_rate>=0.90" in res.missing_criteria

        # pushup=5 拦 HSPU；PARC(confidence_ready=False) 拦截；CC2 颈桥 bridge=5 拦 vs 6 放行
        with pytest.raises(GuardrailViolationError) as exc_hspu:
            evaluate_bodyweight_step(
                BodyweightProgressionInput(
                    chain="handstand_pushup",
                    target_step=1,
                    parc=PARCEvaluation(
                        pain_free=True, form_perfect=True, rom_full=True, regularity_rate=0.95
                    ),
                    cc1_progress={"pushup": 5},
                )
            )
        assert exc_hspu.value.guardrail_code == "CC1-HSPU-GATE"

        res_conf = evaluate_bodyweight_step(
            BodyweightProgressionInput(
                chain="pushup",
                target_step=7,
                parc=PARCEvaluation(
                    pain_free=True,
                    form_perfect=True,
                    rom_full=True,
                    regularity_rate=0.95,
                    confidence_ready=False,
                ),
            )
        )
        assert res_conf.can_upgrade is False
        assert "confidence_ready" in res_conf.missing_criteria

        with pytest.raises(GuardrailViolationError) as exc_neck:
            evaluate_bodyweight_step(
                BodyweightProgressionInput(
                    chain="neck_bridge",
                    target_step=1,
                    parc=PARCEvaluation(
                        pain_free=True, form_perfect=True, rom_full=True, regularity_rate=1.0
                    ),
                    cc1_progress={"bridge": 5},
                )
            )
        assert exc_neck.value.guardrail_code == "CC2-NECK-GATE"

        res_neck_ok = evaluate_bodyweight_step(
            BodyweightProgressionInput(
                chain="neck_bridge",
                target_step=1,
                parc=PARCEvaluation(
                    pain_free=True, form_perfect=True, rom_full=True, regularity_rate=1.0
                ),
                cc1_progress={"bridge": 6},
            )
        )
        assert res_neck_ok.can_upgrade is True

    def test_st11_cc_explosive_rules_and_cc2_gates(self) -> None:
        with pytest.raises(GuardrailViolationError) as exc:
            evaluate_bodyweight_step(
                BodyweightProgressionInput(
                    chain="press_flag",
                    target_step=1,
                    parc=PARCEvaluation(
                        pain_free=True, form_perfect=True, rom_full=True, regularity_rate=1.0
                    ),
                    clutch_flag_sec=8.0,
                )
            )
        assert exc.value.guardrail_code == "CC2-FLAG-GATE"

        with pytest.raises(GuardrailViolationError) as exc2:
            evaluate_bodyweight_step(
                BodyweightProgressionInput(
                    chain="explosive_plyo_pushup",
                    target_step=2,
                    parc=PARCEvaluation(
                        pain_free=True, form_perfect=True, rom_full=True, regularity_rate=1.0
                    ),
                    is_explosive_chain=True,
                    explosive_reps_per_set=5,
                )
            )
        assert exc2.value.guardrail_code == "CC-RULE-OF-THREE"

        timed = evaluate_bodyweight_step(
            BodyweightProgressionInput(
                chain="clutch_flag",
                target_step=1,
                parc=PARCEvaluation(
                    pain_free=True, form_perfect=True, rom_full=True, regularity_rate=1.0
                ),
                is_timed_software=True,
                explosive_reps_per_set=5,
            )
        )
        assert timed.explosive_prescription is not None
        assert timed.explosive_prescription["rule_of_three_exempt"] is True

    def test_st12_contreras_balance_and_bulgarian_60s(self) -> None:
        audit = audit_contreras_balance(
            pattern_sets={
                "horizontal_push": 12.0,
                "horizontal_pull": 4.0,  # 3:1 > 2:1
                "knee_dominant": 8.0,
                "hip_dominant": 6.0,
            },
            proximal_hamstring_sets=4.0,
            distal_hamstring_sets=0.0,
            exercise_ids=["bulgarian_split_squat"],
        )
        assert "水平推/拉" in audit.imbalanced_pairs
        assert "distal_knee_flexion" in audit.missing_hamstring_loci
        assert audit.inter_side_rest_sec == 60

    def test_st21_yayog_tier_ladder_and_autoregulation(self) -> None:
        tier = determine_yayog_tier(
            YayogGateTestInput(pushup_max=25, pullup_max=7, squat_max=45, plank_sec=95)
        )
        assert tier is YayogTier.MASTER_CLASS
        assert get_ladder_duration_sec("2.0", YayogTier.BASIC) == 270
        assert get_ladder_duration_sec("2.0", YayogTier.FIRST_CLASS) == 330
        assert get_ladder_duration_sec("1.0", YayogTier.FIRST_CLASS) == 450
        assert get_ladder_duration_sec("2.0", YayogTier.MASTER_CLASS) == 390
        assert get_ladder_duration_sec("1.0", YayogTier.BASIC) == 450

        w5 = generate_yayog_week(YayogPlanRequest(week_number=5, edition="2.0", tier=tier))
        assert w5.periodization_mode == "LP_4D"
        assert all(d["timer"] == "superset" for d in w5.days)

        w7 = generate_yayog_week(YayogPlanRequest(week_number=7, edition="2.0", tier=tier))
        assert w7.periodization_mode == "DUP_5D"
        assert w7.days[4]["timer"] == "stapper"

        assert autoregulate_interval_reps([7, 7, 7]) == "HOLD"
        assert autoregulate_interval_reps([5, 5, 5]) == "DOWNGRADE_VARIATION"

        w8 = generate_yayog_week(
            YayogPlanRequest(
                week_number=8,
                edition="2.0",
                tier=tier,
                logged_interval_sets=[12, 12, 12],
            )
        )
        assert w8.periodization_mode == "DUP_5D"
        assert w8.days[4]["timer"] == "stapper"
        assert w8.days[4]["duration_sec"] == 1200
        assert w8.autoregulation_action == "UPGRADE_VARIATION"

    def test_st22_yayog_133_tree_forbids_cross_category_swap(self) -> None:
        cat = load_catalog("yayog_133_exercises")
        assert cat["unique_name_count"] >= 133
        assert len(cat["hand_positions"]) >= 5
        push_node = next(n for n in cat["nodes"] if n["category"] == "push")
        legs_node = next(n for n in cat["nodes"] if n["category"] == "legs")
        with pytest.raises(GuardrailViolationError) as exc:
            substitute_yayog_exercise(push_node["node_id"], legs_node["node_id"])
        assert exc.value.guardrail_code == "YAYOG-CROSS-CATEGORY"


class TestS3HiitST13ToST16:
    def test_st13_mas_map_ift_cs_cp_css_models(self) -> None:
        m = calc_mas_map(six_min_run_distance_m=1600.0, ift_30_15_v_kmh=17.2)
        assert abs(m["mas_mps"] - 4.444) < 0.01
        assert m["ift_to_mas_factor"] == 0.93
        cs = calc_cs_cp_model(1200.0, 240.0, 3000.0, 720.0)
        assert abs(cs["cs_mps"] - 3.75) < 0.01
        assert abs(cs["d_prime_m"] - 300.0) < 1.0
        css = calc_swimming_css(t400_sec=400.0, t200_sec=190.0)
        assert abs(css["css_sec_per_100m"] - 105.0) < 0.1
        ift = calc_ift_distance(19.0, 30.0, cod_severity="mid")
        assert ift["adjusted_target_distance_m"] < ift["raw_distance_m"]

        # Spec §6.2 精确断言：ASR/APR 目标值 18.8 & 30-15 IFT (15s, 2 COD/mid) -> 75.21 m
        asr = calc_asr_apr_target(16.0, 30.0, 0.20)
        assert asr["target_speed_or_power"] == pytest.approx(18.8, abs=1e-6)
        ift_2cod = calc_ift_distance(19.0, 15.0, cod_severity="mid")
        assert ift_2cod["adjusted_target_distance_m"] == pytest.approx(75.21, abs=0.02)

    def test_st14_short_hiit_and_gbhiit_and_hr_drop_blocked(self) -> None:
        with pytest.raises((ValidationError, GuardrailViolationError)):
            HIITPrescriptionRequest(
                profile=HIITPhysioProfile(mas_mps=4.4),
                work_sec=30,
                intensity_pct_mas=110.0,
                intensity_anchor="HR",
            )
        with pytest.raises((ValidationError, GuardrailViolationError)):
            HIITPrescriptionRequest(
                profile=HIITPhysioProfile(mas_mps=4.4),
                work_sec=180,
                intensity_pct_mas=95.0,
                relief_trigger_mode="hr_drop_threshold",
            )
        with pytest.raises((ValidationError, GuardrailViolationError)):
            HIITPrescriptionRequest(
                profile=HIITPhysioProfile(mas_mps=4.4),
                weapon=HIITWeapon.GBHIIT,
            )

    def test_st15_ergometers_torque_ratio_rower_primer_and_home(self) -> None:
        assert power_bike_torque_ratio(60.0, 120.0) == 2.0
        primer = rower_taper_workout(days_to_race=2, cp_w=300.0)
        assert primer["protocol"] == "PLEWS_D2_PRIMER"
        assert primer["intensity_pct_cp"] == 102.0
        with pytest.raises(GuardrailViolationError):
            rower_taper_workout(days_to_race=5, cp_w=300.0, requested_weapon="LONG_HIIT")
        home = home_no_equipment_hiit(work_sec=30, relief_sec=30, rounds=10)
        assert home["hr_anchor_allowed"] is False

    def test_st16_cr06_pre_strength_and_flight_24h_protection(self) -> None:
        rx = prescribe_hiit_session(
            HIITPrescriptionRequest(
                profile=HIITPhysioProfile(mas_mps=4.5, map_w=320.0),
                modality="running",
                hiit_type=HIITType.TYPE_4_AEROBIC_AN_NM,
                weapon=HIITWeapon.SIT,
                work_sec=30,
                intensity_pct_mas=120.0,
                has_strength_in_next_24h=True,
            )
        )
        assert rx.modality == "power_bike"
        assert rx.hiit_type is HIITType.TYPE_1_AEROBIC

        with pytest.raises(GuardrailViolationError) as exc:
            prescribe_hiit_session(
                HIITPrescriptionRequest(
                    profile=HIITPhysioProfile(mas_mps=4.5),
                    hiit_type=HIITType.TYPE_5_ANAEROBIC_NM,
                    hours_since_long_flight=10.0,
                )
            )
        assert exc.value.guardrail_code == "HIIT-FLIGHT-24H"


class TestS4MobilityST17ToST20:
    def test_st17_starrett_5step_funnel_and_gr03_nerve_stop(self) -> None:
        # Step 0 红线即刻拦截
        with pytest.raises(GuardrailViolationError) as exc:
            run_starrett_5step_funnel(
                MobilityDiagnosisRequest(nerve_or_pinch_red_flag=True)
            )
        assert exc.value.guardrail_code == "GR-03"

        # Step 1 动作控制未审计优先推 Bracing & Screen
        s1 = run_starrett_5step_funnel(
            MobilityDiagnosisRequest(motor_control_checked=False, fault_key="ankle_anterior_pinch")
        )
        assert s1.funnel_step_reached == 1
        assert len(s1.motor_control_prerequisite) >= 3

        # 动作控制已审计 -> ankle_anterior_pinch -> PISTOL, [13,14,12], Banded Heel Cord
        s3 = run_starrett_5step_funnel(
            MobilityDiagnosisRequest(motor_control_checked=True, fault_key="ankle_anterior_pinch")
        )
        assert "PISTOL" in s3.archetypes
        assert 13 in s3.starrett_areas
        assert any("Banded Heel Cord" in d for d in s3.recommended_drills)
        assert s3.min_dose_sec_per_side >= 120
        assert s3.requires_test_retest is True

    def test_st18_beighton_hypermobility_shield(self) -> None:
        hyp = run_starrett_5step_funnel(
            MobilityDiagnosisRequest(
                beighton_score=6,
                motor_control_checked=True,
                fault_key="ankle_anterior_pinch",
            )
        )
        assert hyp.allow_banded_flossing is False
        assert hyp.allowed_movement_categories == ["category_1_foundation_12"]
        assert StretchType.STATIC in hyp.forbidden_stretch_types
        assert StretchType.PASSIVE in hyp.forbidden_stretch_types
        assert StretchType.PNF in hyp.forbidden_stretch_types

    def test_st19_walker_9types_ais_2s_cap_and_sedentary_debt(self) -> None:
        # 9 种类型完整覆盖
        assert len(list(StretchType)) == 9
        pre_static = validate_stretch_prescription(
            StretchType.STATIC, StretchTimingContext.PRE_WARMUP
        )
        assert pre_static.allowed is False and pre_static.guardrail_code == "WALKER-PRE-STATIC"

        ais_ok = validate_stretch_prescription(
            StretchType.AIS, StretchTimingContext.PRE_WARMUP, ais_hold_sec=2.0
        )
        assert ais_ok.allowed is True

        ais_bad = validate_stretch_prescription(
            StretchType.AIS, StretchTimingContext.PRE_WARMUP, ais_hold_sec=5.0
        )
        assert ais_bad.allowed is False and ais_bad.guardrail_code == "WALKER-AIS-2S"

        plan = route_mobility_diagnosis(MobilityDiagnosisRequest(sedentary_minutes_today=90))
        assert plan.sedentary_anterior_debt_min == 12.0

    def test_st20_plantar_fasciitis_acute_vs_subacute_dual_mapping(self) -> None:
        acute = route_mobility_diagnosis(
            MobilityDiagnosisRequest(injury_id="plantar_fasciitis", hours_since_injury=48.0)
        )
        assert acute.allow_stretching is False
        assert acute.guardrail_triggered == "GR-02"

        subacute = route_mobility_diagnosis(
            MobilityDiagnosisRequest(injury_id="plantar_fasciitis", hours_since_injury=120.0)
        )
        assert subacute.allow_stretching is True
        top_ids = [s["stretch_id"] for s in subacute.walker_top5_stretches]
        assert top_ids == ["J03", "J06", "K04", "K07", "L05"]
        assert subacute.starrett_areas == [13, 14]
        assert set(subacute.allowed_stretch_types) == {StretchType.STATIC, StretchType.ACTIVE}

        # ST-20: 青少年发育期全局禁 ISOMETRIC
        youth_iso = validate_stretch_prescription(
            StretchType.ISOMETRIC,
            StretchTimingContext.RECOVERY_SESSION,
            is_youth_developing=True,
        )
        assert youth_iso.allowed is False
        assert youth_iso.guardrail_code == "GR-YOUTH-ISO"
        youth_plan = route_mobility_diagnosis(
            MobilityDiagnosisRequest(is_youth_developing=True)
        )
        assert StretchType.ISOMETRIC in youth_plan.forbidden_stretch_types
        assert StretchType.ISOMETRIC not in youth_plan.allowed_stretch_types


def test_v502_phase3_specialized_engines_guardrails_and_fixes() -> None:
    """v5.0.2 Phase 3 专项 S1–S4 10 项漏洞回归验证。"""
    import datetime as dt

    from sse_specialized.contracts import SpecializedContext
    from sse_specialized.running import (
        RunningPlanRequest,
        VdotCalcRequest,
        compute_vdot_profile,
        generate_running_macro_plan,
    )

    # 1. S1 核心 P1 volume_multiplier=0.0 输出全周 OFF (0.0 km)，禁下限反向抬升
    p1_ctx = SpecializedContext(
        as_of_date=dt.date(2026, 12, 14),
        volume_multiplier=0.0,
        intensity_cap="REST",
    )
    for goal, days, km in (
        ("5k", 5, 40.0),
        ("marathon", 6, 90.0),
        ("marathon", 5, 90.0),
    ):
        plan = generate_running_macro_plan(
            RunningPlanRequest(
                goal_distance=goal,
                available_days_per_week=days,
                weekly_distance_km=km,
            ),
            ctx=p1_ctx,
        )
        assert plan.sample_weeks[0].weekly_distance_km == 0.0
        assert all(
            s.run_type == "OFF" and s.distance_km == 0.0
            for s in plan.sample_weeks[0].sessions
        )

    # 2. S1 vdot_engine 24°C 高温降速对齐 Hansons 阶梯口径（21.0–26.5°C -> +6.0 s/km）
    v20 = compute_vdot_profile(VdotCalcRequest(vdot=50.0))
    v24 = compute_vdot_profile(VdotCalcRequest(vdot=50.0, ambient_temp_c=24.0))
    slow_diff = v24.m_pace_sec_km - v20.m_pace_sec_km
    assert slow_diff == pytest.approx(6.0, abs=0.1)

    # 3. S1 Pfitzinger 95 km 不双计超标（偏差 <= 1.5 km）
    pfitz_w = generate_pfitzinger_week(week_number=5, weekly_km=95.0)
    assert abs(pfitz_w.weekly_distance_km - 95.0) <= 1.5

    # 4. S1 Hansons 非末 10 天周还原 3 SOS（周日 LONG 为 SOS）
    han_w = generate_hansons_week(week_number=11, weekly_peak_km=95.0)
    assert sum(1 for s in han_w.sessions if s.is_sos_or_hard) == 3
    assert han_w.sessions[6].run_type == "LONG" and han_w.sessions[6].is_sos_or_hard is True

    # 5. S2 囚徒健身爆发力六原则拦截 5x3=15 等非法总次数
    with pytest.raises(GuardrailViolationError) as exc_cc:
        evaluate_bodyweight_step(
            BodyweightProgressionInput(
                chain="explosive_plyo_pushup",
                target_step=2,
                parc=PARCEvaluation(
                    pain_free=True, form_perfect=True, rom_full=True, regularity_rate=1.0
                ),
                is_explosive_chain=True,
                explosive_reps_per_set=3,
                explosive_sets=5,
            )
        )
    assert exc_cc.value.guardrail_code == "CC-RULE-OF-SIX"

    # 6. S2 Starting Strength 纯 3e 模式：连续 3 次停滞不隐式 -10% Reset，置位 nlp_completed=True
    ss_done = advance_nlp_state(
        BarbellNLPStateInput(
            exercise=BarbellExercise.SQUAT,
            working_weight_kg=100.0,
            completed_all_reps=False,
            consecutive_stalls=3,
        )
    )
    assert ss_done.next_weight_kg == 100.0
    assert ss_done.increment_kg == 0.0
    assert ss_done.nlp_completed is True

    # 7. S3 HIIT CR-06 降级同步钳制强度 <= 105% 并重算瓦数
    cr06_hiit = prescribe_hiit_session(
        HIITPrescriptionRequest(
            profile=HIITPhysioProfile(mas_mps=4.5, map_w=280.0),
            modality="running",
            hiit_type=HIITType.TYPE_4_AEROBIC_AN_NM,
            weapon=HIITWeapon.SIT,
            work_sec=30,
            intensity_pct_mas=160.0,
            has_strength_in_next_24h=True,
        )
    )
    assert cr06_hiit.hiit_type is HIITType.TYPE_1_AEROBIC
    assert cr06_hiit.intensity_pct_mas <= 105.0
    assert float(cr06_hiit.ergometer_details["target_watts"]) <= 280.0 * 1.05 + 0.1

    # 8. S3 区分户外 running 与 treadmill（户外跑不套“提前 5 秒上带调速”）
    outdoor_hiit = prescribe_hiit_session(
        HIITPrescriptionRequest(
            profile=HIITPhysioProfile(mas_mps=4.5),
            modality="running",
            work_sec=60,
            intensity_pct_mas=100.0,
            home_no_cardio_machines=False,
            has_strength_in_next_24h=False,
        )
    )
    assert outdoor_hiit.ergometer_details["equipment"] == "outdoor_running"
    assert "上带调速" not in str(outdoor_hiit.ergometer_details)

    # 9. S4 Mobility pre_warmup 剔除 STATIC/PASSIVE/BALLISTIC，请求 STATIC 触发 WALKER-PRE-STATIC
    pre_plan = route_mobility_diagnosis(
        MobilityDiagnosisRequest(
            injury_id="plantar_fasciitis",
            timing_context=StretchTimingContext.PRE_WARMUP,
            requested_stretch_type=StretchType.STATIC,
        )
    )
    assert pre_plan.guardrail_triggered == "WALKER-PRE-STATIC"
    assert StretchType.STATIC not in pre_plan.allowed_stretch_types
    assert StretchType.BALLISTIC not in pre_plan.allowed_stretch_types
    assert pre_plan.walker_top5_stretches == []

    # 10. S4 Mobility acute_injury（即使未传 hours_since_injury）强制 GR-02 禁拉
    acute_no_hrs = route_mobility_diagnosis(
        MobilityDiagnosisRequest(
            injury_id="plantar_fasciitis",
            timing_context=StretchTimingContext.ACUTE_INJURY,
            hours_since_injury=None,
        )
    )
    assert acute_no_hrs.allow_stretching is False
    assert acute_no_hrs.guardrail_triggered == "GR-02"
    assert acute_no_hrs.allowed_stretch_types == []

    # 11. S1 Running metadata={"host_priority": "REST"} 兜底清零（即使 volume_multiplier=0.75）
    rest_ctx = SpecializedContext(
        as_of_date=dt.date(2026, 12, 15),
        volume_multiplier=0.75,
        intensity_cap="<= Z2",
        metadata={"host_priority": "REST"},
    )
    rest_plan = generate_running_macro_plan(
        RunningPlanRequest(
            goal_distance="marathon",
            available_days_per_week=5,
            weekly_distance_km=60.0,
            total_weeks=18,
            vdot=50.0,
        ),
        ctx=rest_ctx,
    )
    assert rest_plan.sample_weeks[0].weekly_distance_km == 0.0
    assert len(rest_plan.sample_weeks[0].sessions) == 7
    assert all(
        s.run_type == "OFF" and s.distance_km == 0.0 for s in rest_plan.sample_weeks[0].sessions
    )
