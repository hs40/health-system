"""Phase 2 单元测试：确定性调课规则引擎、ATL/CTL/TSB、夜班保护与本地兜底转换。"""

from __future__ import annotations

import datetime as dt

from app.domain import rule_registry as rr
from app.domain.daily_adjustment import (
    DECISION_LABELS_ZH,
    CoachDecision,
    CoachRuleInput,
    evaluate_daily_adjustment,
    validate_session_against_verdict,
)
from app.domain.indoor_cardio import (
    FORBIDDEN_CARDIO_EQUIPMENT,
    build_no_equipment_indoor_cardio,
    has_forbidden_cardio_equipment,
)
from app.domain.load.acwr import load_metrics_on
from app.domain.plan_transformer import build_fallback_rationale, transform_session_fallback
from app.domain.prescription import to_garmin_workout
from app.domain.training_profile import TrainingProfile
from app.schemas.domain import StrengthSet, TrainingSession
from app.schemas.enums import Sport

D = dt.date(2026, 12, 3)


def _interval_run(day: dt.date = D) -> TrainingSession:
    return TrainingSession(
        id=f"session-{day.isoformat()}",
        date=day,
        sport=Sport.RUNNING,
        name="5×5min @140~152 有氧间歇跑步",
        target_hr_zone="Z3",
        duration_min=45,
        warmup=[{"name": "慢跑热身", "duration_sec": 300}],
        main=[
            {
                "repeat": 5,
                "steps": [
                    {
                        "kind": "interval",
                        "name": "间歇跑",
                        "duration_sec": 300,
                        "hr_low": 140,
                        "hr_high": 152,
                    },
                    {"kind": "recovery", "name": "慢跑恢复", "duration_sec": 120, "hr_zone": 2},
                ],
            }
        ],
        cooldown=[{"name": "放松拉伸", "duration_sec": 300}],
    )


def _easy_run(day: dt.date = D) -> TrainingSession:
    return TrainingSession(
        id=f"session-{day.isoformat()}",
        date=day,
        sport=Sport.RUNNING,
        name="30min @125~139 有氧轻松跑",
        target_hr_zone="Z2",
        duration_min=30,
        main=[{"name": "轻松跑", "duration_sec": 1800, "hr_zone": 2}],
    )


def test_load_metrics_on_computes_atl_ctl_tsb_and_rest_streak():
    loads = {D - dt.timedelta(days=i): 50.0 for i in range(4, 30)}
    # 最近 3 天 (D-1, D-2, D-3) 未训练
    m = load_metrics_on(loads, D)
    assert m["rest_days_streak"] == 3
    assert m["ctl"] > m["atl"]
    assert m["tsb"] > 0
    assert m["acwr"] is not None and m["acwr"] < 1.0


def test_downgrade_on_short_sleep_and_low_hrv():
    verdict = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=D,
            sleep_hours=5.3,
            sleep_score=58,
            hrv_last_night_avg=42.0,
            hrv_status="LOW",
            hrv_baseline_mean=55.0,
            hrv_baseline_std=5.0,
            hrv_baseline_mature=True,
            resting_heart_rate=56,
            rhr_baseline_mean=52.0,
            rhr_baseline_mature=True,
            body_battery_morning=52,
            acwr=1.10,
            planned_session=_interval_run(),
        )
    )
    assert verdict.decision is CoachDecision.DOWNGRADE
    assert verdict.max_hr_zone == "Z2"
    assert verdict.max_duration_min <= 35

    fallback = transform_session_fallback(D, _interval_run(), verdict)
    assert fallback is not None
    assert fallback.sport is Sport.RUNNING
    assert fallback.target_hr_zone == "Z2"
    assert fallback.duration_min <= 30
    assert fallback.name.startswith("调整")
    rationale = build_fallback_rationale(verdict, _interval_run(), fallback)
    assert "【降级】" in rationale


