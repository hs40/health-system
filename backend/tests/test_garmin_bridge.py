"""Commit 3 门禁单测：6 大静态词库哈希校验、双向 Garmin 映射与原生 RepeatGroupDTO。"""

from __future__ import annotations

import datetime as dt
import json

from app.domain.prescription import to_garmin_workout
from app.domain.strength.garmin_bridge import (
    GarminExerciseMapping,
    bridge_coverage_report,
    is_valid_garmin_key,
    map_exercise,
)
from app.schemas.domain import StrengthSet, TrainingSession
from app.schemas.enums import Sport
from sse._catalog_loader import load_catalog as load_core_catalog
from sse._catalog_loader import verify_catalog_sha256 as verify_core_sha256
from sse_specialized._catalog_loader import load_catalog as load_spec_catalog
from sse_specialized._catalog_loader import verify_catalog_sha256 as verify_spec_sha256


def test_static_catalogs_counts_and_sha256_integrity() -> None:
    core80 = load_core_catalog("core_exercises_80.json")
    assert len(core80["exercises"]) >= 84
    assert verify_core_sha256("core_exercises_80.json")

    vdot = load_spec_catalog("vdot_tables.json")
    assert vdot["rows"]["30"]["marathon_str"] == "4:49:17"
    assert len(vdot["rows"]) == 66  # VDOT 20..85
    assert verify_spec_sha256("vdot_tables.json")

    treadmill = load_spec_catalog("treadmill_grade_table_7_1.json")
    assert len(treadmill["rows"]) == 13
    assert verify_spec_sha256("treadmill_grade_table_7_1.json")

    unified = load_spec_catalog("strength_exercises_unified.json")
    assert len(unified["exercises"]) >= 300
    assert verify_spec_sha256("strength_exercises_unified.json")

    yayog = load_spec_catalog("yayog_133_exercises.json")
    assert yayog["ladder_count"] == 9 and len(yayog["nodes"]) >= 133
    assert verify_spec_sha256("yayog_133_exercises.json")

    stretches = load_spec_catalog("walker_135_stretches.json")
    assert len(stretches["stretches"]) == 135
    assert verify_spec_sha256("walker_135_stretches.json")

    inj_sp = load_spec_catalog("walker_37_injuries_sports.json")
    assert len(inj_sp["injuries"]) == 37 and len(inj_sp["sports"]) == 37
    assert verify_spec_sha256("walker_37_injuries_sports.json")

    starrett = load_spec_catalog("starrett_14_areas_18_pains.json")
    assert len(starrett["areas"]) == 14 and len(starrett["pains"]) == 18
    assert starrett["movements_count"] == 26
    assert verify_spec_sha256("starrett_14_areas_18_pains.json")


def test_garmin_bridge_exhaustively_validates_all_4_catalogs() -> None:
    report = bridge_coverage_report()
    overall = report["overall"]
    assert overall["total"] >= 680
    assert overall["invalid_keys"] == 0
    assert overall["exact"] > 400
    assert overall["has_watch_animation"] > 300
    for cat_stats in report["catalogs"].values():
        assert cat_stats["invalid_keys"] == 0

    # 优先选择带 Venu 3 官方动画的 has_detail=True 动作
    goblet = map_exercise("高脚杯深蹲")
    assert isinstance(goblet, GarminExerciseMapping)
    assert goblet.garmin_category == "SQUAT"
    assert goblet.garmin_exercise_name == "GOBLET_SQUAT"
    assert goblet.has_watch_animation is True
    assert goblet.match_level == "exact"

    # 无法精确匹配时安全降级为合法 category-only（严禁编造 exerciseName）
    fb = map_exercise("完全不存在的自定义奇怪动作名称XYZ", pattern_8="hip_dominant")
    assert fb.garmin_category == "DEADLIFT"
    assert fb.garmin_exercise_name == ""
    assert fb.match_level == "category_fallback"
    assert is_valid_garmin_key(fb.garmin_category, fb.garmin_exercise_name)

    # 输出覆盖率日志供测试日志可见
    print("Garmin Bridge Coverage:", json.dumps(overall, ensure_ascii=False))


