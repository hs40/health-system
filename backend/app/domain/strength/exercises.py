"""力量训练动作清单与 Volume Load（总吨位、17 肌群有效硬组数与 Contreras 8 模式计数）。

- 清单定义 ``tier`` (counted/excluded/pending)、``mode`` (machine/bodyweight/isometric/none)
  及逐动作 ``bw_factor`` / ``iso_factor`` / e1RM 负重换算参数；未登记动作默认 ``pending``。
- 单位：Garmin ``maxWeight`` (g) 与 ``volume`` (g·reps) 均 ÷1000 转为 kg；
  等长动作按 6 秒 ≈ 1 次机械功当量换算；单侧动作保留双倍换算。
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.domain.strength import muscles as muscle_mod
from sse.load.strength import compute_volume_load as sse_compute_volume_load
from sse.schemas import StrengthSetInput

DATA_DIR = Path(__file__).parent
EXERCISES_PATH = DATA_DIR / "exercises.json"

TIER_COUNTED, TIER_EXCLUDED, TIER_PENDING = "counted", "excluded", "pending"
MODE_MACHINE, MODE_BODYWEIGHT, MODE_ISOMETRIC, MODE_NONE = (
    "machine", "bodyweight", "isometric", "none"
)
DEFAULT_TIER, DEFAULT_MODE = TIER_PENDING, MODE_NONE

ISOMETRIC_SEC_PER_REP = 6.0
FORMULA, UNIT = "strength_volume_load_v3", "kg"
LEGACY_FORMULA, LEGACY_UNIT = "strength_volume_v2", "kg_reps"

_NSCA_REPS_PCT_1RM: tuple[tuple[int, float], ...] = (
    (1, 1.00), (2, 0.95), (3, 0.93), (4, 0.90), (5, 0.87), (6, 0.85),
    (8, 0.80), (10, 0.75), (12, 0.70), (15, 0.65), (20, 0.60), (25, 0.55),
)
_COMPOUND_CATEGORIES: frozenset[str] = frozenset({
    "BENCH_PRESS", "SQUAT", "DEADLIFT", "ROW", "SHOULDER_PRESS",
    "LUNGE", "PULL_UP", "PUSH_UP", "HIP_RAISE",
})
_CLASSIFY_FIELDS = (
    "tier", "mode", "bw_factor", "iso_factor",
    "e1rm_weight_multiplier", "e1rm_include_bw", "e1rm_bw_factor",
)
_CATEGORY_TO_PATTERN_8: dict[str, str] = {
    "BENCH_PRESS": "horizontal_push",
    "PUSH_UP": "horizontal_push",
    "FLY": "horizontal_push",
    "DIP": "horizontal_push",
    "ROW": "horizontal_pull",
    "SHOULDER_PRESS": "vertical_push",
    "LATERAL_RAISE": "vertical_push",
    "PULL_UP": "vertical_pull",
    "LAT_PULLDOWN": "vertical_pull",
    "SUSPENSION": "horizontal_pull",
    "SQUAT": "knee_dominant",
    "LUNGE": "knee_dominant",
    "LEG_PRESS": "knee_dominant",
    "DEADLIFT": "hip_dominant",
    "HIP_RAISE": "hip_dominant",
    "GOOD_MORNING": "hip_dominant",
    "LEG_CURL": "hip_dominant",
    "PLANK": "core_linear",
    "CRUNCH": "core_linear",
    "SIT_UP": "core_linear",
    "CORE": "core_linear",
    "CARRY": "core_lateral_rotary",
    "CHOP": "core_lateral_rotary",
    "ROTATION": "core_lateral_rotary",
}


def _infer_ri_from_reps(reps_per_set: float) -> float:
    if reps_per_set <= 1.0:
        return 0.95
    return next((pct for r_max, pct in _NSCA_REPS_PCT_1RM if reps_per_set <= r_max), 0.50)


def _key_of(category: str | None, sub_category: str | None) -> str:
    cat, sub = str(category or "").strip(), str(sub_category or "").strip()
    return f"{cat}/{sub}" if sub else f"{cat}/"


def _pattern_8_for(category: str | None, sub_category: str | None) -> str | None:
    cat = str(category or "").strip().upper()
    sub = str(sub_category or "").strip().upper()
    if "SIDE" in sub or "RUSSIAN_TWIST" in sub or "WOODCHOP" in sub or "ROTATION" in sub:
        return "core_lateral_rotary"
    return _CATEGORY_TO_PATTERN_8.get(cat)


def is_compound_key(key: str, item: dict[str, Any] | None = None) -> bool:
    if item and item.get("is_compound") is not None:
        return bool(item["is_compound"])
    return str(key or "").split("/", 1)[0].strip().upper() in _COMPOUND_CATEGORIES


@lru_cache(maxsize=1)
def _load() -> dict[str, dict[str, Any]]:
    if not EXERCISES_PATH.exists():
        return {}
    doc = json.loads(EXERCISES_PATH.read_text(encoding="utf-8"))
    out: dict[str, dict[str, Any]] = {}
    for key, v in (doc.get("exercises") or {}).items():
        if not isinstance(v, dict):
            continue
        out[key] = {
            "tier": v.get("tier", DEFAULT_TIER),
            "mode": v.get("mode", DEFAULT_MODE),
            "bw_factor": float(v.get("bw_factor") or 0.0),
            "iso_factor": float(v.get("iso_factor") or 0.0),
            "is_compound": is_compound_key(key, v),
            "e1rm_weight_multiplier": float(v.get("e1rm_weight_multiplier") or 1.0),
            "e1rm_include_bw": bool(v.get("e1rm_include_bw", False)),
            "e1rm_bw_factor": float(v.get("e1rm_bw_factor") or v.get("bw_factor") or 0.0),
            "why": v.get("why", ""),
        }
    return out


def entry(key: str) -> dict[str, Any]:
    return _load().get(key, {
        "tier": DEFAULT_TIER,
        "mode": DEFAULT_MODE,
        "bw_factor": 0.0,
        "iso_factor": 0.0,
        "is_compound": is_compound_key(key),
        "e1rm_weight_multiplier": 1.0,
        "e1rm_include_bw": False,
        "e1rm_bw_factor": 0.0,
        "why": "清单未登记，默认待定不计入",
    })


def classify(sets: list[dict]) -> list[dict]:
    for item in sets:
        key = _key_of(item.get("category"), item.get("subCategory"))
        info = entry(key)
        item["exercise_key"] = key
        for f in _CLASSIFY_FIELDS:
            item[f] = info[f]
    return sets


def effective_e1rm_load(
    item: dict[str, Any] | str,
    raw_weight_kg: float | None,
    body_weight_kg: float | None,
    *,
    max_single_dumbbell_kg: float = 9.5,
) -> tuple[float | None, bool, float]:
    """返回 e1RM 等效负重口径 ``(ext_weight_kg, include_bw, bw_factor)``。"""
    resolved = entry(item) if isinstance(item, str) else item
    raw_w = float(raw_weight_kg or 0.0)
    if resolved.get("mode") == MODE_BODYWEIGHT:
        return raw_w, True, float(resolved.get("bw_factor") or 0.70)

    mult = float(resolved.get("e1rm_weight_multiplier") or 1.0)
    if mult > 1.0 and 0.0 < raw_w <= float(max_single_dumbbell_kg):
        ext = round(raw_w * mult, 2)
    else:
        ext = round(raw_w, 2) if raw_weight_kg is not None else 0.0

    if bool(resolved.get("e1rm_include_bw", False)) and body_weight_kg and body_weight_kg > 0:
        return ext, True, float(resolved.get("e1rm_bw_factor") or 0.70)
    return (ext if raw_weight_kg is not None else None), False, 0.0


def unknown_keys(sets: list[dict]) -> list[dict]:
    known = _load()
    agg: dict[str, dict[str, Any]] = {}
    for item in sets:
        key = _key_of(item.get("category"), item.get("subCategory"))
        if key in known:
            continue
        d = agg.setdefault(key, {
            "key": key,
            "category": item.get("category"),
            "sub_category": item.get("subCategory"),
            "sets": 0,
            "reps": 0,
            "duration_sec": 0.0,
            "volume": 0,
        })
        d["sets"] += int(item.get("sets") or 0)
        d["reps"] += int(item.get("reps") or 0)
        d["duration_sec"] += float(item.get("duration") or 0) / 1000.0
        d["volume"] += int(item.get("volume") or 0)
    for d in agg.values():
        d["duration_sec"] = round(d["duration_sec"], 1)
    return sorted(agg.values(), key=lambda x: -x["sets"])


def compute_volume_load(
    sets: list[dict],
    body_weight_kg: float | None,
    *,
    e1rm_map: dict[str, float] | None = None,
) -> tuple[float, dict[str, Any]]:
    """计算力量训练 Volume Load（kg）、17 肌群有效硬组数与 Contreras 8 模式计数。"""
    body = float(body_weight_kg or 0.0)
    sse_inputs: list[StrengthSetInput] = []
    by_mode: dict[str, float] = {}
    excluded: dict[str, int] = {}
    not_computable: list[str] = []
    hard_sets: dict[str, float] = {}
    ri_weighted_reps = total_eff_reps = 0.0
    counted_sets = excluded_sets = 0

    for item in classify(list(sets)):
        key, tier, mode = item["exercise_key"], item["tier"], item["mode"]
        sets_n = int(item.get("sets") or 0)
        reps = int(item.get("reps") or 0)
        secs = float(item.get("duration") or 0) / 1000.0
        volume_g = float(item.get("volume") or 0)

        if tier != TIER_COUNTED:
            excluded[key] = excluded.get(key, 0) + sets_n
            excluded_sets += sets_n
            continue

        bw_f = float(item.get("bw_factor") or 0.0)
        unilateral = float(item.get("e1rm_weight_multiplier") or 1.0) > 1.0
        pattern_8 = _pattern_8_for(item.get("category"), item.get("subCategory"))

        if mode == MODE_MACHINE and volume_g > 0 and reps > 0:
            tonnage = volume_g / 1000.0
            ext_w = tonnage / float(reps)
            eff_reps = float(reps)
            reps_per_set = max(1, round(eff_reps / max(1, sets_n)))
            if bw_f > 0 and body > 0:
                w_eff = ext_w + body * bw_f
                exact_tonnage = w_eff * eff_reps
                s_in = StrengthSetInput(
                    exercise_id=key,
                    sets=sets_n,
                    reps=reps_per_set,
                    load_kg=ext_w,
                    is_bodyweight=True,
                    bodyweight_factor=bw_f,
                    unilateral=False,  # Garmin volume 与 reps 已含双侧总计
                    rir=item.get("rir"),
                    movement_pattern_8=pattern_8,
                )
            else:
                w_eff = ext_w
                exact_tonnage = tonnage
                s_in = StrengthSetInput(
                    exercise_id=key,
                    sets=sets_n,
                    reps=reps_per_set,
                    load_kg=ext_w,
                    unilateral=False,  # Garmin volume 已含双侧或实测总吨位
                    rir=item.get("rir"),
                    movement_pattern_8=pattern_8,
                )
        elif (mode == MODE_BODYWEIGHT or (mode == MODE_MACHINE and bw_f > 0)) and reps > 0:
            if body <= 0:
                not_computable.append(f"{key}（缺体重，无法换算自重负荷）")
                continue
            added_g = float(item.get("maxWeight") or 0.0)
            w_eff = body * bw_f + (added_g / 1000.0 if added_g > 0 else 0.0)
            eff_reps = float(reps)
            reps_per_set = max(1, round(eff_reps / max(1, sets_n)))
            s_in = StrengthSetInput(
                exercise_id=key,
                sets=sets_n,
                reps=reps_per_set,
                load_kg=added_g / 1000.0 if added_g > 0 else 0.0,
                is_bodyweight=True,
                bodyweight_factor=bw_f,
                unilateral=unilateral,
                rir=item.get("rir"),
                movement_pattern_8=pattern_8,
            )
            exact_tonnage = w_eff * eff_reps * (2.0 if unilateral else 1.0)
        elif mode == MODE_ISOMETRIC and secs > 0:
            if body <= 0:
                not_computable.append(f"{key}（缺体重，无法换算等长负荷）")
                continue
            iso_f = float(item.get("iso_factor") or 0.0)
            w_eff = body * iso_f
            eff_reps = secs / ISOMETRIC_SEC_PER_REP
            reps_per_set = max(1, round(eff_reps / max(1, sets_n)))
            s_in = StrengthSetInput(
                exercise_id=key,
                sets=sets_n,
                reps=reps_per_set,
                load_kg=0.0,
                duration_sec=secs / max(1, sets_n),
                is_bodyweight=True,
                bodyweight_factor=iso_f,
                rir=item.get("rir"),
                movement_pattern_8=pattern_8,
            )
            exact_tonnage = w_eff * eff_reps
        else:
            excluded[key] = excluded.get(key, 0) + sets_n
            excluded_sets += sets_n
            continue

        known_e1rm = (e1rm_map or {}).get(key)
        ri = (
            max(0.25, min(1.05, w_eff / float(known_e1rm)))
            if known_e1rm and known_e1rm > 0
            else _infer_ri_from_reps(eff_reps / max(1, sets_n))
        )
        s_in = s_in.model_copy(update={"ri": ri})
        sse_inputs.append(s_in)

        counted_sets += sets_n
        ri_weighted_reps += ri * eff_reps
        total_eff_reps += eff_reps
        by_mode[mode] = by_mode.get(mode, 0.0) + exact_tonnage

        if sets_n > 0 and (ri >= 0.60 or (eff_reps / max(1, sets_n)) >= 12.0):
            hit = muscle_mod.lookup(key)
            for grp, factor in ((hit.primary, 1.0), (hit.secondary, 0.5)):
                for m in grp:
                    hard_sets[m.code] = round(hard_sets.get(m.code, 0.0) + factor * sets_n, 1)

    sse_summary = sse_compute_volume_load(
        sse_inputs,
        body_mass_kg=body if body > 0 else None,
        isometric_sec_per_rep=ISOMETRIC_SEC_PER_REP,
    )
    tonnage_total = sum(by_mode.values()) if by_mode else sse_summary.volume_load_kg
    detail: dict[str, Any] = {
        "formula": FORMULA,
        "unit": UNIT,
        "volume_load_kg": round(tonnage_total, 1),
        "tonnage": round(tonnage_total, 1),
        "avg_ri": round(ri_weighted_reps / total_eff_reps, 3) if total_eff_reps > 0 else None,
        "effective_hard_sets": dict(sorted(hard_sets.items())),
        "effective_sets_total": sse_summary.effective_sets,
        "pattern_sets": sse_summary.pattern_sets,
        "by_mode": {k: round(v, 1) for k, v in by_mode.items()},
        "counted_sets": counted_sets,
        "excluded_sets": excluded_sets,
        "excluded": dict(sorted(excluded.items())),
        "body_weight_kg": body or None,
        "isometric_sec_per_rep": ISOMETRIC_SEC_PER_REP,
    }
    if not_computable:
        detail["not_computable"] = not_computable
    return round(tonnage_total, 1), detail
