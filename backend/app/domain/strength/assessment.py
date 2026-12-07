"""力量与体能客观评估引擎（v4.0，纯计算、无 IO）。

覆盖：
1. e1RM 门控混合估算：仅复合多关节动作且等效极限次数 ``r_eff = reps + rir <= 10`` 时启用，
   取 Epley 与 Brzycki 均值（>10 次返回 ``(None, "reps_too_high_for_e1rm")``）。
2. 全ometric 力量缩放：``load_kg / (BW ** 0.67)``。
3. 双侧不对称红线检查：``|L - R| / max(L, R) * 100``（>=10% warning，>15% high）。
4. 40 岁男性（及通用分龄）肌肉耐力基线池评估（俯卧撑/平板支撑/静止悬吊/靠墙静蹲）。
5. Cohen / Rhea (2004) 业余受训者效应量评级（ES = (after - before) / sd_before）。
6. 田野基准测试综合评估（Cooper 12min / 1.5mi VO2max、30min LTHR/配速、引体四阶、柔韧与踝背屈）。
"""

from __future__ import annotations

from typing import Any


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
    """估算复合动作估计极限 1RM（Epley + Brzycki 均值）。

    门控规则：
    - 非复合多关节动作（``is_compound=False``）返回 ``(None, "isolation_excluded")``；
    - ``r_eff = reps + max(0.0, rir)``；若 ``r_eff <= 0`` 返回 ``(None, "invalid_reps")``；
    - 若 ``r_eff > 10.0`` 返回 ``(None, "reps_too_high_for_e1rm")``（高次轻重量组不硬算 1RM）。
    """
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
        eff_factor = float(bw_factor) if bw_factor > 0 else 0.70
        w = float(body_weight_kg) * eff_factor + w

    if w <= 0.0:
        return None, "missing_load"

    if r_eff <= 1.0:
        return round(w, 2), None

    epley = w * (1.0 + r_eff / 30.0)
    brzycki = w * 36.0 / max(1.0, 37.0 - r_eff)
    return round((epley + brzycki) / 2.0, 2), None


def allometric_strength(load_kg: float | None, body_weight_kg: float | None) -> float | None:
    """全ometric（体重 0.67 次方）力量指数：``load_kg / (BW ** 0.67)``。"""
    if load_kg is None or body_weight_kg is None or load_kg <= 0 or body_weight_kg <= 0:
        return None
    return round(float(load_kg) / (float(body_weight_kg) ** 0.67), 3)


def check_bilateral_asymmetry(
    left_val: float | None,
    right_val: float | None,
) -> dict[str, Any]:
    """双侧力量/平衡不对称评估（>=10% 触发 warning，>15% 触发 high 警戒）。"""
    if left_val is None or right_val is None:
        return {
            "available": False,
            "asymmetry_pct": None,
            "level": "unknown",
            "warning": False,
            "dominant_side": None,
            "note": "双侧数据不完整，无法评估左右不对称",
        }
    l_v = max(0.0, float(left_val))
    r_v = max(0.0, float(right_val))
    denom = max(l_v, r_v)
    if denom <= 0:
        return {
            "available": False,
            "asymmetry_pct": None,
            "level": "unknown",
            "warning": False,
            "dominant_side": None,
            "note": "双侧数值为 0",
        }
    pct = round(abs(l_v - r_v) / denom * 100.0, 1)
    dominant = "balanced" if abs(l_v - r_v) < 1e-6 else ("left" if l_v > r_v else "right")
    if pct > 15.0:
        level = "high"
        warning = True
        note = f"双侧差异 {pct:.1f}% > 15% 红线，需单侧弱侧优先补强"
    elif pct >= 10.0:
        level = "warning"
        warning = True
        note = f"双侧差异 {pct:.1f}% >= 10%，建议分腿蹲/单臂划船从弱侧起组"
    else:
        level = "normal"
        warning = False
        note = f"双侧差异 {pct:.1f}%（< 10% 对称良好）"
    return {
        "available": True,
        "asymmetry_pct": pct,
        "level": level,
        "warning": warning,
        "dominant_side": dominant,
        "note": note,
    }