def test_upgrade_and_makeup_missed_session_when_well_recovered_and_low_acwr():
    verdict = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=D,
            sleep_hours=7.8,
            sleep_score=86,
            recent_sleep_scores=(82, 85, 86),
            hrv_last_night_avg=62.0,
            hrv_status="BALANCED",
            hrv_baseline_mean=58.0,
            hrv_baseline_std=4.0,
            hrv_baseline_mature=True,
            resting_heart_rate=51,
            rhr_baseline_mean=52.0,
            rhr_baseline_mature=True,
            body_battery_morning=85,
            acwr=0.72,
            rest_days_streak=3,
            planned_session=_easy_run(),
            missed_sessions=[
                {
                    "date": (D - dt.timedelta(days=2)).isoformat(),
                    "name": "长距离耐力跑 50min",
                    "sport": "running",
                    "duration_min": 50,
                    "target_hr_zone": "Z2",
                }
            ],
        )
    )
    assert verdict.decision is CoachDecision.UPGRADE_MAKEUP
    assert verdict.makeup_candidate is not None
    fallback = transform_session_fallback(D, _easy_run(), verdict)
    assert fallback is not None
    assert fallback.duration_min >= 45
    assert fallback.name.startswith("调整")


def test_night_shift_day0_does_not_force_rest_or_downgrade():
    """夜班当天（Day 0）不强设休息或降级，仅在下夜班次日保护。"""
    verdict = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=D,
            sleep_hours=7.6,
            sleep_score=80,
            hrv_status="BALANCED",
            body_battery_morning=78,
            acwr=1.05,
            is_night_shift_today=True,
            is_night_shift_yesterday=False,
            planned_session=_interval_run(),
        )
    )
    assert verdict.decision is CoachDecision.MAINTAIN
    assert verdict.night_shift_protected is False


def test_coach_rules_thresholds_match_rule_registry():
    """唯一阈值源验证：sleep_score=62 ≥ SLEEP_SCORE_LOW(60) 不应再触发睡眠降级。"""
    verdict = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=D,
            sleep_hours=7.2,
            sleep_score=62,
            hrv_status="BALANCED",
            body_battery_morning=70,
            acwr=1.05,
            planned_session=_easy_run(),
        )
    )
    assert verdict.decision is CoachDecision.MAINTAIN
    assert DECISION_LABELS_ZH[CoachDecision.REST] == "休息"
    assert DECISION_LABELS_ZH[CoachDecision.DOWNGRADE] == "降级"
    assert DECISION_LABELS_ZH[CoachDecision.MAINTAIN] == "维持"
    assert DECISION_LABELS_ZH[CoachDecision.UPGRADE_MAKEUP] == "进阶"
    assert rr.RULE_VERSION == "1.3.0"


def test_night_shift_blocks_upgrade_and_downgrades_high_intensity():
    verdict = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=D,
            sleep_hours=7.8,
            sleep_score=85,
            hrv_status="BALANCED",
            body_battery_morning=80,
            acwr=0.75,
            rest_days_streak=3,
            is_night_shift_yesterday=True,
            planned_session=_interval_run(),
        )
    )
    assert verdict.decision is CoachDecision.DOWNGRADE
    assert verdict.night_shift_protected is True


def test_weather_swap_moves_running_indoors():
    verdict = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=D,
            sleep_hours=7.5,
            sleep_score=80,
            hrv_status="BALANCED",
            body_battery_morning=75,
            acwr=1.05,
            planned_session=_easy_run(),
            weather_force_indoor=True,
            weather_reason="中雨 4℃",
        )
    )
    assert verdict.decision is CoachDecision.WEATHER_SWAP
    assert verdict.weather_swap is True
    assert Sport.INDOOR_CARDIO.value in verdict.allowed_sports
    fallback = transform_session_fallback(D, _easy_run(), verdict)
    assert fallback is not None
    assert fallback.sport is Sport.INDOOR_CARDIO
    assert fallback.upload_allowed is True
    assert not has_forbidden_cardio_equipment(fallback)
    ok, errs = validate_session_against_verdict(
        fallback, verdict, TrainingProfile().dumbbell_weights_kg
    )
    assert ok is True, errs
    workout = to_garmin_workout(fallback)
    assert workout["sportType"]["sportTypeKey"] == "cardio_training"
    assert workout["workoutSegments"][0]["workoutSteps"]


