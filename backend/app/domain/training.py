"""运动训练详情纯计算（无 IO）：展示风格/模板、指标格式化、心率/分段/力量时间轴与肌群视图。"""

from __future__ import annotations

from app.domain.strength import catalog, exercises, notes
from app.domain.strength import muscles as muscles_mod

# typeKey -> (中文 label, Emoji, 日历标识色, 详情模板)
_ACTIVITY_STYLES: dict[str, tuple[str, str, str, str]] = {
    "running": ("跑步", "🏃", "#FF5A1F", "running"),
    "indoor_cardio": ("室内有氧", "🚴", "#10B981", "indoor_cardio"),
    "hiit": ("HIIT", "🔥", "#F43F5E", "hiit"),
    "strength_training": ("力量训练", "🏋️", "#7C3AED", "strength"),
    "lap_swimming": ("游泳", "🏊", "#06B6D4", "swimming"),
    "walking": ("步行", "🚶", "#3B82F6", "other"),
    "hiking": ("徒步", "🥾", "#65A30D", "other"),
    "meditation": ("冥想", "🧘", "#A855F7", "other"),
    "breathwork": ("呼吸训练", "🌬️", "#0284C7", "other"),
}
_NEUTRAL = ("🏅", "#94A3B8", "other")
_UNSUPPORTED = "该运动不支持"

_EFFECT_LABELS: dict[str, str] = {
    "AEROBIC_BASE": "有氧基础",
    "TEMPO": "节奏",
    "UNKNOWN": "未知",
    "ANAEROBIC_CAPACITY": "无氧能力",
    "RECOVERY": "恢复",
    "LACTATE_THRESHOLD": "乳酸阈值",
}
_AEROBIC_ZH: dict[str, str] = {
    "NO_AEROBIC_BENEFIT": "无有氧收益",
    "MINOR_AEROBIC_BENEFIT": "轻微有氧收益",
    "RECOVERY": "恢复",
    "MAINTAINING_AEROBIC_BASE": "维持有氧基础",
    "IMPROVING_AEROBIC_BASE": "提升有氧基础",
    "MAINTAINING_AEROBIC_FITNESS": "维持有氧体能",
    "IMPROVING_AEROBIC_FITNESS": "提升有氧体能",
    "IMPROVING_AEROBIC_ENDURANCE": "提升有氧耐力",
    "MAINTAINING_TEMPO": "维持节奏能力",
    "IMPACTING_TEMPO": "影响节奏能力",
    "HIGHLY_IMPACTING_TEMPO": "显著影响节奏能力",
    "MAINTAINING_LACTATE_THRESHOLD": "维持乳酸阈值",
    "IMPROVING_LACTATE_THRESHOLD": "提升乳酸阈值",
    "HIGHLY_IMPROVING_LACTATE_THRESHOLD": "显著提升乳酸阈值",
}
_ANAEROBIC_ZH: dict[str, str] = {
    "NO_ANAEROBIC_BENEFIT": "无无氧收益",
    "MINOR_ANAEROBIC_BENEFIT": "轻微无氧收益",
    "MAINTAINING_ANAEROBIC_BASE": "维持无氧基础",
}
_LAP_INTENSITY_ZH: dict[str, str] = {
    "active": "主动段",
    "warmup": "热身",
    "cooldown": "放松",
    "interval": "间歇",
    "recovery": "恢复",
}
_SWIM_STROKE_ZH: dict[str, str] = {
    "freestyle": "自由泳",
    "backstroke": "仰泳",
    "breaststroke": "蛙泳",
    "butterfly": "蝶泳",
    "mixed": "混合泳",
    "drill": "技术练习",
}


def _pos_num(v: object) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or float(v) <= 0:
        return None
    return float(v)


def _first(value: object) -> object:
    return value[0] if isinstance(value, (list, tuple)) and value else value


def template_of(type_key: str) -> str:
    return _ACTIVITY_STYLES.get(str(type_key or ""), (None, None, None, "other"))[3]


