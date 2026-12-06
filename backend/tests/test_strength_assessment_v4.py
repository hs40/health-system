"""v4.0 力量评估、全ometric 缩放、不对称红线、Rhea 效应量与哑铃/引体进阶单元测试。"""

from __future__ import annotations

from app.domain.equipment import next_pullup_stage, rep_ladder_step
from app.domain.strength.assessment import (
    allometric_strength,
    check_bilateral_asymmetry,
    cohen_rhea_es,
    estimate_e1rm,
    evaluate_field_benchmarks,
    evaluate_muscular_endurance_pool,
)


def test_e1rm_compound_and_high_rep_gate():
    val, err = estimate_e1rm(16.0, 8, rir=2.0, is_compound=True)
    assert err is None
    assert val is not None and val > 16.0

    # r_eff = 10 + 2 = 12 > 10 -> 拒算
    high_val, high_err = estimate_e1rm(8.0, 10, rir=2.0, is_compound=True)
    assert high_val is None
    assert high_err == "reps_too_high_for_e1rm"

    # 非复合单关节动作 -> 拒算
    iso_val, iso_err = estimate_e1rm(10.0, 8, is_compound=False)
    assert iso_val is None
    assert iso_err == "isolation_excluded"


def test_allometric_and_bilateral_asymmetry():
    score = allometric_strength(100.0, 70.0)
    assert score is not None
    assert abs(score - (100.0 / (70.0**0.67))) < 0.01

    ok = check_bilateral_asymmetry(100.0, 95.0)
    assert ok["warning"] is False
    assert ok["level"] == "normal"

    warn = check_bilateral_asymmetry(100.0, 88.0)
    assert warn["warning"] is True
    assert warn["level"] == "warning"

    high = check_bilateral_asymmetry(100.0, 80.0)
    assert high["warning"] is True
    assert high["level"] == "high"


def test_endurance_pool_rhea_es_and_field_benchmarks():
    pool = evaluate_muscular_endurance_pool(
        {"pushups_reps": 26, "plank_sec": 95, "dead_hang_sec": 45, "wall_sit_sec": 80},
        age=40,
        sex="male",
    )
    assert pool["measured_count"] == 4
    assert pool["items"]["pushups_reps"]["grade"] == "good"
    assert pool["items"]["dead_hang_sec"]["grade"] == "good"

    es = cohen_rhea_es(40.0, 44.5, 4.0)
    assert es["magnitude"] == "moderate"
    assert es["direction"] == "improved"

    eval_bm = evaluate_field_benchmarks(
        {
            "cooper_12min_m": 2550,
            "lthr_bpm": 164,
            "pullup_stage": 1,
            "dead_hang_sec": 42,
            "sit_and_reach_cm": 6.0,
            "ankle_dorsiflexion_cm": 11.0,
        },
        age=40,
        sex="male",
        body_weight_kg=70.0,
    )
    assert eval_bm["aerobic"]["vo2max_field"] is not None
    assert eval_bm["flexibility"]["sit_and_reach_cm"]["grade"] == "good"


def test_pullup_4stage_and_dumbbell_rep_ladder():
    st1 = next_pullup_stage(1, hang_sec=42)
    assert st1["promote"] is True
    assert st1["next_stage"] == 2

    st2 = next_pullup_stage(2, neg_eccentric_sec=5.0)
    assert st2["promote"] is False
    assert st2["next_stage"] == 2

    step_up = rep_ladder_step(12, 5.5, (2.5, 3.0, 4.0, 5.5, 6.5, 7.0, 8.0, 9.5))
    assert step_up["action"] == "increase_weight"
    assert step_up["target_load_kg"] == 6.5
    assert step_up["target_reps"] == 8
