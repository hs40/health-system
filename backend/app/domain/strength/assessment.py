"""力量与体能客观评估引擎（纯计算、无 IO）：e1RM、异速缩放、不对称、肌耐力池、ES、田野基准。"""

from __future__ import annotations

from typing import Any

_TEST_TEMPLATES: dict[str, dict[str, Any]] = {
    "lthr_30min_test": {
        "test_key": "lthr_30min_test",
        "category": "aerobic",
        "name": "30min 乳酸阈值跑测定课",
        "sport": "running",
        "duration_min": 45,
        "target_metrics": ["lthr_bpm", "lt_pace_sec_per_km"],
        "reason": "近 84 天无 ≥20min 高强度持续跑记录，无法自动标定 LTHR 与阈值配速",
        "protocol_steps": [
            "10min Z1–Z2 慢跑热身 + 3×20s 节奏加速",
            "30min 全程均匀全力巡航跑（取后 20min 均心率作 LTHR，全程均配速作阈值配速）",
            "5min 慢走冷身与下肢静力拉伸",
        ],
    },
    "cooper_12min_test": {
        "test_key": "cooper_12min_test",
        "category": "aerobic",
        "name": "12min Cooper 最大有氧跑力测定课",
        "sport": "running",
        "duration_min": 32,
        "target_metrics": ["cooper_12min_m", "vo2max_field"],
        "reason": "近 84 天缺少极限 12min 跑段或 1mi 次极量 eVO2max 记录",
        "protocol_steps": [
            "12min 动态 RAMP 热身（含高抬腿与 2×20s 神经激活）",
            "12min 稳定全力跑（完赛后自动读取 12min 最远距离估算 VO2max）",
            "8min 慢跑恢复与小腿/腘绳肌拉伸",
        ],
    },
    "muscular_endurance_test": {
        "test_key": "muscular_endurance_test",
        "category": "muscular_endurance",
        "name": "上肢与核心肌耐力综合自测课",
        "sport": "strength",
        "duration_min": 35,
        "target_metrics": ["pushups_reps", "plank_sec", "dead_hang_sec", "pullup_stage"],
        "reason": "近 84 天力量明细缺少标准俯卧撑 / 平板支撑 / 单杠悬吊力竭组记录",
        "protocol_steps": [
            "6min 肩髋动态激活与热身",
            "标准俯卧撑单组规范力竭次数（组休 3min）",
            "俯卧平板支撑单组最长保持秒数（组休 3min）",
            "单杠静止悬吊单组最长保持秒数（组休 2min）",
            "10min 上肢胸背静态拉伸收尾",
        ],
    },
    "flexibility_mobility_test": {
        "test_key": "flexibility_mobility_test",
        "category": "flexibility",
        "name": "全身柔韧度与关节活动度评估拉伸课",
        "sport": "mobility",
        "duration_min": 30,
        "target_metrics": ["flexibility_sessions_4w", "flexibility_min_weekly"],
        "reason": "近 28 天柔韧拉伸记录为 0 次，需建立周期柔韧训练基线",
        "protocol_steps": [
            "5min 胸椎旋转与猫牛式脊柱动态灵活性",
            "15min 髋屈肌 / 腘绳肌 / 胸肩 / 踝背屈 30s×3 组静态拉伸",
            "10min 泡沫轴放松与副交感呼吸再生",
        ],
    },
}


def estimate_e1rm(
    weight_kg: float | None,
    reps: float,
    *,
    rir: float = 0.0,
    is_compound: bool = True,
    is_bodyweight: bool = False,
    body_weight_kg: float | None = None,
    bw_factor: float = 0.0,
) -> tuple[float | None, str | None]:
    """复合动作估计极限 1RM（Epley + Brzycki 均值，门控 ``r_eff <= 10``）。"""
    if not is_compound:
        return None, "isolation_excluded"
    r_eff = float(reps or 0.0) + max(0.0, float(rir or 0.0))
    if r_eff <= 0.0:
        return None, "invalid_reps"
    if r_eff > 10.0:
        return None, "reps_too_high_for_e1rm"

    w = float(weight_kg or 0.0)
    if is_bodyweight:
        if body_weight_kg is None or body_weight_kg <= 0:
            return None, "missing_body_weight"
        w = float(body_weight_kg) * (float(bw_factor) if bw_factor > 0 else 0.70) + w
    if w <= 0.0:
        return None, "missing_load"
    if r_eff <= 1.0:
        return round(w, 2), None

    epley = w * (1.0 + r_eff / 30.0)
    brzycki = w * 36.0 / max(1.0, 37.0 - r_eff)
    return round((epley + brzycki) / 2.0, 2), None


