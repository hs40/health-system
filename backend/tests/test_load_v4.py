"""v4.0 训练负荷引擎单元测试（HRSS / 逐秒 TRIMP / IWVL / 跑力模态隔离）。"""

from __future__ import annotations

import datetime as dt

from app.domain.load import METHOD_MIXED, compute_day
from app.domain.load.running_metrics import analyze_running_dynamics
from app.domain.load.sports import running as run_mod
from app.domain.load.standardize import DEFAULT_REFERENCE
from app.domain.strength import exercises

D = dt.date(2026, 12, 6)


def test_second_level_trimp_exceeds_summary_for_interval_run():
    """同均心率下，高强度间歇跑的逐秒指数 TRIMP 显著高于均心率整段均值。"""
    records = []
    # 前 1800s 115bpm，后 1800s 171bpm -> 均值 143bpm
    for t in range(3600):
        hr = 115 if t < 1800 else 171
        records.append({"t": t, "hr": hr, "speed": 3.0, "distance": float(t * 3)})

    res = run_mod.compute_hrss_rtss(
        records,
        max_hr=180,
        rest_hr=52,
        lthr_bpm=162,
        sport="running",
        duration_sec=3600,
        avg_hr=143,
    )
    summary_trimp = run_mod.trimp(60.0, (143 - 52) / (180 - 52))
    assert res["data_quality"] == "per_second"
    assert res["trimp_sec"] is not None
    assert res["trimp_sec"] > summary_trimp


def test_hrss_60min_at_lthr_equals_100():
    """60 min @ LTHR 物理锚点严格等于 100.0 HRSS，与 DEFAULT_REFERENCE 对齐。"""
    assert DEFAULT_REFERENCE == 100.0
    assert METHOD_MIXED == "mixed_hrss_iwvl_v3"
    act = {
        "activityId": "r-lt",
        "activityType": {"typeKey": "running"},
        "duration": 3600,
        "averageHR": 162,
    }
    raw = run_mod.compute(act, max_hr=180, rest_hr=52, lthr_bpm=162)
    assert raw.value == 100.0


def test_running_dynamics_modality_isolation():
    """室内有氧 / 力量绝不进入跑步动力学与 EF 计算（返回 None）。"""
    records = [
        {
            "t": t,
            "hr": 140 if t < 1500 else 148,
            "speed": 3.0,
            "cadence": 88,
            "distance": float(t * 3),
        }
        for t in range(3000)
    ]
    assert analyze_running_dynamics(records, sport="indoor_cardio") is None
    assert analyze_running_dynamics(records, sport="strength_training") is None

    dyn = analyze_running_dynamics(records, sport="running", body_weight_kg=70.0)
    assert dyn is not None
    assert dyn["ef"] > 0
    assert dyn["cadence_avg"] == 176.0  # 单脚 88 -> 双脚 176 spm


def test_iwvl_rewards_high_relative_intensity_over_light_volume():
    """同吨位 300kg 下，85% 1RM RIR 1 的 IWVL 显著高于 50% 1RM RIR 4。"""
    heavy_sets = [
        {
            "category": "BENCH_PRESS",
            "subCategory": "DUMBBELL_FLOOR_PRESS",
            "sets": 3,
            "reps": 10,
            "volume": 300_000,
            "duration": 120_000,
            "rir": 1.0,
        }
    ]
    light_sets = [
        {
            "category": "BENCH_PRESS",
            "subCategory": "DUMBBELL_FLOOR_PRESS",
            "sets": 3,
            "reps": 20,
            "volume": 300_000,
            "duration": 120_000,
            "rir": 4.0,
        }
    ]
    e1rm_map = {
        "BENCH_PRESS/DUMBBELL_FLOOR_PRESS": 35.3
    }  # heavy: 300/10=30kg (~85% 1RM); light: 300/20=15kg (~42%)
    iwvl_heavy, detail_heavy = exercises.compute_iwvl(heavy_sets, 70.0, e1rm_map=e1rm_map)
    iwvl_light, detail_light = exercises.compute_iwvl(light_sets, 70.0, e1rm_map=e1rm_map)
    assert detail_heavy["tonnage"] == detail_light["tonnage"] == 300.0
    assert iwvl_heavy > iwvl_light
    assert detail_heavy["effective_hard_sets"], "高强度有效组应计入 17 肌群有效硬组数"

    daily = compute_day(
        [
            {
                "activityId": "s-h",
                "activityType": {"typeKey": "strength_training"},
                "summarizedExerciseSets": heavy_sets,
            }
        ],
        D,
        body_weight_kg=70.0,
        e1rm_map=e1rm_map,
    )
    assert daily.total > 0