def test_prescription_strength_builds_native_garmin_repeat_group_dto() -> None:
    d = dt.date(2026, 12, 10)
    ts = TrainingSession(
        id="str-native-1",
        date=d,
        sport=Sport.STRENGTH,
        name="高脚杯深蹲与单臂划船",
        duration_min=45,
        warmup=[{"name": "RAMP 动态激活", "duration_sec": 300}],
        strength=[
            StrengthSet(exercise="高脚杯深蹲", sets=4, reps=10, load_kg=10.0, rest_sec=90),
            StrengthSet(exercise="单臂哑铃划船", sets=3, reps=12, load_kg=8.0, rest_sec=75),
            StrengthSet(
                exercise="未知测试自重辅助动作", sets=2, reps=15, load_kg=None, rest_sec=45
            ),
        ],
        cooldown=[{"name": "静力拉伸", "duration_sec": 300}],
    )
    workout = to_garmin_workout(ts)
    steps = workout["workoutSegments"][0]["workoutSteps"]
    # warmup + 3 repeat groups + cooldown = 5 steps
    assert len(steps) == 5
    rg1 = steps[1]
    assert rg1["type"] == "RepeatGroupDTO"
    assert rg1["numberOfIterations"] == 4
    assert "10kg" in rg1["description"]
    ex1, rest1 = rg1["workoutSteps"]
    assert ex1["endCondition"]["conditionTypeKey"] == "reps"
    assert ex1["endConditionValue"] == 10.0
    assert ex1["category"] == "SQUAT"
    assert ex1["exerciseName"] == "GOBLET_SQUAT"
    assert ex1["weightValue"] == 10.0
    assert ex1["weightUnit"] == {"unitId": 8, "unitKey": "kilogram", "factor": 1000.0}
    assert rest1["stepType"]["stepTypeKey"] == "rest"
    assert rest1["endConditionValue"] == 90.0

    # category_fallback 也必须产出合法 category 且省略空 exerciseName（不传 ""）
    rg3 = steps[3]
    ex3 = rg3["workoutSteps"][0]
    assert "exerciseName" not in ex3
    assert is_valid_garmin_key(ex3["category"], ex3.get("exerciseName") or "")
    assert "weightValue" not in ex3

    # 校验所有 top-level 与 nested stepOrder 严格递增唯一
    seen_orders: list[int] = []
    for st in steps:
        seen_orders.append(st["stepOrder"])
        for ch in st.get("workoutSteps") or []:
            seen_orders.append(ch["stepOrder"])
    assert len(seen_orders) == len(set(seen_orders))
    assert seen_orders == sorted(seen_orders)


def test_prescription_strength_ignores_text_main_when_strength_present() -> None:
    """力量课同时带文本 main 与 strength 时，无条件优先输出原生 RepeatGroupDTO。"""
    ts = TrainingSession(
        id="str-override-main",
        date=dt.date(2026, 12, 11),
        sport=Sport.STRENGTH,
        name="高脚杯深蹲巩固课",
        duration_min=35,
        warmup=[{"name": "动态激活", "duration_sec": 300}],
        main=[{"name": "文本占位", "duration_sec": 600}],
        strength=[
            StrengthSet(exercise="高脚杯深蹲", sets=3, reps=10, load_kg=10.0, rest_sec=60),
        ],
        cooldown=[{"name": "静态拉伸", "duration_sec": 300}],
    )
    workout = to_garmin_workout(ts)
    steps = workout["workoutSegments"][0]["workoutSteps"]
    assert len(steps) == 3
    rg = steps[1]
    assert rg["type"] == "RepeatGroupDTO"
    ex = rg["workoutSteps"][0]
    assert ex["category"] == "SQUAT"
    assert ex["exerciseName"] == "GOBLET_SQUAT"
    assert ex["weightValue"] == 10.0
    assert all(st.get("description") != "文本占位" for st in steps)