def allometric_strength(load_kg: float | None, body_weight_kg: float | None) -> float | None:
    """异速（体重 0.67 次方）力量指数：``load_kg / (BW ** 0.67)``。"""
    if load_kg is None or body_weight_kg is None or load_kg <= 0 or body_weight_kg <= 0:
        return None
    return round(float(load_kg) / (float(body_weight_kg) ** 0.67), 3)


def check_bilateral_asymmetry(left_val: float | None, right_val: float | None) -> dict[str, Any]:
    """双侧力量/平衡不对称评估（>=10% warning，>15% high）。"""
    def _unavail(note: str) -> dict[str, Any]:
        return {
            "available": False, "asymmetry_pct": None, "level": "unknown",
            "warning": False, "dominant_side": None, "note": note,
        }

    if left_val is None or right_val is None:
        return _unavail("双侧数据不完整，无法评估左右不对称")
    l_v, r_v = max(0.0, float(left_val)), max(0.0, float(right_val))
    denom = max(l_v, r_v)
    if denom <= 0:
        return _unavail("双侧数值为 0")

    pct = round(abs(l_v - r_v) / denom * 100.0, 1)
    dominant = "balanced" if abs(l_v - r_v) < 1e-6 else ("left" if l_v > r_v else "right")
    if pct > 15.0:
        level, warning, note = "high", True, f"双侧差异 {pct:.1f}% > 15% 红线，需单侧弱侧优先补强"
    elif pct >= 10.0:
        level, warning = "warning", True
        note = f"双侧差异 {pct:.1f}% >= 10%，建议分腿蹲/单臂划船从弱侧起组"
    else:
        level, warning, note = "normal", False, f"双侧差异 {pct:.1f}%（< 10% 对称良好）"
    return {
        "available": True, "asymmetry_pct": pct, "level": level,
        "warning": warning, "dominant_side": dominant, "note": note,
    }


def _norm_band(val: float | None, fair: float, good: float, excellent: float) -> str | None:
    if val is None:
        return None
    v = float(val)
    if v >= excellent:
        return "excellent"
    if v >= good:
        return "good"
    return "fair" if v >= fair else "below_target"


def evaluate_muscular_endurance_pool(
    metrics: dict[str, Any], *, age: int = 40, sex: str = "male"
) -> dict[str, Any]:
    """评估肌耐力与静态支撑测试池（40 岁男性基准与年龄/性别缩放）。"""
    sex_f = 0.78 if str(sex or "").lower() == "female" else 1.0
    scale = sex_f * (0.92 if age >= 50 else (1.0 if age >= 35 else 1.08))
    specs = (
        ("pushups_reps", "标准俯卧撑连续次数", "reps", 15 * scale, 25 * scale, 35 * scale),
        ("plank_sec", "俯卧平板支撑时长", "sec", 60.0, 90.0, 120.0),
        ("dead_hang_sec", "单杠静止悬吊时长", "sec", 25.0 * sex_f, 40.0 * sex_f, 60.0 * sex_f),
        ("wall_sit_sec", "靠墙静蹲时长", "sec", 45.0, 75.0, 105.0),
    )
    grade_scores = {"below_target": 1.0, "fair": 2.0, "good": 3.0, "excellent": 4.0}
    items: dict[str, dict[str, Any]] = {}
    rated: list[float] = []
    for key, label, unit, f_v, g_v, e_v in specs:
        raw = metrics.get(key)
        val = float(raw) if raw is not None else None
        grade = _norm_band(val, f_v, g_v, e_v)
        if grade is not None:
            rated.append(grade_scores[grade])
        items[key] = {
            "label": label, "value": val, "unit": unit, "grade": grade,
            "targets": {"fair": round(f_v, 1), "good": round(g_v, 1), "excellent": round(e_v, 1)},
        }
    return {
        "age": age,
        "sex": sex,
        "measured_count": len(rated),
        "composite_tier": round(sum(rated) / len(rated), 2) if rated else None,
        "items": items,
    }


def cohen_rhea_es(before: float, after: float, sd_before: float) -> dict[str, Any]:
    """Rhea (2004) 业余受训者标准效应量（ES）等级。"""
    if sd_before <= 0:
        return {"d": None, "magnitude": "invalid_sd", "direction": "unknown"}
    d = round((float(after) - float(before)) / float(sd_before), 3)
    abs_d = abs(d)
    mag = next(
        (m for th, m in ((0.35, "trivial"), (0.80, "small"), (1.50, "moderate")) if abs_d < th),
        "large",
    )
    direction = "improved" if d > 0 else ("declined" if d < 0 else "unchanged")
    return {"d": d, "abs_d": round(abs_d, 3), "magnitude": mag, "direction": direction}