def _norm_band(val: float | None, fair: float, good: float, excellent: float) -> str | None:
    if val is None:
        return None
    v = float(val)
    if v >= excellent:
        return "excellent"
    if v >= good:
        return "good"
    if v >= fair:
        return "fair"
    return "below_target"


def evaluate_muscular_endurance_pool(
    metrics: dict[str, Any],
    *,
    age: int = 40,
    sex: str = "male",
) -> dict[str, Any]:
    """评估肌耐力与静态支撑测试池（40 岁男性基准与女性缩放）。"""
    sex_factor = 0.78 if str(sex or "").lower() == "female" else 1.0
    age_adj = 0.92 if age >= 50 else (1.0 if age >= 35 else 1.08)
    scale = sex_factor * age_adj

    specs: list[tuple[str, str, str, float, float, float]] = [
        ("pushups_reps", "标准俯卧撑连续次数", "reps", 15 * scale, 25 * scale, 35 * scale),
        ("plank_sec", "俯卧平板支撑时长", "sec", 60.0, 90.0, 120.0),
        (
            "dead_hang_sec",
            "单杠静止悬吊时长",
            "sec",
            25.0 * sex_factor,
            40.0 * sex_factor,
            60.0 * sex_factor,
        ),
        ("wall_sit_sec", "靠墙静蹲时长", "sec", 45.0, 75.0, 105.0),
    ]
    items: dict[str, dict[str, Any]] = {}
    grade_scores = {"below_target": 1.0, "fair": 2.0, "good": 3.0, "excellent": 4.0}
    rated: list[float] = []

    for key, label, unit, f_v, g_v, e_v in specs:
        raw = metrics.get(key)
        val = float(raw) if raw is not None else None
        grade = _norm_band(val, f_v, g_v, e_v)
        if grade is not None:
            rated.append(grade_scores[grade])
        items[key] = {
            "label": label,
            "value": val,
            "unit": unit,
            "grade": grade,
            "targets": {"fair": round(f_v, 1), "good": round(g_v, 1), "excellent": round(e_v, 1)},
        }

    avg_tier = round(sum(rated) / len(rated), 2) if rated else None
    return {
        "age": age,
        "sex": sex,
        "measured_count": len(rated),
        "composite_tier": avg_tier,
        "items": items,
    }


def cohen_rhea_es(before: float, after: float, sd_before: float) -> dict[str, Any]:
    """计算 Rhea (2004) 业余受训者标准效应量（ES）等级。"""
    if sd_before <= 0:
        return {"d": None, "magnitude": "invalid_sd", "direction": "unknown"}
    d = round((float(after) - float(before)) / float(sd_before), 3)
    abs_d = abs(d)
    if abs_d < 0.35:
        mag = "trivial"
    elif abs_d < 0.80:
        mag = "small"
    elif abs_d < 1.50:
        mag = "moderate"
    else:
        mag = "large"
    direction = "improved" if d > 0 else ("declined" if d < 0 else "unchanged")
    return {"d": d, "abs_d": round(abs_d, 3), "magnitude": mag, "direction": direction}


