"""v4.0 统一风控与教练决策规则单元测试。"""

from __future__ import annotations

import datetime as dt

from app.domain import rule_registry as rr
from app.domain.coach_rules import CoachDecision, CoachRuleInput, evaluate_daily_adjustment
from app.domain.risk import RiskInput, evaluate
from app.domain.sleep import NIGHT_SHIFT_DEADLINE_HOUR, SLEEP_NONE, should_defer
from app.schemas.enums import PriorityLevel

D = dt.date(2026, 12, 6)


def _healthy_risk(**kw) -> RiskInput:
    base = dict(
        on_date=D,
        acwr_ratio=1.0,
        hrv_status="BALANCED",
        hrv_last_night_avg=62.0,
        hrv_baseline=60.0,
        hrv_baseline_std=5.0,
        hrv_baseline_mature=True,
        hrv_balanced_streak=3,
        resting_heart_rate=51,
        rhr_baseline=52.0,
        rhr_baseline_mature=True,
        sleep_score=85,
        sleep_hours=7.8,
        body_battery_morning=85,
    )
    base.update(kw)
    return RiskInput(**base)


def test_rule_version_is_v1_0_0_across_risk_and_coach():
    assert rr.RISK_RULE_VERSION == "1.1.0"
    assert rr.RULE_VERSION == "1.1.0"
    res = evaluate(_healthy_risk())
    assert res.rule_version == "1.1.0"
    assert res.priority is PriorityLevel.PROGRESS


def test_readiness_below_45_with_at_least_2_dims_forces_p1_rest():
    res = evaluate(
        _healthy_risk(
            sleep_score=50,
            sleep_hours=4.0,
            hrv_last_night_avg=45.0,
            hrv_status="LOW",
            resting_heart_rate=60,
            body_battery_morning=41,
        )
    )
    assert res.priority is PriorityLevel.REST
    assert "P1-READINESS" in res.triggered_rules


def test_readiness_single_dim_does_not_trigger_p1_readiness():
    """仅 1 个生理维度可用时，不得误触发 P1-READINESS。"""
    res = evaluate(
        RiskInput(
            on_date=D,
            body_battery_morning=41,
        )
    )
    assert "P1-READINESS" not in res.triggered_rules


def test_pain_warning_flag_forces_p1_rest_and_coach_rest():
    res = evaluate(_healthy_risk(pain_warning_flag=True))
    assert res.priority is PriorityLevel.REST
    assert "P1-PAIN" in res.triggered_rules

    verdict = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=D,
            sleep_hours=8.0,
            sleep_score=88,
            hrv_status="BALANCED",
            body_battery_morning=88,
            pain_warning_flag=True,
        )
    )
    assert verdict.decision is CoachDecision.REST
    assert verdict.strength_forbidden is True


def test_alcohol_prev_blocks_p3_upgrade():
    res = evaluate(_healthy_risk(alcohol_prev=True))
    assert res.priority is not PriorityLevel.PROGRESS

    verdict = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=D,
            sleep_hours=8.0,
            sleep_score=88,
            hrv_status="BALANCED",
            body_battery_morning=88,
            acwr=0.80,
            rest_days_streak=2,
            alcohol_prev=True,
        )
    )
    assert verdict.decision is not CoachDecision.UPGRADE_MAKEUP
    assert verdict.decision is CoachDecision.MAINTAIN

    verdict_down = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=D,
            sleep_hours=7.5,
            sleep_score=65,
            hrv_status="BALANCED",
            body_battery_morning=75,
            alcohol_prev=True,
        )
    )
    assert verdict_down.decision is CoachDecision.DOWNGRADE


def test_spo2_below_80_caps_z2_and_35min():
    res = evaluate(_healthy_risk(spo2_lowest=78))
    assert res.priority is PriorityLevel.REDUCE
    assert "P2-SPO2" in res.triggered_rules

    verdict = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=D,
            sleep_hours=7.8,
            sleep_score=85,
            hrv_status="BALANCED",
            body_battery_morning=85,
            spo2_lowest=78,
        )
    )
    assert verdict.decision is CoachDecision.DOWNGRADE
    assert verdict.max_hr_zone == "Z2"
    assert verdict.max_duration_min == 35


def test_night_shift_today_caps_45min_and_sleep_defer():
    verdict = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=D,
            sleep_hours=7.5,
            sleep_score=80,
            hrv_status="BALANCED",
            body_battery_morning=75,
            is_night_shift_today=True,
        )
    )
    assert verdict.max_duration_min <= 45
    assert verdict.max_hr_zone == "Z4"
    assert any("Day 0" in r for r in verdict.reasons)

    assert NIGHT_SHIFT_DEADLINE_HOUR == 16
    assert should_defer(
        SLEEP_NONE,
        dt.datetime(2026, 12, 6, 14, 0),
        is_night_shift_prev=True,
    ) is True
    assert should_defer(
        SLEEP_NONE,
        dt.datetime(2026, 12, 6, 16, 30),
        is_night_shift_prev=True,
    ) is False
