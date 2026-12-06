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
    flexibility_eval = {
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