def test_weather_swap_on_interval_run_and_downgrade_indoor_cardio():
    prof = TrainingProfile()
    verdict = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=D,
            sleep_hours=7.6,
            sleep_score=82,
            hrv_status="BALANCED",
            body_battery_morning=78,
            acwr=1.05,
            planned_session=_interval_run(),
            weather_force_indoor=True,
            weather_reason="低温 2℃",
        )
    )
    assert verdict.decision is CoachDecision.WEATHER_SWAP
    fallback = transform_session_fallback(D, _interval_run(), verdict, prof)
    assert fallback is not None
    assert fallback.sport is Sport.INDOOR_CARDIO
    assert fallback.target_hr_zone == "Z3"
    assert any(isinstance(s, dict) and s.get("repeat") for s in fallback.main)
    assert not has_forbidden_cardio_equipment(fallback)
    workout = to_garmin_workout(fallback)
    w_steps = workout["workoutSegments"][0]["workoutSteps"]
    assert any(st.get("type") == "RepeatGroupDTO" for st in w_steps)

    # 降级 + 天气强制室内 → 切换为轻度无器械踏步有氧（无 repeat），并可通过护栏校验
    down_verdict = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=D,
            sleep_hours=5.2,
            sleep_score=55,
            hrv_status="LOW",
            body_battery_morning=50,
            acwr=1.0,
            planned_session=_interval_run(),
            weather_force_indoor=True,
            weather_reason="寒潮小雨 3℃",
        )
    )
    assert down_verdict.decision is CoachDecision.DOWNGRADE
    down_fallback = transform_session_fallback(D, _interval_run(), down_verdict, prof)
    assert down_fallback is not None
    assert down_fallback.sport is Sport.INDOOR_CARDIO
    assert down_fallback.target_hr_zone == "Z2"
    assert down_fallback.duration_min == 25
    assert not any(isinstance(s, dict) and s.get("repeat") for s in down_fallback.main)
    ok, errs = validate_session_against_verdict(
        down_fallback, down_verdict, prof.dumbbell_weights_kg
    )
    assert ok is True, errs


def test_no_equipment_indoor_cardio_templates_and_guardrails():
    prof = TrainingProfile()
    even_day = dt.date(2026, 12, 4)
    odd_day = dt.date(2026, 12, 5)
    s1 = build_no_equipment_indoor_cardio(
        even_day, duration_min=40, profile=prof, target_zone="Z2"
    )
    s2 = build_no_equipment_indoor_cardio(
        odd_day, duration_min=40, profile=prof, target_zone="Z2"
    )
    assert s1.name != s2.name
    assert not has_forbidden_cardio_equipment(s1)
    assert not has_forbidden_cardio_equipment(s2)

    # 规则注册表的热身/主项名称不得包含单车/椭圆机/跑步机
    warmup_txt = rr.PRESCRIPTION_WARMUP_NAMES["indoorCardio"]
    main_txt = rr.PRESCRIPTION_MAIN_NAMES["indoorCardio"]
    assert not any(kw in warmup_txt for kw in FORBIDDEN_CARDIO_EQUIPMENT)
    assert not any(kw in main_txt for kw in FORBIDDEN_CARDIO_EQUIPMENT)

    # 模型若擅自给出椭圆机/动感单车，必须被安全护栏拦截
    verdict = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=D,
            sleep_hours=7.5,
            sleep_score=80,
            hrv_status="BALANCED",
            body_battery_morning=75,
            acwr=1.05,
            planned_session=_easy_run(),
            weather_force_indoor=True,
            weather_reason="小雨 3℃",
        )
    )
    bad_cardio = TrainingSession(
        id="s-bad-cardio",
        date=D,
        sport=Sport.INDOOR_CARDIO,
        name="调整：室内椭圆机 40min",
        target_hr_zone="Z2",
        duration_min=40,
        main=[{"name": "低阻力椭圆机有氧", "duration_sec": 1800, "hr_zone": 2}],
    )
    ok, errs = validate_session_against_verdict(bad_cardio, verdict, prof.dumbbell_weights_kg)
    assert ok is False
    assert any("椭圆机" in e for e in errs)


def test_validate_session_rejects_out_of_bound_llm_output():
    verdict = evaluate_daily_adjustment(
        CoachRuleInput(on_date=D, sleep_hours=5.2, sleep_score=55, planned_session=_interval_run())
    )
    assert verdict.decision is CoachDecision.DOWNGRADE
    bad_ts = _interval_run()
    ok, errs = validate_session_against_verdict(
        bad_ts, verdict, TrainingProfile().dumbbell_weights_kg
    )
    assert ok is False
    assert errs

    bad_weight = TrainingSession(
        id="s-w",
        date=D,
        sport=Sport.STRENGTH,
        name="哑铃",
        target_hr_zone="Z2",
        duration_min=30,
        strength=[StrengthSet(exercise="弯举", sets=3, reps=10, load_kg=12.0, rest_sec=60)],
    )
    ok2, errs2 = validate_session_against_verdict(
        bad_weight, verdict, TrainingProfile().dumbbell_weights_kg
    )
    assert ok2 is False
    assert any("12.0kg" in e for e in errs2)


