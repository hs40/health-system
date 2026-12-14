"""处方构造：``TrainingSession`` → Garmin 课程 JSON 及缺失步骤兜底合成（纯函数、无 IO）。

Garmin 协议映射：步骤类型 warmup=1, cooldown=2, interval=3, recovery=4, rest=5, repeat=6, main=8；
结束条件 time=2, distance=3；目标类型 no.target=1, heart.rate.zone=4, pace.zone=6。
"""

from __future__ import annotations

import re
from typing import Any

from app.domain import rule_registry as rr
from app.domain.plan_rules import zone_int
from app.domain.strength.garmin_bridge import map_exercise
from app.domain.warmup_templates import build_ramp_warmup, build_static_cooldown
from app.schemas.domain import StrengthSet, TrainingSession
from app.schemas.enums import Sport

SPORT_TYPE: dict[Sport, dict[str, Any]] = {
    Sport.RUNNING: {"sportTypeId": 1, "sportTypeKey": "running", "displayOrder": 1},
    Sport.INDOOR_CARDIO: {"sportTypeId": 6, "sportTypeKey": "cardio_training", "displayOrder": 6},
    Sport.STRENGTH: {"sportTypeId": 5, "sportTypeKey": "strength_training", "displayOrder": 5},
    Sport.MOBILITY: {"sportTypeId": 6, "sportTypeKey": "cardio_training", "displayOrder": 6},
}

