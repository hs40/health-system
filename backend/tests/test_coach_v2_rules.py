"""Phase 2 单元测试：确定性调课规则引擎、ATL/CTL/TSB、夜班保护与本地兜底转换。"""

from __future__ import annotations

import datetime as dt

from app.domain.coach_rules import (
    CoachDecision,
    CoachRuleInput,
    evaluate_daily_adjustment,
    validate_session_against_verdict,
)
from app.domain.load.acwr import load_metrics_on
from app.domain.plan_transformer import build_fallback_rationale, transform_session_fallback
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
    assert "自动降级" in rationale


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
    fallback = transform_session_fallback(D, _easy_run(), verdict)
    assert fallback is not None
    assert fallback.sport in (Sport.STRENGTH, Sport.MOBILITY)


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
