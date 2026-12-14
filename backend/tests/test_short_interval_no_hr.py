"""Commit 1 门禁单测：<90s/>100% MAS 禁用 HR 控强、allow_pace、周期化引擎与 CR-01~CR-09。"""

from __future__ import annotations

import datetime as dt

from app.domain.indoor_cardio import build_no_equipment_indoor_cardio
from app.domain.plan12w_templates import build_macro_weeks, build_week_days_template
from app.domain.plan_rules import ConflictSeverity, ConflictType, check_plan
from app.domain.prescription import to_garmin_workout
from app.domain.training_profile import TrainingProfile
from app.schemas.domain import StrengthSet, TrainingSession, WeekPlanDay
from app.schemas.enums import Sport
from sse.periodization import (
    MacrocycleType,
    MesocycleWave,
    PeriodizationPhase,
    StrengthPhase,
    audit_concurrent_plan,
    build_macrocycle_plan,
    build_marathon_3w_taper,
    build_strength_periodization_plan,
    check_weekly_volume_spike,
    mesocycle_wave_factors,
    plan_spst_nonlinear_week,
)
from sse.schemas import PrimaryGoal, TrainingLevel


def _walk_steps(steps: list[dict]) -> list[dict]:
    flat: list[dict] = []
    for st in steps:
        if isinstance(st, dict) and isinstance(st.get("steps"), list):
            flat.extend(_walk_steps(st["steps"]))
        elif isinstance(st, dict) and isinstance(st.get("workoutSteps"), list):
            flat.extend(_walk_steps(st["workoutSteps"]))
        elif isinstance(st, dict):
            flat.append(st)
    return flat


def test_short_intervals_never_use_hr_zone_across_generators() -> None:
    prof = TrainingProfile()
    d = dt.date(2026, 12, 7)

    # 1. indoor_cardio 全模态
    for mode in ("fartlek_esd", "hiit_esd", "long_indoor", None):
        ts = build_no_equipment_indoor_cardio(
            d, duration_min=45, profile=prof,
            target_zone="Z3" if mode == "fartlek_esd" else "Z2", mode_hint=mode,
        )
        for step in _walk_steps([*ts.warmup, *ts.main, *ts.cooldown]):
            if (
                float(step.get("duration_sec") or 0) < 90.0
                or float(step.get("pct_mas") or 0) > 100.0
            ):
                assert step.get("hr_zone") is None
                assert step.get("hr_low") is None
                assert step.get("hr_high") is None
        w = to_garmin_workout(ts)
        for g_step in _walk_steps(w["workoutSegments"][0]["workoutSteps"]):
            if (
                g_step.get("endCondition", {}).get("conditionTypeKey") == "time"
                and float(g_step.get("endConditionValue") or 0) < 90.0
            ):
                assert g_step["targetType"]["workoutTargetTypeKey"] != "heart.rate.zone"

    # 2. plan12w_templates 含 Strides 与基础期 60s 法特莱克
    for ph in ("base", "build", "peak"):
        days = build_week_days_template(d, phase=ph, sessions_target=5, profile=prof)
        for day in days:
            if day.session is None:
                continue
            steps_all = [*day.session.warmup, *day.session.main, *day.session.cooldown]
            for step in _walk_steps(steps_all):
                if float(step.get("duration_sec") or 0) < 90.0:
                    assert step.get("hr_zone") is None
                    assert step.get("hr_low") is None
            garmin = to_garmin_workout(day.session)
            for g_step in _walk_steps(garmin["workoutSegments"][0]["workoutSteps"]):
                if (
                    g_step.get("endCondition", {}).get("conditionTypeKey") == "time"
                    and float(g_step.get("endConditionValue") or 0) < 90.0
                ):
                    assert g_step["targetType"]["workoutTargetTypeKey"] != "heart.rate.zone"