_STEP_TYPE = {
    "warmup": 1, "cooldown": 2, "interval": 3, "recovery": 4, "rest": 5, "repeat": 6, "main": 8,
}
_COND_TIME = {
    "conditionTypeId": 2, "conditionTypeKey": "time", "displayOrder": 2, "displayable": True,
}
_COND_DIST = {
    "conditionTypeId": 3, "conditionTypeKey": "distance", "displayOrder": 3, "displayable": True,
}
_COND_REPS = {
    "conditionTypeId": 10, "conditionTypeKey": "reps", "displayOrder": 10, "displayable": True,
}
_WEIGHT_UNIT_KG = {"unitId": 8, "unitKey": "kilogram", "factor": 1000.0}
_NO_TARGET = {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target", "displayOrder": 1}
_HR_ZONE = {"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone", "displayOrder": 4}
_PACE_ZONE = {"workoutTargetTypeId": 6, "workoutTargetTypeKey": "pace.zone", "displayOrder": 6}


def _step_type_dto(kind: str) -> dict[str, Any]:
    tid = _STEP_TYPE[kind]
    return {"stepTypeId": tid, "stepTypeKey": kind, "displayOrder": tid}


def _step(
    order: int,
    kind: str,
    name: str | None = None,
    *,
    duration_sec: float | None = None,
    distance_m: float | None = None,
    hr_zone: int | None = None,
    hr_low: int | None = None,
    hr_high: int | None = None,
    pace_low: float | None = None,
    pace_high: float | None = None,
    pct_mas: float | None = None,
    css_sec_per_100m: float | None = None,
    css_offset_sec_per_100m: float | None = None,
) -> dict[str, Any]:
    end_cond, end_val = (
        (_COND_DIST, float(distance_m)) if distance_m is not None
        else (_COND_TIME, float(duration_sec or 0))
    )
    if (
        pace_low is None
        and pace_high is None
        and css_sec_per_100m is not None
        and css_offset_sec_per_100m is not None
    ):
        target_sec = max(20.0, float(css_sec_per_100m) + float(css_offset_sec_per_100m))
        mid_mps = 100.0 / target_sec
        pace_low, pace_high = round(mid_mps * 0.96, 3), round(mid_mps * 1.04, 3)

    # 硬红线：<90s（含短距离冲刺 <=400m 或高配速估算 <90s）或 >100% MAS 严禁心率控强
    _slow_kws = (
        "慢跑", "慢走", "恢复", "放松", "热身", "冷身",
        "easy", "jog", "walk", "recovery", "cooldown", "warmup",
    )
    is_short_dist = False
    if distance_m is not None and duration_sec is None and float(distance_m) > 0:
        if pace_high is not None and float(pace_high) > 0:
            is_short_dist = (float(distance_m) / float(pace_high)) < 90.0
        elif float(distance_m) <= 400.0 and not any(
            kw in (name or "").lower() for kw in _slow_kws
        ):
            is_short_dist = True

    forbid_hr = (
        (duration_sec is not None and float(duration_sec) < 90.0)
        or (pct_mas is not None and float(pct_mas) > 100.0)
        or is_short_dist
    )
    if forbid_hr:
        hr_zone = None
        hr_low = None
        hr_high = None

    use_pace = (
        pace_low is not None and pace_high is not None and 0 < float(pace_low) <= float(pace_high)
    )
    use_custom_hr = hr_low is not None and hr_high is not None and 0 < int(hr_low) < int(hr_high)
    use_zone = hr_zone is not None and 1 <= int(hr_zone) <= 5
    target_type = (
        _PACE_ZONE if use_pace else (_HR_ZONE if (use_custom_hr or use_zone) else _NO_TARGET)
    )

    step: dict[str, Any] = {
        "type": "ExecutableStepDTO",
        "stepOrder": order,
        "stepType": _step_type_dto(kind),
        "endCondition": end_cond,
        "endConditionValue": end_val,
        "targetType": target_type,
    }
    if use_pace:
        step["targetValueOne"], step["targetValueTwo"] = float(pace_low), float(pace_high)  # type: ignore[arg-type]
    elif use_custom_hr:
        step["targetValueOne"], step["targetValueTwo"] = float(int(hr_low)), float(int(hr_high))  # type: ignore[arg-type]
    elif use_zone:
        step["zoneNumber"] = int(hr_zone)  # type: ignore[arg-type]
    if name:
        step["description"] = name
    return step


def _step_from_dict(
    order: int, kind: str, s: dict[str, Any], *, allow_dist: bool = True, allow_pace: bool = True
) -> dict[str, Any]:
    return _step(
        order, kind, s.get("name"),
        duration_sec=s.get("duration_sec"),
        distance_m=s.get("distance_m") if allow_dist else None,
        hr_zone=s.get("hr_zone"),
        hr_low=s.get("hr_low"),
        hr_high=s.get("hr_high"),
        pace_low=s.get("pace_low") if allow_pace else None,
        pace_high=s.get("pace_high") if allow_pace else None,
        pct_mas=s.get("pct_mas"),
        css_sec_per_100m=s.get("css_sec_per_100m"),
        css_offset_sec_per_100m=s.get("css_offset_sec_per_100m"),
    )


def _norm_kind(raw: Any, default: str) -> str:
    kind = str(raw or default)
    return kind if (kind in _STEP_TYPE and kind != "repeat") else default


def _step_duration(s: dict[str, Any]) -> float:
    if isinstance(s.get("repeat"), int) and isinstance(s.get("steps"), list):
        return float(s["repeat"]) * sum(float(sub.get("duration_sec") or 0) for sub in s["steps"])
    return float(s.get("duration_sec") or 0)


def _repeat_group(order: int, repeat_count: int, sub_steps: list[dict[str, Any]]) -> dict[str, Any]:
    """构造 Garmin 间歇重复组（``RepeatGroupDTO``）。"""
    children = [
        _step_from_dict(order + idx, _norm_kind(s.get("kind"), "interval"), s)
        for idx, s in enumerate(sub_steps, start=1)
    ]
    return {
        "type": "RepeatGroupDTO",
        "stepOrder": order,
        "stepType": _step_type_dto("repeat"),
        "numberOfIterations": max(1, int(repeat_count)),
        "workoutSteps": children,
        "smartRepeat": False,
    }


def estimate_duration_sec(session: TrainingSession) -> int:
    """估算总时长（秒）；显式给定时优先，纯力量课按组数/做功/换侧休/组休累加。"""
    if session.duration_min:
        return int(session.duration_min * 60)
    aux = sum(
        _step_duration(s) for grp in (session.warmup, session.cooldown) for s in grp
    )
    if session.sport == Sport.STRENGTH and session.strength:
        str_sec = 0.0
        for it in session.strength:
            hold_sec = _isometric_hold_sec(it.exercise)
            work_sec = (
                hold_sec if hold_sec is not None else max(15.0, float(max(1, int(it.reps))) * 3.5)
            )
            rest_sec = float(max(0, int(it.rest_sec)))
            if _is_per_side(it.exercise):
                if _is_bulgarian_split_squat(it.exercise):
                    switch_sec = 60.0
                else:
                    switch_sec = (
                        float(min(15, max(10, int(it.rest_sec) // 4))) if rest_sec > 0 else 15.0
                    )
                per_set = work_sec * 2.0 + switch_sec + rest_sec
            else:
                per_set = work_sec + rest_sec
            str_sec += max(1, int(it.sets)) * per_set
        return int(round(aux + str_sec))
    main_sec = sum(_step_duration(s) for s in session.main)
    return int(round(aux + main_sec))


_PER_SIDE_KWS = ("每侧", "每边", "左右各", "per side", "each side", "both sides")
_BULGARIAN_KWS = ("保加利亚", "bulgarian")
_ISO_HOLD_KWS = ("等长", "支撑", "hold")
_ISO_SEC_RE = re.compile(r"(\d+)\s*(?:s|sec|秒)", re.IGNORECASE)


def _is_bulgarian_split_squat(exercise: str) -> bool:
    low = exercise.lower()
    return any(kw in low for kw in _BULGARIAN_KWS)


def _is_per_side(exercise: str) -> bool:
    low = exercise.lower()
    return any(kw in low for kw in _PER_SIDE_KWS) or _is_bulgarian_split_squat(exercise)


def _isometric_hold_sec(exercise: str) -> float | None:
    low = exercise.lower()
    if not any(kw in low for kw in _ISO_HOLD_KWS):
        return None
    m = _ISO_SEC_RE.search(exercise)
    if not m:
        return None
    sec = int(m.group(1))
    return float(sec) if sec > 0 else None


_DUAL_DUMBBELL_KWS = ("双哑铃", "双手哑铃", "两只哑铃", "double dumbbell", "dual dumbbell")
_SINGLE_DUMBBELL_EXCL = ("单臂", "单手", "单哑铃", "single-arm", "one-arm", "高脚杯", "goblet")
_SINGLE_HAND_LOAD_KWS = ("单哑铃", "单手", "单臂", "single dumbbell", "single-arm", "one-arm")


def _is_dual_dumbbell(exercise: str) -> bool:
    low = exercise.lower()
    if any(ex in low for ex in _SINGLE_DUMBBELL_EXCL):
        return False
    return any(kw in low for kw in _DUAL_DUMBBELL_KWS)


def _is_single_hand_dumbbell(exercise: str) -> bool:
    low = exercise.lower()
    return any(kw in low for kw in _SINGLE_HAND_LOAD_KWS)


def _build_strength_step(
    order: int,
    it: StrengthSet,
    mapping: Any,
    *,
    desc: str,
    end_cond: dict[str, Any],
    end_val: float,
) -> dict[str, Any]:
    step: dict[str, Any] = {
        "type": "ExecutableStepDTO",
        "stepOrder": order,
        "stepType": _step_type_dto("interval"),
        "endCondition": dict(end_cond),
        "endConditionValue": end_val,
        "targetType": dict(_NO_TARGET),
        "category": mapping.garmin_category,
        "description": desc,
    }
    if mapping.garmin_exercise_name:
        step["exerciseName"] = mapping.garmin_exercise_name
    if it.load_kg is not None and float(it.load_kg) > 0:
        mult = 2.0 if _is_dual_dumbbell(it.exercise) else 1.0
        step["weightValue"] = round(float(it.load_kg) * mult, 2)
        step["weightUnit"] = dict(_WEIGHT_UNIT_KG)
    return step


def _rest_step(order: int, duration_sec: float, description: str) -> dict[str, Any]:
    return {
        "type": "ExecutableStepDTO",
        "stepOrder": order,
        "stepType": _step_type_dto("rest"),
        "endCondition": dict(_COND_TIME),
        "endConditionValue": float(duration_sec),
        "targetType": dict(_NO_TARGET),
        "description": description,
    }


def _strength_repeat_group(order: int, it: StrengthSet) -> dict[str, Any]:
    """构造 Garmin 原生力量 RepeatGroupDTO（reps/等长计时、单双侧拆分与换侧休息、kg 与组休）。"""
    mapping = map_exercise(it.exercise)
    hold_sec = _isometric_hold_sec(it.exercise)
    end_cond = _COND_TIME if hold_sec is not None else _COND_REPS
    end_val = hold_sec if hold_sec is not None else float(max(1, int(it.reps)))

    children: list[dict[str, Any]] = []
    if _is_per_side(it.exercise):
        if _is_bulgarian_split_squat(it.exercise):
            switch_sec = 60.0
        else:
            switch_sec = (
                float(min(15, max(10, int(it.rest_sec) // 4))) if it.rest_sec > 0 else 15.0
            )
        children.append(_build_strength_step(
            order + 1, it, mapping,
            desc=f"{it.exercise}（左侧）", end_cond=end_cond, end_val=end_val,
        ))
        children.append(_rest_step(order + 2, switch_sec, "换侧过渡休息"))
        children.append(_build_strength_step(
            order + 3, it, mapping,
            desc=f"{it.exercise}（右侧）", end_cond=end_cond, end_val=end_val,
        ))
    else:
        children.append(_build_strength_step(
            order + 1, it, mapping, desc=it.exercise, end_cond=end_cond, end_val=end_val
        ))

    if it.rest_sec > 0:
        children.append(_rest_step(order + len(children) + 1, float(it.rest_sec), "组间休息"))

    if it.load_kg:
        if _is_dual_dumbbell(it.exercise):
            total_kg = round(float(it.load_kg) * 2.0, 2)
            wt_txt = f" @{it.load_kg:g}kg/只（合重{total_kg:g}kg）"
        elif _is_single_hand_dumbbell(it.exercise):
            wt_txt = f" @{it.load_kg:g}kg/只"
        else:
            wt_txt = f" @{it.load_kg:g}kg"
    else:
        wt_txt = " 自重"
    label = f"{it.exercise} {it.sets}×{it.reps}{wt_txt}"
    return {
        "type": "RepeatGroupDTO",
        "stepOrder": order,
        "stepType": _step_type_dto("repeat"),
        "numberOfIterations": max(1, int(it.sets)),
        "workoutSteps": children,
        "smartRepeat": False,
        "description": label,
    }


_GLOBAL_NOTE_RE = re.compile(r"（[^）]*各[^）]*）$")
_TIMED_SET_RE = re.compile(r"\d+\s*(?:s|sec|秒)\s*[×xX]", re.IGNORECASE)
_AUX_REPS_RE = re.compile(r"[×xX]\s*(\d+)\s*(/\s*侧|每侧)?")


def _attach_exercise_mapping(step: dict[str, Any], name: str, *, is_stretch: bool) -> None:
    if not name.strip():
        return
    clean = _GLOBAL_NOTE_RE.sub("", name.strip()).strip()
    mapping = map_exercise(clean or name, is_stretch=is_stretch)
    step["category"] = mapping.garmin_category
    if mapping.garmin_exercise_name:
        step["exerciseName"] = mapping.garmin_exercise_name


def _aux_rep_step(order: int, kind: str, part: str, reps: int, desc: str) -> dict[str, Any]:
    st: dict[str, Any] = {
        "type": "ExecutableStepDTO",
        "stepOrder": order,
        "stepType": _step_type_dto(kind),
        "endCondition": dict(_COND_REPS),
        "endConditionValue": float(reps),
        "targetType": dict(_NO_TARGET),
        "description": desc,
    }
    _attach_exercise_mapping(st, part, is_stretch=False)
    return st


def _strength_aux_steps(
    start_order: int, kind: str, step_dict: dict[str, Any]
) -> list[dict[str, Any]]:
    """把力量课 RAMP 热身与练后拉伸拆分为带 Garmin 官方动作键的步骤（热身按次数，拉伸按时间）。"""
    raw_name = str(step_dict.get("name") or "").strip()
    total_sec = max(30, int(step_dict.get("duration_sec") or 120))
    is_stretch = kind == "cooldown"

    body = raw_name
    for sep in ("：", ":"):
        if sep in body:
            body = body.split(sep, 1)[1].strip()
            break
    parts = [p.strip() for p in body.split("+") if p.strip()]

    if len(parts) <= 1:
        st = _step_from_dict(start_order, kind, step_dict, allow_dist=False)
        _attach_exercise_mapping(st, raw_name, is_stretch=is_stretch)
        return [st]

    base = max(30, total_sec // len(parts))
    cur_order = start_order
    out: list[dict[str, Any]] = []
    for idx, part in enumerate(parts):
        rep_m = (
            None
            if (is_stretch or _TIMED_SET_RE.search(part))
            else _AUX_REPS_RE.search(part)
        )
        if rep_m and int(rep_m.group(1)) > 0:
            reps = int(rep_m.group(1))
            if rep_m.group(2):
                out.append(_aux_rep_step(cur_order, kind, part, reps, f"{part}（左侧）"))
                out.append(_aux_rep_step(cur_order + 1, kind, part, reps, f"{part}（右侧）"))
                cur_order += 2
            else:
                out.append(_aux_rep_step(cur_order, kind, part, reps, part))
                cur_order += 1
            continue

        dur = (
            total_sec - base * (len(parts) - 1)
            if idx == len(parts) - 1 and total_sec >= 30 * len(parts)
            else base
        )
        st = _step(cur_order, kind, part, duration_sec=dur)
        _attach_exercise_mapping(st, part, is_stretch=is_stretch)
        out.append(st)
        cur_order += 1
    return out


def _next_order(steps: list[dict[str, Any]]) -> int:
    if not steps:
        return 1
    last = steps[-1]
    nested = last.get("workoutSteps") if isinstance(last.get("workoutSteps"), list) else []
    max_ord = int(last.get("stepOrder") or len(steps))
    for ch in nested:
        max_ord = max(max_ord, int(ch.get("stepOrder") or 0))
    return max_ord + 1


def to_garmin_workout(session: TrainingSession) -> dict[str, Any]:
    """把 ``TrainingSession`` 转换为 Garmin 课程 JSON（支持间歇重复组、原生力量组与精确靶区）。"""
    steps: list[dict[str, Any]] = []
    for s in session.warmup:
        if session.sport == Sport.STRENGTH:
            steps.extend(_strength_aux_steps(_next_order(steps), "warmup", s))
        else:
            steps.append(_step_from_dict(_next_order(steps), "warmup", s, allow_dist=False))

    main_items = list(session.main)
    if session.sport == Sport.STRENGTH and session.strength:
        for it in session.strength:
            steps.append(_strength_repeat_group(_next_order(steps), it))
    else:
        for s in main_items:
            if isinstance(s.get("repeat"), int) and s.get("repeat", 0) >= 2 and s.get("steps"):
                steps.append(
                    _repeat_group(_next_order(steps), int(s["repeat"]), list(s["steps"]))
                )
            else:
                steps.append(
                    _step_from_dict(
                        _next_order(steps), _norm_kind(s.get("kind"), "main"), s, allow_pace=True
                    )
                )

    for s in session.cooldown:
        if session.sport == Sport.STRENGTH:
            steps.extend(_strength_aux_steps(_next_order(steps), "cooldown", s))
        else:
            steps.append(_step(
                _next_order(steps), "cooldown", s.get("name"), duration_sec=s.get("duration_sec")
            ))

    if not steps:
        steps.append(_step(1, "main", session.name, duration_sec=(session.duration_min or 30) * 60))

    sport = SPORT_TYPE[session.sport]
    return {
        "workoutName": session.name,
        "description": session.name,
        "sportType": sport,
        "estimatedDurationInSecs": estimate_duration_sec(session),
        "workoutSegments": [{"segmentOrder": 1, "sportType": sport, "workoutSteps": steps}],
    }


def _ratio_sec(total_sec: int, ratio: float, lo: int, hi: int) -> int:
    return max(lo, min(hi, int(round(total_sec * ratio))))


def _presc_step(name: str, duration_sec: int, hr_zone: int | None = None) -> dict:
    out: dict = {"name": name, "duration_sec": int(duration_sec)}
    if hr_zone is not None:
        out["hr_zone"] = hr_zone
    return out


def fallback_steps(ts: TrainingSession) -> tuple[list[dict], list[dict], list[dict]]:
    """按运动类型 / 时长 / 目标区间合成 热身/主项/放松（确定性，无 IO）。"""
    sport = ts.sport.value
    zone = zone_int(ts.target_hr_zone)
    total_sec = (ts.duration_min or 0) * 60
    warm_sec = _ratio_sec(
        total_sec, rr.PRESCRIPTION_WARMUP_RATIO,
        rr.PRESCRIPTION_WARMUP_MIN_SEC, rr.PRESCRIPTION_WARMUP_MAX_SEC,
    )
    cool_sec = _ratio_sec(
        total_sec, rr.PRESCRIPTION_COOLDOWN_RATIO,
        rr.PRESCRIPTION_COOLDOWN_MIN_SEC, rr.PRESCRIPTION_COOLDOWN_MAX_SEC,
    )
    main_sec = max(600, total_sec - warm_sec - cool_sec)

    if sport == Sport.MOBILITY.value:
        warmup = [{"name": "腹式三腔呼吸与颈肩胸椎灵活性", "duration_sec": warm_sec}]
        cooldown = [{"name": "静息呼吸与全身放松", "duration_sec": cool_sec}]
    else:
        warm_kind, cool_kind = (
            ("strength", "strength") if sport == Sport.STRENGTH.value
            else (
                ("indoor_cardio", "indoor_cardio") if sport == Sport.INDOOR_CARDIO.value
                else ("run_interval" if (zone is not None and zone >= 3) else "run_easy", "running")
            )
        )
        warmup = build_ramp_warmup(warm_kind, total_sec=warm_sec)
        cooldown = build_static_cooldown(cool_kind, total_sec=cool_sec)

    if sport == Sport.STRENGTH.value:
        blocks = max(1, main_sec // (rr.PRESCRIPTION_STRENGTH_SETS * 60))
        main = [
            _presc_step(
                f"{ex} {rr.PRESCRIPTION_STRENGTH_SETS}×{rr.PRESCRIPTION_STRENGTH_REPS}",
                rr.PRESCRIPTION_STRENGTH_SETS * 60,
            )
            for ex in rr.PRESCRIPTION_STRENGTH_EXERCISES[: min(blocks, 4)]
        ]
    else:
        main_name = rr.PRESCRIPTION_MAIN_NAMES.get(sport, rr.PRESCRIPTION_MAIN_NAMES["running"])
        main = [_presc_step(main_name, main_sec, zone)]

    return warmup, main, cooldown


def fallback_strength(ts: TrainingSession) -> list[StrengthSet]:
    """力量日兜底力量组：组×次固定，负荷留空由用户按能力填写。"""
    return [
        StrengthSet(
            exercise=ex, sets=rr.PRESCRIPTION_STRENGTH_SETS, reps=rr.PRESCRIPTION_STRENGTH_REPS,
            load_kg=None, rest_sec=rr.PRESCRIPTION_STRENGTH_REST_SEC,
        )
        for ex in rr.PRESCRIPTION_STRENGTH_EXERCISES
    ]


def complete_steps(ts: TrainingSession) -> TrainingSession:
    """补齐缺失的处方步骤（保留 LLM 已有块，仅力量日补齐 strength 与防失眠提示）。"""
    warmup, main, cooldown = fallback_steps(ts)
    missing = not (ts.warmup and ts.main and ts.cooldown)
    strength = (
        fallback_strength(ts)
        if (ts.strength is None and ts.sport == Sport.STRENGTH)
        else ts.strength
    )

    if not missing and strength == ts.strength:
        if ts.sport == Sport.STRENGTH and not ts.rationale:
            return ts.model_copy(update={"rationale": rr.STRENGTH_ANTI_INSOMNIA_NOTE})
        return ts

    base_rationale = ts.rationale or (
        rr.PRESCRIPTION_FALLBACK_RATIONALE if missing else rr.PRESCRIPTION_LLM_RATIONALE
    )
    if ts.sport == Sport.STRENGTH and rr.STRENGTH_LATEST_END_TIME not in base_rationale:
        base_rationale = f"{base_rationale} {rr.STRENGTH_ANTI_INSOMNIA_NOTE}"

    return ts.model_copy(
        update={
            "warmup": ts.warmup or warmup,
            "main": ts.main or main,
            "cooldown": ts.cooldown or cooldown,
            "strength": strength,
            "rationale": base_rationale,
        }
    )