def test_garmin_bridge_specificity_and_bilateral_isometric_steps() -> None:
    """回归：哑铃推举不被杠铃覆盖、窄距俯卧撑不被通用覆盖、死虫走 HIP_STABILITY、每侧拆左右步。"""
    db_press = map_exercise("站姿双哑铃肩上推举")
    assert db_press.garmin_category == "SHOULDER_PRESS"
    assert db_press.garmin_exercise_name == "DUMBBELL_SHOULDER_PRESS"
    assert db_press.has_watch_animation is True

    narrow_pu = map_exercise("窄距上斜俯卧撑 / 仰卧哑铃臂屈伸（补三头）")
    assert narrow_pu.garmin_category == "PUSH_UP"
    assert narrow_pu.garmin_exercise_name == "CLOSE_HANDS_PUSH_UP"

    dead_bug = map_exercise("死虫式核心抗伸展（每侧）")
    assert dead_bug.garmin_category == "HIP_STABILITY"
    assert dead_bug.garmin_exercise_name == "DEAD_BUG"
    assert is_valid_garmin_key(dead_bug.garmin_category, dead_bug.garmin_exercise_name)

    ts = TrainingSession(
        id="str-bilateral-iso",
        date=dt.date(2026, 12, 14),
        sport=Sport.STRENGTH,
        name="每侧与等长计时校验课",
        duration_min=20,
        strength=[
            StrengthSet(exercise="死虫式核心抗伸展（每侧）", sets=3, reps=12, rest_sec=60),
            StrengthSet(exercise="基础侧桥支撑（每侧 20s 等长）", sets=2, reps=20, rest_sec=60),
        ],
    )
    workout = to_garmin_workout(ts)
    steps = workout["workoutSegments"][0]["workoutSteps"]
    assert len(steps) == 2

    rg_dead = steps[0]
    assert rg_dead["type"] == "RepeatGroupDTO"
    assert len(rg_dead["workoutSteps"]) == 4
    d_left, d_sw, d_right, d_rest = rg_dead["workoutSteps"]
    assert d_left["description"].endswith("（左侧）")
    assert d_sw["stepType"]["stepTypeKey"] == "rest" and d_sw["endConditionValue"] == 15.0
    assert d_right["description"].endswith("（右侧）")
    assert d_left["category"] == "HIP_STABILITY" and d_left["exerciseName"] == "DEAD_BUG"
    assert d_left["endCondition"]["conditionTypeKey"] == "reps"
    assert d_left["endConditionValue"] == 12.0
    assert d_rest["stepType"]["stepTypeKey"] == "rest" and d_rest["endConditionValue"] == 60.0

    rg_plank = steps[1]
    assert rg_plank["type"] == "RepeatGroupDTO"
    assert len(rg_plank["workoutSteps"]) == 4
    p_left, p_sw, p_right, p_rest = rg_plank["workoutSteps"]
    assert p_left["description"].endswith("（左侧）")
    assert p_sw["stepType"]["stepTypeKey"] == "rest" and p_sw["endConditionValue"] == 15.0
    assert p_right["description"].endswith("（右侧）")
    assert p_left["category"] == "PLANK" and p_left["exerciseName"] == "SIDE_PLANK"
    assert p_left["endCondition"]["conditionTypeKey"] == "time"
    assert p_left["endConditionValue"] == 20.0
    assert p_right["endCondition"]["conditionTypeKey"] == "time"
    assert p_right["endConditionValue"] == 20.0
    assert p_rest["stepType"]["stepTypeKey"] == "rest" and p_rest["endConditionValue"] == 60.0

    seen_orders: list[int] = []
    for st in steps:
        seen_orders.append(st["stepOrder"])
        for ch in st.get("workoutSteps") or []:
            seen_orders.append(ch["stepOrder"])
    assert seen_orders == list(range(1, len(seen_orders) + 1))


