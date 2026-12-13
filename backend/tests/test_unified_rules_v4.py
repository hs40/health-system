"""v4.0 统一风控与教练决策规则单元测试。"""

from __future__ import annotations

import datetime as dt

from app.domain import rule_registry as rr
from app.domain.daily_adjustment import CoachDecision, CoachRuleInput, evaluate_daily_adjustment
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


def test_rule_version_is_v1_3_0_across_risk_and_coach():
    assert rr.RISK_RULE_VERSION == "1.3.0"
    assert rr.RULE_VERSION == "1.3.0"
    res = evaluate(_healthy_risk())
    assert res.rule_version == "1.3.0"
    assert res.priority is PriorityLevel.PROGRESS


def test_p1_monotony_streak_and_p2_hrv_parity_between_risk_and_coach():
    """验证 P1-MONOTONY-STREAK 与 P2-HRV 在 risk.evaluate 与 daily_adjustment 中 100% 同口径。"""
    risk_mono = evaluate(
        _healthy_risk(monotony_7d=2.1, training_streak_days=2)
    )
    coach_mono = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=D,
            acwr=1.0,
            hrv_status="BALANCED",
            sleep_score=80,
            body_battery_morning=80,
            monotony_7d=2.1,
            training_streak_days=2,
        )
    )
    assert risk_mono.priority is PriorityLevel.REST
    assert "P1-MONOTONY-STREAK" in risk_mono.triggered_rules
    assert coach_mono.decision is CoachDecision.REST

    risk_hrv = evaluate(
        _healthy_risk(
            hrv_status="UNBALANCED",
            hrv_last_night_avg=58.0,
            hrv_baseline=60.0,
            hrv_baseline_std=5.0,
            hrv_baseline_mature=True,
        )
    )
    coach_hrv = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=D,
            acwr=1.0,
            hrv_status="UNBALANCED",
            hrv_last_night_avg=58.0,
            hrv_baseline_mean=60.0,
            hrv_baseline_std=5.0,
            hrv_baseline_mature=True,
            sleep_score=80,
            body_battery_morning=80,
        )
    )
    assert risk_hrv.priority is PriorityLevel.REDUCE
    assert coach_hrv.decision is CoachDecision.DOWNGRADE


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


def test_spo2_below_80_only_gentle_alert_no_p2_or_downgrade():
    """v4.2：去除风控中的夜间低血氧红线（仅保留温和展示提示，不触发 P2 或降级）。"""
    res = evaluate(_healthy_risk(spo2_lowest=78))
    assert "P2-SPO2" not in res.triggered_rules
    assert res.priority is PriorityLevel.PROGRESS
    assert "spo2_below_80" in res.evidence.get("gentle_alert_flags", [])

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
    assert verdict.decision is not CoachDecision.DOWNGRADE


def test_hrv_downgrade_uses_personal_1_0_sigma_with_fallback():
    """v4.2：HRV 降级阈值改为 1.0 × 个人 28 天标准差（下限 3ms，未成熟回退 5ms）。"""
    # 1) 成熟基线 std=8.0 -> 阈值=8.0ms：降 6.0ms 不触发，降 9.0ms 触发
    ok_res = evaluate(
        _healthy_risk(hrv_baseline=70.0, hrv_baseline_std=8.0, hrv_last_night_avg=64.0)
    )
    assert "P2-HRV" not in ok_res.triggered_rules
    low_res = evaluate(
        _healthy_risk(hrv_baseline=70.0, hrv_baseline_std=8.0, hrv_last_night_avg=61.0)
    )
    assert "P2-HRV" in low_res.triggered_rules

    # 2) 标准差过小（1.5）受下限 3.0ms 保护
    floor_ok = evaluate(
        _healthy_risk(hrv_baseline=70.0, hrv_baseline_std=1.5, hrv_last_night_avg=68.0)
    )
    assert "P2-HRV" not in floor_ok.triggered_rules
    floor_low = evaluate(
        _healthy_risk(hrv_baseline=70.0, hrv_baseline_std=1.5, hrv_last_night_avg=66.5)
    )
    assert "P2-HRV" in floor_low.triggered_rules

    # 3) 未成熟基线回退 5.0ms
    imm_ok = evaluate(
        _healthy_risk(
            hrv_baseline=70.0,
            hrv_baseline_std=8.0,
            hrv_baseline_mature=False,
            hrv_last_night_avg=66.0,
        )
    )
    assert "P2-HRV" not in imm_ok.triggered_rules
    imm_low = evaluate(
        _healthy_risk(
            hrv_baseline=70.0,
            hrv_baseline_std=8.0,
            hrv_baseline_mature=False,
            hrv_last_night_avg=64.5,
        )
    )
    assert "P2-HRV" in imm_low.triggered_rules


def test_monotony_and_streak_inserts_rest_day():
    """v4.2：单一性 >= 1.8 且连续训练 >= 3 天 → 主动插休，防交感亢奋失眠。"""
    verdict_rest = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=D,
            sleep_hours=7.5,
            sleep_score=80,
            hrv_status="BALANCED",
            body_battery_morning=80,
            monotony_7d=1.85,
            training_streak_days=3,
        )
    )
    assert verdict_rest.decision is CoachDecision.REST
    assert any("Monotony" in r for r in verdict_rest.reasons)

    verdict_ok = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=D,
            sleep_hours=7.5,
            sleep_score=80,
            hrv_status="BALANCED",
            body_battery_morning=80,
            monotony_7d=1.85,
            training_streak_days=2,
        )
    )
    assert verdict_ok.decision is not CoachDecision.REST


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
