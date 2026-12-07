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
    """v4.2：双哑铃×2（含大重量防翻倍护栏）+ 负重深蹲自重因子，且不污染 IWVL。"""
    from app.domain.strength.exercises import compute_iwvl, effective_e1rm_load

    def _total(key: str, raw: float, bw: float = 65.0) -> float:
        ext, inc_bw, bw_f = effective_e1rm_load(key, raw, body_weight_kg=bw)
        assert ext is not None
        return round(ext + (bw * bw_f if inc_bw else 0.0), 2)

    # 1) 双哑铃（<= 9.5kg）乘以 2
    assert _total("BENCH_PRESS/DUMBBELL_FLOOR_PRESS", 8.0) == 16.0
    assert _total("DEADLIFT/ROMANIAN_DEADLIFT", 4.0) == 8.0

    # 2) 已超过单只哑铃上限（> 9.5kg）的总重量记录不再翻倍
    assert _total("DEADLIFT/ROMANIAN_DEADLIFT", 13.0) == 13.0
    assert _total("SQUAT/WEIGHTED_SQUAT", 20.0) == 65.5

    # 3) 单只哑铃 / 高脚杯深蹲保持 1.0 倍
    assert _total("ROW/DUMBBELL_ROW", 8.0) == 8.0
    assert _total("SQUAT/GOBLET_SQUAT", 8.0) == 53.5

    # 4) 负重深蹲（4kg 单只）= 8kg 外部 + 0.7×65kg 自重 = 53.5kg
    assert _total("SQUAT/WEIGHTED_SQUAT", 4.0) == 53.5

    # 5) IWVL 负荷口径完全不变（仍直接按 Garmin 原始 volume 计，不被双哑铃倍率改变）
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