def test_strength_warmup_and_cooldown_split_and_map_to_garmin_exercises() -> None:
    """力量课热身与练后拉伸按 `+` 拆分并映射至官方 Garmin 动作键。"""
    ts = TrainingSession(
        id="str-aux-map",
        date=dt.date(2026, 12, 14),
        sport=Sport.STRENGTH,
        name="热身拉伸动作映射测试",
        duration_min=30,
        warmup=[
            {"name": "RAMP-升温：原地快步踏步与轻开合跳", "duration_sec": 120},
            {
                "name": "RAMP-动态灵活：手足爬行×4 + 蜘蛛爬×4/侧 + 相扑深蹲×6 + 徒手过顶蹲×8",
                "duration_sec": 120,
            },
            {
                "name": "RAMP-Prehab 肩髋开关：俯卧 Y-T-W-L×8 + 单腿臀桥×8/侧 + 四足髋外旋×6/侧",
                "duration_sec": 120,
            },
        ],
        strength=[
            StrengthSet(exercise="高脚杯深蹲", sets=3, reps=10, load_kg=10.0, rest_sec=60),
        ],
        cooldown=[
            {
                "name": "力量后静态拉伸：胸大肌展胸 + 背阔婴儿延伸 + 4字臀肌 + 仰卧扭转（各30s×2）",
                "duration_sec": 480,
            },
            {"name": "副交感收尾：腹式三腔延长呼气", "duration_sec": 120},
        ],
    )
    workout = to_garmin_workout(ts)
    steps = workout["workoutSegments"][0]["workoutSteps"]
    # warmup (1 + 5 + 5 = 11) + main (1) + cooldown (4 + 1 = 5) = 17 top-level steps
    assert len(steps) == 17

    warmups = [
        (
            st["category"],
            st.get("exerciseName"),
            st["endCondition"]["conditionTypeKey"],
            st["endConditionValue"],
        )
        for st in steps[:11]
    ]
    assert warmups == [
        ("CARDIO", "JUMPING_JACKS", "time", 120.0),
        ("WARM_UP", "WALKOUT", "reps", 4.0),
        ("WARM_UP", "ELBOW_TO_FOOT_LUNGE", "reps", 4.0),
        ("WARM_UP", "ELBOW_TO_FOOT_LUNGE", "reps", 4.0),
        ("SQUAT", "SUMO_SQUAT", "reps", 6.0),
        ("SQUAT", "SQUAT", "reps", 8.0),
        ("SHOULDER_STABILITY", "FLOOR_Y_RAISE", "reps", 8.0),
        ("HIP_RAISE", "SINGLE_LEG_HIP_RAISE", "reps", 8.0),
        ("HIP_RAISE", "SINGLE_LEG_HIP_RAISE", "reps", 8.0),
        ("HIP_STABILITY", "QUADRUPED_HIP_EXTENSION", "reps", 6.0),
        ("HIP_STABILITY", "QUADRUPED_HIP_EXTENSION", "reps", 6.0),
    ]
    assert steps[2]["description"].endswith("（左侧）")
    assert steps[3]["description"].endswith("（右侧）")

    cooldowns = [
        (st["category"], st.get("exerciseName"), st["endCondition"]["conditionTypeKey"])
        for st in steps[12:]
    ]
    assert cooldowns == [
        ("WARM_UP", "STRETCH_PECTORAL", "time"),
        ("WARM_UP", "STRETCH_CHILDS_POSE", "time"),
        ("WARM_UP", "STRETCH_LYING_PIRIFORMIS", "time"),
        ("WARM_UP", "STRETCH_LYING_SPINAL_TWIST", "time"),
        ("POSE", "CORPSE", "time"),
    ]

    seen_orders: list[int] = []
    for st in steps:
        if "category" in st:
            assert is_valid_garmin_key(st["category"], st.get("exerciseName") or "")
        seen_orders.append(st["stepOrder"])
        for ch in st.get("workoutSteps") or []:
            seen_orders.append(ch["stepOrder"])
    assert seen_orders == list(range(1, len(seen_orders) + 1))