def evaluate_field_benchmarks(
    benchmarks: dict[str, Any],
    *,
    age: int = 40,
    sex: str = "male",
    body_weight_kg: float | None = None,
) -> dict[str, Any]:
    """综合田野基准测试评估：VO2max / LTHR / 引体四阶 / 肌耐力池 / 柔韧与踝背屈。"""
    vo2_field = benchmarks.get("vo2max_field")
    cooper_m = benchmarks.get("cooper_12min_m")
    run_15mi_sec = benchmarks.get("run_1_5mi_sec")
    if vo2_field is not None:
        computed_vo2: float | None = round(float(vo2_field), 1)
    elif cooper_m is not None and float(cooper_m) > 500:
        computed_vo2 = round((float(cooper_m) - 504.9) / 44.73, 1)
    elif run_15mi_sec is not None and float(run_15mi_sec) > 200:
        computed_vo2 = round(3.5 + 483.0 / (float(run_15mi_sec) / 60.0), 1)
    else:
        computed_vo2 = None

    flex_s = benchmarks.get("flexibility_sessions_4w")
    flex_m = benchmarks.get("flexibility_min_weekly")
    flex_grade: str | None = None
    if flex_s is not None:
        fs, fm = float(flex_s), float(flex_m or 0.0)
        if fs >= 8 and fm >= 30.0:
            flex_grade = "excellent"
        elif fs >= 4 or fm >= 20.0:
            flex_grade = "good"
        else:
            flex_grade = "fair" if (fs >= 2 or fm >= 10.0) else "below_target"

    def _opt_band(key: str, f_v: float, g_v: float, e_v: float) -> dict[str, Any]:
        raw = benchmarks.get(key)
        v = float(raw) if raw is not None else None
        return {"value": v, "grade": _norm_band(v, f_v, g_v, e_v)}

    vo2_bounds = (31.0, 37.0, 43.0) if str(sex or "").lower() == "female" else (38.0, 44.0, 50.0)
    return {
        "age": age,
        "sex": sex,
        "body_weight_kg": body_weight_kg,
        "aerobic": {
            "vo2max_field": computed_vo2,
            "lthr_bpm": benchmarks.get("lthr_bpm"),
            "lt_pace_sec_per_km": benchmarks.get("lt_pace_sec_per_km"),
            "grade": _norm_band(computed_vo2, *vo2_bounds),
        },
        "pullup": {
            "stage": int(benchmarks.get("pullup_stage") or 1),
            "hang_sec": benchmarks.get("dead_hang_sec") or benchmarks.get("pullup_hang_sec"),
            "strict_reps": benchmarks.get("strict_pullup_reps"),
        },
        "muscular_endurance": evaluate_muscular_endurance_pool(benchmarks, age=age, sex=sex),
        "flexibility": {
            "sessions_4w": int(round(float(flex_s))) if flex_s is not None else 0,
            "min_weekly": round(float(flex_m), 1) if flex_m is not None else 0.0,
            "grade": flex_grade,
            "sit_and_reach_cm": _opt_band("sit_and_reach_cm", 0.0, 5.0, 12.0),
            "ankle_dorsiflexion_cm": _opt_band("ankle_dorsiflexion_cm", 7.0, 10.0, 12.0),
        },
    }


def build_recommended_test_workouts(
    auto_derived: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """为缺失或过期(>84天)的基准维度生成可执行测试训练课。"""
    def _stale(key: str) -> bool:
        entry = auto_derived.get(key)
        return not entry or entry.get("value") is None or bool(entry.get("stale"))

    flex_val = (auto_derived.get("flexibility_sessions_4w") or {}).get("value")
    triggers = (
        ("lthr_30min_test", _stale("lthr_bpm")),
        ("cooper_12min_test", _stale("vo2max_field") and _stale("cooper_12min_m")),
        (
            "muscular_endurance_test",
            sum(_stale(k) for k in ("pushups_reps", "plank_sec", "dead_hang_sec")) >= 2,
        ),
        ("flexibility_mobility_test", flex_val is None or float(flex_val) <= 0),
    )
    return [
        {**tpl, "target_metrics": list(tpl["target_metrics"]),
         "protocol_steps": list(tpl["protocol_steps"])}
        for key, active in triggers
        if active and (tpl := _TEST_TEMPLATES[key])
    ]