def evaluate_field_benchmarks(
    benchmarks: dict[str, Any],
    *,
    age: int = 40,
    sex: str = "male",
    body_weight_kg: float | None = None,
) -> dict[str, Any]:
    """综合田野基准测试评估：有氧 VO2max / LTHR / 引体四阶 / 肌耐力池 / 柔韧与踝背屈。"""
    vo2_field = benchmarks.get("vo2max_field")
    cooper_m = benchmarks.get("cooper_12min_m")
    run_15mi_sec = benchmarks.get("run_1_5mi_sec")
    computed_vo2: float | None = None
    if vo2_field is not None:
        computed_vo2 = round(float(vo2_field), 1)
    elif cooper_m is not None and float(cooper_m) > 500:
        computed_vo2 = round((float(cooper_m) - 504.9) / 44.73, 1)
    elif run_15mi_sec is not None and float(run_15mi_sec) > 200:
        mins = float(run_15mi_sec) / 60.0
        computed_vo2 = round(3.5 + 483.0 / mins, 1)

    endurance = evaluate_muscular_endurance_pool(benchmarks, age=age, sex=sex)

    sit_reach = benchmarks.get("sit_and_reach_cm")
    ankle_cm = benchmarks.get("ankle_dorsiflexion_cm")
    flex_sessions = benchmarks.get("flexibility_sessions_4w")
    flex_min_wk = benchmarks.get("flexibility_min_weekly")
    flex_auto_grade: str | None = None
    if flex_sessions is not None:
        fs = float(flex_sessions)
        fm = float(flex_min_wk or 0.0)
        if fs >= 8 and fm >= 30.0:
            flex_auto_grade = "excellent"
        elif fs >= 4 or fm >= 20.0:
            flex_auto_grade = "good"
        elif fs >= 2 or fm >= 10.0:
            flex_auto_grade = "fair"
        else:
            flex_auto_grade = "below_target"

    flexibility_eval = {
        "sessions_4w": int(round(float(flex_sessions))) if flex_sessions is not None else 0,
        "min_weekly": round(float(flex_min_wk), 1) if flex_min_wk is not None else 0.0,
        "grade": flex_auto_grade,
        "sit_and_reach_cm": {
            "value": float(sit_reach) if sit_reach is not None else None,
            "grade": _norm_band(
                float(sit_reach) if sit_reach is not None else None, 0.0, 5.0, 12.0
            ),
        },
        "ankle_dorsiflexion_cm": {
            "value": float(ankle_cm) if ankle_cm is not None else None,
            "grade": _norm_band(
                float(ankle_cm) if ankle_cm is not None else None, 7.0, 10.0, 12.0
            ),
        },
    }

    return {
        "age": age,
        "sex": sex,
        "body_weight_kg": body_weight_kg,
        "aerobic": {
            "vo2max_field": computed_vo2,
            "lthr_bpm": benchmarks.get("lthr_bpm"),
            "lt_pace_sec_per_km": benchmarks.get("lt_pace_sec_per_km"),
            "grade": _norm_band(computed_vo2, 38.0, 44.0, 50.0)
            if str(sex or "").lower() != "female"
            else _norm_band(computed_vo2, 31.0, 37.0, 43.0),
        },
        "pullup": {
            "stage": int(benchmarks.get("pullup_stage") or 1),
            "hang_sec": benchmarks.get("dead_hang_sec") or benchmarks.get("pullup_hang_sec"),
            "strict_reps": benchmarks.get("strict_pullup_reps"),
        },
        "muscular_endurance": endurance,
        "flexibility": flexibility_eval,
    }


def build_recommended_test_workouts(
    auto_derived: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """根据自动推导结果，为缺失或过期(>84天)的基准维度生成可执行测试训练课。"""
    tests: list[dict[str, Any]] = []

    def _missing_or_stale(key: str) -> bool:
        entry = auto_derived.get(key)
        if not entry or entry.get("value") is None:
            return True
        return bool(entry.get("stale"))

    if _missing_or_stale("lthr_bpm"):
        tests.append(
            {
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
            }
        )

    if _missing_or_stale("vo2max_field") and _missing_or_stale("cooper_12min_m"):
        tests.append(
            {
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
            }
        )

    me_missing = sum(
        1 for k in ("pushups_reps", "plank_sec", "dead_hang_sec") if _missing_or_stale(k)
    )
    if me_missing >= 2:
        tests.append(
            {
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
            }
        )

    flex_entry = auto_derived.get("flexibility_sessions_4w") or {}
    flex_val = flex_entry.get("value")
    if flex_val is None or float(flex_val) <= 0:
        tests.append(
            {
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
            }
        )

    return tests
