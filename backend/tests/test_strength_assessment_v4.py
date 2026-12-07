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


def test_effective_e1rm_load_and_iwvl_isolation():
    """总负重统一口径：Garmin 实录值即动作总重，不自动翻倍；深蹲叠算自重因子；自重/新品正确分类。"""
    from app.domain.strength.exercises import compute_iwvl, effective_e1rm_load, entry

    def _total(key: str, raw: float, bw: float = 65.0) -> float:
        ext, inc_bw, bw_f = effective_e1rm_load(key, raw, body_weight_kg=bw)
        assert ext is not None
        return round(ext + (bw * bw_f if inc_bw else 0.0), 2)

    # 1) Garmin 实录总重直接采用（含双哑铃已加总与杠铃总重，不重复 ×2）
    assert _total("BENCH_PRESS/DUMBBELL_FLOOR_PRESS", 8.0) == 8.0
    assert _total("DEADLIFT/ROMANIAN_DEADLIFT", 4.0) == 4.0
    assert _total("ROW/DUMBBELL_ROW", 8.0) == 8.0
    assert _total("SHOULDER_PRESS/OVERHEAD_DUMBBELL_PRESS", 6.5) == 6.5

    # 2) 负重深蹲（4kg 单只）= 4kg 外部 + 0.7×65kg 自重 = 49.5kg
    assert _total("SQUAT/WEIGHTED_SQUAT", 4.0) == 49.5
    assert _total("SQUAT/GOBLET_SQUAT", 8.0) == 53.5

    # 3) 显式指定自定义 e1rm_weight_multiplier=2.0 的条目仍支持倍乘（向后兼容）
    assert effective_e1rm_load({"mode": "machine", "e1rm_weight_multiplier": 2.0}, 4.0, 65.0) == (
        8.0,
        False,
        0.0,
    )

    # 4) SQUAT/SQUAT 改回自重深蹲：无负重（volume=0）仍正常计入自重 IWVL（非 0）
    sq_val, sq_detail = compute_iwvl(
        [{"category": "SQUAT", "subCategory": "SQUAT", "volume": 0, "reps": 48, "sets": 4}],
        70.0,
    )
    assert sq_val > 0
    assert sq_detail["counted_sets"] == 4

    # 5) 2026-12-07 新动作分类校验
    assert entry("PUSH_UP/INCLINE_PUSH_UP")["tier"] == "counted"
    assert entry("PUSH_UP/INCLINE_PUSH_UP")["bw_factor"] == 0.45
    assert entry("TRICEPS_EXTENSION/RECLINING_TRICEPS_PRESS")["tier"] == "counted"
    assert entry("TRICEPS_EXTENSION/RECLINING_TRICEPS_PRESS")["mode"] == "machine"
    assert entry("CARDIO/CARDIO_CORE_CRAWL")["tier"] == "excluded"
    assert entry("SQUAT/OVERHEAD_SQUAT")["tier"] == "excluded"

    # 6) IWVL 负荷口径直接按 Garmin 原始 volume 计
    iwvl_val, iwvl_detail = compute_iwvl(
        [
            {
                "category": "BENCH_PRESS",
                "subCategory": "DUMBBELL_FLOOR_PRESS",
                "volume": 80000.0,
                "reps": 10,
                "sets": 1,
            }
        ],
        65.0,
    )
    assert iwvl_val > 0
    assert iwvl_detail["tonnage"] == 80.0