def test_dual_dumbbell_weight_doubles_single_hand_load() -> None:
    """双哑铃动作向 Garmin 输出两只哑铃合重，单哑铃/单臂动作保持单只重量。"""
    ts = TrainingSession(
        id="str-dual-db",
        date=dt.date(2026, 12, 14),
        sport=Sport.STRENGTH,
        name="双哑铃合重测试",
        duration_min=30,
        strength=[
            StrengthSet(exercise="双哑铃地板卧推", sets=5, reps=10, load_kg=4.0, rest_sec=120),
            StrengthSet(exercise="站姿双哑铃肩上推举", sets=3, reps=10, load_kg=3.0, rest_sec=90),
            StrengthSet(exercise="双哑铃俯身划船", sets=3, reps=10, load_kg=4.0, rest_sec=90),
            StrengthSet(exercise="高脚杯深蹲", sets=4, reps=10, load_kg=10.0, rest_sec=90),
            StrengthSet(exercise="单臂哑铃划船", sets=3, reps=12, load_kg=8.0, rest_sec=75),
        ],
    )
    workout = to_garmin_workout(ts)
    rgs = workout["workoutSegments"][0]["workoutSteps"]
    weights = [rg["workoutSteps"][0]["weightValue"] for rg in rgs]
    assert weights == [8.0, 6.0, 8.0, 10.0, 8.0]
    assert "合重8kg" in rgs[0]["description"]
    assert "10kg" in rgs[3]["description"] and "合重" not in rgs[3]["description"]


def test_running_repeat_group_unique_step_order_bulgarian_60s_and_barbell_label() -> None:
    """跑步间歇 stepOrder 全局唯一递增、保加利亚分腿蹲换侧休 60s、杠铃文案无 /只。"""
    from app.domain.prescription import estimate_duration_sec

    run_ts = TrainingSession(
        id="run-repeat-order",
        date=dt.date(2026, 12, 14),
        sport=Sport.RUNNING,
        name="间歇重复组编号测试",
        duration_min=35,
        warmup=[{"name": "热身慢跑", "duration_sec": 300}],
        main=[
            {
                "repeat": 4,
                "steps": [
                    {"kind": "interval", "name": "400m 快跑", "distance_m": 400, "hr_zone": 4},
                    {"kind": "recovery", "name": "慢走恢复", "duration_sec": 60, "hr_zone": 1},
                ],
            }
        ],
        cooldown=[{"name": "冷身慢跑", "duration_sec": 300}],
    )
    run_w = to_garmin_workout(run_ts)
    run_steps = run_w["workoutSegments"][0]["workoutSteps"]
    orders: list[int] = []
    for st in run_steps:
        orders.append(st["stepOrder"])
        for ch in st.get("workoutSteps") or []:
            orders.append(ch["stepOrder"])
    assert orders == [1, 2, 3, 4, 5]

    str_ts = TrainingSession(
        id="str-bulgarian-barbell",
        date=dt.date(2026, 12, 14),
        sport=Sport.STRENGTH,
        name="保加利亚与杠铃文案",
        duration_min=None,
        strength=[
            StrengthSet(exercise="保加利亚分腿蹲", sets=3, reps=8, load_kg=10.0, rest_sec=90),
            StrengthSet(exercise="杠铃深蹲", sets=3, reps=5, load_kg=80.0, rest_sec=180),
            StrengthSet(exercise="单臂哑铃划船", sets=3, reps=10, load_kg=8.0, rest_sec=60),
        ],
    )
    str_w = to_garmin_workout(str_ts)
    str_steps = str_w["workoutSegments"][0]["workoutSteps"]
    bulg_rg, squat_rg, row_rg = str_steps
    # 保加利亚分腿蹲拆为左/换侧60s/右/组休90s
    assert len(bulg_rg["workoutSteps"]) == 4
    assert bulg_rg["workoutSteps"][1]["endConditionValue"] == 60.0
    assert str_w["estimatedDurationInSecs"] == estimate_duration_sec(str_ts)
    # 杠铃深蹲 -> @80kg；单臂哑铃划船 -> @8kg/只
    assert "@80kg" in squat_rg["description"] and "kg/只" not in squat_rg["description"]
    assert "@8kg/只" in row_rg["description"]