def test_prescription_strips_hr_on_short_or_supramaximal_and_allows_pace() -> None:
    d = dt.date(2026, 12, 8)
    ts = TrainingSession(
        id="short-hiit-test",
        date=d,
        sport=Sport.RUNNING,
        name="超最大短间歇与阈值主段",
        duration_min=40,
        main=[
            # <90s 且故意传入 hr_zone=4，prescription 必须剥离 HR 改用 pace.zone
            {
                "kind": "interval",
                "name": "30s @110% MAS",
                "duration_sec": 30,
                "hr_zone": 4,
                "pace_low": 4.2,
                "pace_high": 4.6,
                "pct_mas": 110.0,
            },
            # >=90s 且 >100% MAS 也禁用 HR
            {
                "kind": "interval",
                "name": "120s @105% MAS",
                "duration_sec": 120,
                "hr_zone": 5,
                "pct_mas": 105.0,
            },
            # 非重复主项配速区间（测试 allow_pace=True）
            {
                "kind": "main",
                "name": "20min 阈值配速跑",
                "duration_sec": 1200,
                "pace_low": 3.55,
                "pace_high": 3.75,
            },
            # CSS 偏移配速转换支持
            {
                "kind": "main",
                "name": "400m 游泳 CSS 基准巡航",
                "duration_sec": 420,
                "css_sec_per_100m": 100.0,
                "css_offset_sec_per_100m": 0.0,
            },
        ],
    )
    w = to_garmin_workout(ts)
    steps = w["workoutSegments"][0]["workoutSteps"]
    assert steps[0]["targetType"]["workoutTargetTypeKey"] == "pace.zone"
    assert steps[0]["targetValueOne"] == 4.2 and steps[0]["targetValueTwo"] == 4.6
    assert steps[1]["targetType"]["workoutTargetTypeKey"] == "no.target"
    assert steps[2]["targetType"]["workoutTargetTypeKey"] == "pace.zone"
    assert steps[2]["targetValueOne"] == 3.55 and steps[2]["targetValueTwo"] == 3.75
    assert steps[3]["targetType"]["workoutTargetTypeKey"] == "pace.zone"


def test_periodization_upgrades_waves_taper_strength_and_cr_cliff() -> None:
    mono = build_macrocycle_plan(
        16, macrocycle_type=MacrocycleType.MONO, wave=MesocycleWave.STEP_3_1
    )
    tri = build_macrocycle_plan(
        24, macrocycle_type=MacrocycleType.TRI, wave=MesocycleWave.STEP_2_1
    )
    assert len(mono) == 16 and mono[-1].phase in (
        PeriodizationPhase.COMPETITIVE_TAPER, PeriodizationPhase.TRANSITION
    )
    assert len({w.cycle_index for w in tri}) == 3
    assert mesocycle_wave_factors(MesocycleWave.FLAT_2_1, 3) == [1.0, 1.0, 0.65]
    assert len(plan_spst_nonlinear_week(5)) == 5

    taper = build_marathon_3w_taper(taper_days=21, include_plews_primer=True)
    assert taper.last_key_workout_days_before == 10
    assert taper.dress_rehearsal_days_before == 4
    assert taper.plews_primer_days_before == 2
    assert "102% CP" in (taper.plews_primer_protocol or "")

    str_plan = build_strength_periodization_plan(
        TrainingLevel.INTERMEDIATE, goal=PrimaryGoal.STRENGTH_MAX, target_race_days_away=5
    )
    assert [s.phase for s in str_plan] == [
        StrengthPhase.AA,
        StrengthPhase.HYPERTROPHY,
        StrengthPhase.MXS,
        StrengthPhase.POWER_ME,
        StrengthPhase.MAINTENANCE,
        StrengthPhase.CESSATION,
    ]

    spike_pct, is_cliff = check_weekly_volume_spike(100.0, 135.0)
    assert spike_pct == 35.0 and is_cliff is True

    cr = audit_concurrent_plan(
        primary_goal=PrimaryGoal.HYPERTROPHY,
        strength_before_hard_endurance_hours=12.0,
        has_running_hiit_within_24h_before_strength=True,
        post_strength_cwi_minutes=3.0,
        prev_week_load=100.0,
        curr_week_load=140.0,
    )
    assert len(cr.hard_blocks) >= 4
    assert any("CR-03" in b for b in cr.hard_blocks)

    mon = dt.date(2026, 12, 7)
    macro = build_macro_weeks(mon)
    assert macro[0]["sse_phase"] == PeriodizationPhase.PREPARATORY_GPP.value

    # 验证 >30% 增幅悬崖（BLOCK）与 CR-03 S->E（WARN）进入 check_plan
    days = [
        WeekPlanDay(
            date=mon, weekday=0,
            session=TrainingSession(
                id="s1", date=mon, sport=Sport.STRENGTH, name="下肢力量", duration_min=45,
                strength=[StrengthSet(exercise="深蹲", sets=3, reps=8, load_kg=12.0, rest_sec=120)],
            ),
        ),
        WeekPlanDay(
            date=mon + dt.timedelta(days=1), weekday=1,
            session=TrainingSession(
                id="r1", date=mon + dt.timedelta(days=1), sport=Sport.RUNNING,
                name="Z5 间歇跑", target_hr_zone="Z5", duration_min=45,
            ),
        ),
        WeekPlanDay(
            date=mon + dt.timedelta(days=3), weekday=3,
            session=TrainingSession(
                id="r2", date=mon + dt.timedelta(days=3), sport=Sport.RUNNING,
                name="轻松跑", target_hr_zone="Z2", duration_min=95,
            ),
        ),
    ]
    conflicts = check_plan(days, prev_week_run_min=100)
    assert any(
        c.type is ConflictType.CONCURRENCY_INTERFERENCE and c.severity is ConflictSeverity.WARN
        for c in conflicts
    )
    assert any(
        c.type is ConflictType.WEEKLY_PROGRESSION_CAP and c.severity is ConflictSeverity.BLOCK
        for c in conflicts
    )