def style_of(type_key: str) -> dict:
    key = str(type_key or "")
    if key in _ACTIVITY_STYLES:
        label, emoji, color, template = _ACTIVITY_STYLES[key]
    else:
        label, (emoji, color, template) = key, _NEUTRAL
    return {"label": label, "emoji": emoji, "color": color, "template": template}


def format_pace(min_per_km: float | None) -> str | None:
    if (v := _pos_num(min_per_km)) is None:
        return None
    minutes, seconds = divmod(round(v * 60), 60)
    return f"{minutes}'{seconds:02d}\"/km"


def format_duration(seconds: float | None) -> str | None:
    if (v := _pos_num(seconds)) is None:
        return None
    hours, rem = divmod(round(v), 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def format_distance_km(meters: float | None) -> str | None:
    if (v := _pos_num(meters)) is None:
        return None
    return f"{v / 1000.0:.2f} km"


def _message_zh(raw: object, table: dict[str, str]) -> str | None:
    if not isinstance(raw, str) or not raw:
        return None
    prefix, _, tail = raw.rpartition("_")
    key = prefix if tail.isdigit() else raw
    return table.get(key, key.replace("_", " ").lower())


def training_effect(payload: dict) -> dict:
    label = payload.get("trainingEffectLabel")
    return {
        "label": _EFFECT_LABELS.get(label, label or "未知"),
        "label_raw": label,
        "aerobic": _message_zh(payload.get("aerobicTrainingEffectMessage"), _AEROBIC_ZH),
        "anaerobic": _message_zh(payload.get("anaerobicTrainingEffectMessage"), _ANAEROBIC_ZH),
    }


def build_hr_series(records: list[dict]) -> list[dict]:
    """逐秒 FIT ``record`` → 时间—心率折线图数据（缺失保留 ``None`` 不补 0）。"""
    return [
        {
            "t": row.get("timestamp"),
            "hr": (
                hr
                if isinstance(hr := row.get("heart_rate"), (int, float))
                and not isinstance(hr, bool)
                else None
            ),
        }
        for row in records
    ]


def build_segments(laps: list[dict]) -> list[dict]:
    out: list[dict] = []
    for i, lap in enumerate(laps, 1):
        intensity = lap.get("intensity")
        dur = lap.get("total_timer_time")
        if dur is None:
            dur = lap.get("total_elapsed_time")
        out.append({
            "index": i,
            "label": _LAP_INTENSITY_ZH.get(intensity, "分段"),
            "intensity": intensity,
            "duration_sec": round(float(dur or 0.0), 1),
            "distance_m": round(float(lap.get("total_distance") or 0.0), 1),
            "avg_hr": lap.get("avg_heart_rate"),
            "max_hr": lap.get("max_heart_rate"),
        })
    return out


def build_strength_timeline(fit_sets: list[dict]) -> dict:
    """FIT ``set`` → 力量训练时间轴（active 组 + rest 秒数 + 正式动作统计）。"""
    moves = notes.load_moves()
    segments: list[dict] = []
    active_sec = rest_sec = 0.0
    formal: set[str] = set()

    for row in sorted(fit_sets, key=lambda r: str(r.get("start_time") or "9999")):
        set_type = row.get("set_type")
        duration = float(row.get("duration") or 0.0)
        if set_type == "rest":
            rest_sec += duration
            segments.append({"kind": "rest", "duration_sec": round(duration)})
            continue
        if set_type != "active":
            continue

        raw_cat = _first(row.get("category"))
        cat = str(raw_cat or "").upper() or "UNKNOWN"
        sub = notes.decode_sub(raw_cat, _first(row.get("category_subtype")))
        key = f"{cat}/{sub}"
        segment: dict = {
            "kind": "exercise",
            "key": key,
            "name_zh": catalog.resolve_name_zh(key, moves),
            "duration_sec": round(duration),
        }
        if (reps := _pos_num(row.get("repetitions"))) is not None:
            segment["reps"] = int(reps)
        if (weight := float(row.get("weight") or 0.0)) > 0:
            segment["weight_kg"] = round(weight, 2)

        active_sec += duration
        segments.append(segment)
        if cat != "WARM_UP" and exercises.entry(key)["tier"] == exercises.TIER_COUNTED:
            formal.add(key)

    return {
        "segments": segments,
        "active_seconds": round(active_sec, 1),
        "rest_seconds": round(rest_sec, 1),
        "formal_exercise_count": len(formal),
        "formal_exercises": sorted(formal),
    }


def build_metrics(payload: dict, template: str) -> list[dict]:
    """按模板构建指标表格（室内有氧/HIIT 的距离与配速明确标注「该运动不支持」）。"""
    if template in ("indoor_cardio", "hiit"):
        items = [
            ("训练时长", format_duration(payload.get("duration"))),
            ("距离", _UNSUPPORTED),
            ("平均配速", _UNSUPPORTED),
            ("最佳配速", _UNSUPPORTED),
        ]
    else:
        items = [
            ("训练时长", format_duration(payload.get("duration"))),
            ("距离", format_distance_km(payload.get("distance"))),
            ("平均配速", format_pace(payload.get("averagePaceMinPerKm"))),
            ("最佳配速", format_pace(payload.get("maxPaceMinPerKm"))),
        ]
    avg_hr, max_hr = payload.get("averageHR"), payload.get("maxHR")
    if avg_hr is not None or max_hr is not None:
        items.append((
            "平均心率 / 最高心率（bpm）",
            f"{avg_hr if avg_hr is not None else '—'} / {max_hr if max_hr is not None else '—'}",
        ))
    return [{"label": k, "value": v} for k, v in items if v is not None]


def build_muscle_views(segments: list[dict]) -> dict:
    """力量时间轴动作 → 肌群表格 + 17 个官方分区高亮。"""
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for seg in segments:
        if seg.get("kind") == "exercise" and (key := seg.get("key")) and key not in seen:
            seen.add(key)
            pairs.append((key, str(seg.get("name_zh") or key)))

    rows = muscles_mod.aggregate(pairs)
    primary = {r.muscle.code for r in rows if r.primary_moves}
    secondary = {r.muscle.code for r in rows if r.secondary_moves}
    return {
        "muscle_table": [
            {
                "code": r.muscle.code,
                "zh": r.muscle.zh,
                "en": r.muscle.en,
                "primary_moves": list(r.primary_moves),
                "secondary_moves": list(r.secondary_moves),
            }
            for r in rows
        ],
        "muscles": [
            {
                "code": m.code,
                "zh": m.zh,
                "en": m.en,
                "level": (
                    "primary"
                    if m.code in primary
                    else ("secondary" if m.code in secondary else "none")
                ),
            }
            for m in muscles_mod.official_muscles()
        ],
    }


def build_swimming(payload: dict, lengths: list[dict]) -> dict:
    """游泳专属指标（泳池长度按官方 ``unitOfPoolLength.factor`` 换算为米）。"""
    unit = payload.get("unitOfPoolLength")
    factor = float(unit.get("factor") or 100.0) if isinstance(unit, dict) else 100.0
    pool = _pos_num(payload.get("poolLength"))
    pool_m = round(pool / factor, 1) if (pool is not None and factor > 0) else None

    stroke_types: list[str] = []
    length_rows: list[dict] = []
    for row in lengths:
        stroke = row.get("swim_stroke")
        if stroke and stroke not in stroke_types:
            stroke_types.append(stroke)
        length_rows.append({
            "stroke": _SWIM_STROKE_ZH.get(stroke, stroke),
            "duration_sec": round(float(row.get("total_elapsed_time") or 0.0), 1),
            "strokes": row.get("total_strokes"),
            "avg_speed": row.get("avg_speed"),
            "length_type": row.get("length_type"),
        })
    return {
        "distance_m": payload.get("distance"),
        "pool_length_m": pool_m,
        "strokes": payload.get("strokes"),
        "active_lengths": payload.get("activeLengths"),
        "average_swolf": payload.get("averageSwolf"),
        "stroke_types": [_SWIM_STROKE_ZH.get(s, s) for s in stroke_types],
        "lengths": length_rows,
    }
