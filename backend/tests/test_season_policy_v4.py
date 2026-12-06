"""四季 5 目标动态权重守恒与 12+1 周 / RAMP / Tier 1 单杠模板测试（P0 门禁）。"""

from __future__ import annotations

import datetime as dt

import pytest

from app.domain.indoor_cardio import (
    build_no_equipment_indoor_cardio,
    has_forbidden_cardio_equipment,
)
from app.domain.plan12w_templates import (
    _LOAD_FACTORS,
    _session_strength,
    build_macro_weeks,
    build_week_days_template,
)
from app.domain.plan_rules import ConflictType, check_plan
from app.domain.prescription import fallback_steps
from app.domain.season_policy import Season, build_season_policy
from app.domain.training_profile import DEFAULT_GOAL_WEIGHTS, TrainingProfile
from app.schemas.domain import TrainingSession, WeekPlanDay
from app.schemas.enums import Sport


def test_seasonal_goal_weights_sum_and_annual_conservation():
    seasons = [Season.WINTER, Season.SPRING, Season.SUMMER, Season.AUTUMN]
    policies = [build_season_policy(dt.date(2026, 1, 15), override=s) for s in seasons]
    for p in policies:
        assert pytest.approx(sum(p.goal_weights.values()), abs=1e-9) == 1.0
        assert p.goal_weights["flexibility"] == 0.18

    for key, expected_mean in DEFAULT_GOAL_WEIGHTS.items():
        actual_mean = sum(p.goal_weights[key] for p in policies) / 4.0
        assert pytest.approx(actual_mean, abs=1e-9) == expected_mean


def test_macro_weeks_12_plus_1_and_load_factors():
    monday = dt.date(2026, 12, 7)
    weeks = build_macro_weeks(monday)
    assert len(weeks) == 13
    assert weeks[11]["target_load_factor"] == 0.68
    assert weeks[11]["evaluation_due"] is True
    assert weeks[12]["phase"] == "transition"
    assert weeks[12]["target_load_factor"] == 0.50
    assert _LOAD_FACTORS[11] == 0.68
    assert _LOAD_FACTORS[12] == 0.50


def test_strength_focus_max_has_low_reps_long_rest_and_pullup_stage1():
    prof = TrainingProfile()
    assert prof.age == 40
    assert prof.sex == "male"
    assert prof.pullup_stage == 1
    assert prof.pullup_hang_sec == 25

    ts = _session_strength(dt.date(2026, 12, 7), "peak", prof, focus_max=True, load_factor=1.20)
    assert ts.strength
    main_lifts = [
        s
        for s in ts.strength
        if "死挂" not in s.exercise and "滑地" not in s.exercise and "抗旋" not in s.exercise
    ]
    assert all(s.reps <= 6 for s in main_lifts)
    assert all(s.rest_sec >= 120 for s in main_lifts)
    assert any("25s" in s.exercise or "死挂" in s.exercise for s in ts.strength)
    assert all("核心平板支撑/死虫交替" not in s.exercise for s in ts.strength)


def test_warmup_never_contains_static_stretch_and_cooldown_always_does():
    prof = TrainingProfile()
    monday = dt.date(2026, 12, 7)
    for phase in ("base", "build", "peak", "deload", "transition"):
        days = build_week_days_template(monday, phase=phase, sessions_target=5, profile=prof)
        sports = {d.session.sport for d in days if d.session is not None}
        assert Sport.STRENGTH in sports
        assert Sport.RUNNING in sports or Sport.INDOOR_CARDIO in sports
        assert any(
            (d.session and d.session.sport is Sport.MOBILITY) or (d.session and d.session.cooldown)
            for d in days
        )
        for d in days:
            if not d.session:
                continue
            for w in d.session.warmup:
                assert "静态拉伸" not in w["name"] and "静力拉伸" not in w["name"]
            assert d.session.cooldown

    # fallback_steps 也严格遵守 RAMP 热身禁静拉 + 冷身含拉伸
    w_steps, _, c_steps = fallback_steps(
        TrainingSession(
            id="s1",
            date=monday,
            sport=Sport.RUNNING,
            name="跑步",
            target_hr_zone="Z2",
            duration_min=45,
        )
    )
    assert all("静力拉伸" not in s["name"] and "静态拉伸" not in s["name"] for s in w_steps)
    assert any("拉伸" in s["name"] for s in c_steps)


def test_indoor_cardio_five_modes_have_no_forbidden_equipment():
    prof = TrainingProfile()
    d = dt.date(2026, 12, 7)
    for kw in [
        dict(duration_min=30, easy_only=True, target_zone="Z2"),
        dict(duration_min=42, target_zone="Z2"),
        dict(duration_min=45, target_zone="Z3", mode_hint="fartlek_esd"),
        dict(duration_min=45, target_zone="Z4", mode_hint="hiit_esd"),
        dict(duration_min=52, target_zone="Z2", mode_hint="long_indoor"),
    ]:
        ts = build_no_equipment_indoor_cardio(d, profile=prof, **kw)
        assert not has_forbidden_cardio_equipment(ts)


def test_plan_rules_hiee_frequency_cap_and_progression():
    mon = dt.date(2026, 12, 7)
    days = [
        WeekPlanDay(
            date=mon + dt.timedelta(days=i),
            weekday=i,
            session=(
                TrainingSession(
                    id=f"s-{i}",
                    date=mon + dt.timedelta(days=i),
                    sport=Sport.RUNNING,
                    name=f"Z4 间歇 {i}",
                    target_hr_zone="Z4",
                    duration_min=45,
                )
                if i in (0, 2, 4)
                else None
            ),
        )
        for i in range(7)
    ]
    conflicts = check_plan(days, prev_week_run_min=100)
    assert any(c.type is ConflictType.HIEE_FREQ_CAP and c.hard_block for c in conflicts)
    assert any(c.type is ConflictType.WEEKLY_PROGRESSION_CAP for c in conflicts)