def test_short_distance_sprint_without_duration_strips_hr_target() -> None:
    """仅设置短冲距离（如 200m）无 duration_sec 时，同样剥离心率目标。"""
    ts = TrainingSession(
        id="run-short-dist",
        date=dt.date(2026, 12, 14),
        sport=Sport.RUNNING,
        name="200m 短冲",
        duration_min=20,
        main=[{"repeat": 4, "steps": [
            {"kind": "interval", "name": "200m 冲刺", "distance_m": 200, "hr_zone": 4},
            {"kind": "recovery", "name": "60s 站休", "duration_sec": 60, "hr_zone": 1},
        ]}],
    )
    workout = to_garmin_workout(ts)
    rep = workout["workoutSegments"][0]["workoutSteps"][0]
    sprint_step = rep["workoutSteps"][0]
    assert sprint_step["endCondition"]["conditionTypeKey"] == "distance"
    assert sprint_step["endConditionValue"] == 200.0
    assert sprint_step["targetType"]["workoutTargetTypeKey"] == "no.target"
    assert "zoneNumber" not in sprint_step


def test_pure_strength_without_duration_min_estimates_nonzero_duration() -> None:
    """纯 session.strength 且 duration_min=None 时，估算总时长 > 0。"""
    from app.domain.prescription import estimate_duration_sec

    ts = TrainingSession(
        id="str-est-dur",
        date=dt.date(2026, 12, 14),
        sport=Sport.STRENGTH,
        name="纯力量时长估算",
        duration_min=None,
        warmup=[{"name": "RAMP 热身", "duration_sec": 120}],
        strength=[
            StrengthSet(exercise="双哑铃地板卧推", sets=4, reps=10, load_kg=4.0, rest_sec=90),
            StrengthSet(exercise="基础侧桥支撑（每侧 20s 等长）", sets=2, reps=20, rest_sec=60),
        ],
        cooldown=[{"name": "拉伸", "duration_sec": 180}],
    )
    est = estimate_duration_sec(ts)
    assert est > 300
    assert to_garmin_workout(ts)["estimatedDurationInSecs"] == est