def test_running_never_overwritten_with_strength_and_strength_anti_insomnia_guardrails():
    """验证原定跑步不覆盖为力量；昨日力量/高强跑次日禁排力量；组间休息 <60s 被拦截。"""
    prof = TrainingProfile()
    # 1) 维持原定跑步 → allowed_sports 锁定 running，绝不允许模型改力量
    v_maintain = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=D,
            sleep_hours=7.5,
            sleep_score=80,
            hrv_status="BALANCED",
            body_battery_morning=78,
            acwr=1.05,
            planned_session=_easy_run(),
        ),
        prof,
    )
    assert v_maintain.decision is CoachDecision.MAINTAIN
    assert v_maintain.allowed_sports == (Sport.RUNNING.value,)

    # 2) 天气转室内 / 降级原定跑步 → 允许 indoorCardio/mobility（或 running/mobility），
    #    绝不允许覆盖为 strength
    v_weather = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=D,
            sleep_hours=7.5,
            sleep_score=80,
            hrv_status="BALANCED",
            body_battery_morning=78,
            acwr=1.05,
            planned_session=_easy_run(),
            weather_force_indoor=True,
            weather_reason="低温 2℃",
        ),
        prof,
    )
    assert Sport.STRENGTH.value not in v_weather.allowed_sports

    v_down = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=D,
            sleep_hours=5.2,
            sleep_score=55,
            hrv_status="LOW",
            body_battery_morning=50,
            acwr=1.05,
            planned_session=_interval_run(),
        ),
        prof,
    )
    assert Sport.STRENGTH.value not in v_down.allowed_sports

    # 3) 昨日力量或高强度跑 → 今日原定力量强制降级且禁止 strength，rest_sec < 60 也被拦截
    planned_str = TrainingSession(
        id="s-str",
        date=D,
        sport=Sport.STRENGTH,
        name="居家哑铃力量",
        target_hr_zone="Z2",
        duration_min=45,
        strength=[StrengthSet(exercise="深蹲", sets=3, reps=12, load_kg=4.0, rest_sec=75)],
    )
    v_consec = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=D,
            sleep_hours=7.5,
            sleep_score=80,
            hrv_status="BALANCED",
            body_battery_morning=78,
            acwr=1.05,
            planned_session=planned_str,
            yesterday_sport=Sport.STRENGTH.value,
        ),
        prof,
    )
    assert v_consec.decision is CoachDecision.DOWNGRADE
    assert v_consec.strength_forbidden is True
    assert Sport.STRENGTH.value not in v_consec.allowed_sports

    v_after_hi_run = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=D,
            sleep_hours=7.5,
            sleep_score=80,
            hrv_status="BALANCED",
            body_battery_morning=78,
            acwr=1.05,
            planned_session=planned_str,
            yesterday_sport=Sport.RUNNING.value,
            yesterday_high_intensity_run=True,
        ),
        prof,
    )
    assert v_after_hi_run.strength_forbidden is True
    ok_forbid, _ = validate_session_against_verdict(
        planned_str, v_after_hi_run, prof.dumbbell_weights_kg
    )
    assert ok_forbid is False

    # 组间休息 < 30s 必须拦截；180s 最大力量长休放行
    v_str_ok = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=D,
            sleep_hours=7.5,
            sleep_score=80,
            hrv_status="BALANCED",
            body_battery_morning=78,
            acwr=1.05,
            planned_session=planned_str,
        ),
        prof,
    )
    short_rest = planned_str.model_copy(
        update={
            "strength": [
                StrengthSet(exercise="深蹲", sets=3, reps=12, load_kg=4.0, rest_sec=20)
            ]
        }
    )
    ok_rest, errs_rest = validate_session_against_verdict(
        short_rest, v_str_ok, prof.dumbbell_weights_kg
    )
    assert ok_rest is False
    assert any("30s" in e for e in errs_rest)

    long_max_rest = planned_str.model_copy(
        update={
            "strength": [
                StrengthSet(exercise="保加利亚分腿蹲", sets=4, reps=5, load_kg=8.0, rest_sec=180)
            ]
        }
    )
    ok_max, errs_max = validate_session_against_verdict(
        long_max_rest, v_str_ok, prof.dumbbell_weights_kg
    )
    assert ok_max is True, errs_max
