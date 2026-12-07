"""力量训练动作清单与原始负荷（volume load 统一形式）。

清单的作用（2026-10-20 用户确认）
--------------------------------
与 Garmin 同步力量活动时，`summarizedExerciseSets` 会不断出现**新动作**。
清单让每条动作的归属显式可查：

- ``tier``：``counted`` 计入 / ``excluded`` 剔除（热身拉伸）/ ``pending`` 待定（不计入）
- ``mode``：``machine`` / ``bodyweight`` / ``isometric`` / ``none``
- ``bw_factor``：自重动作的体重比例（**逐动作小类**，不按大类共用）
- ``iso_factor``：等长动作的相对强度系数

新动作默认 ``pending``（不计入）并进报告，等补口径后才计入——对应需求
「缺少关键字段时不得假定已获得完整负荷」。

单位（已用用户手写 notes 三组零例外验证，2026-10-19）
--------------------------------------------------
| 字段 | 原值 | 实际 | 换算 |
|---|---|---|---|
| ``maxWeight`` | 13000 | 13 kg | ÷1000（克） |
| ``volume`` | 299000 | 299 kg·reps | ÷1000（克×次） |

原始负荷口径（用户 2026-10-20 确认）
------------------------------------
| 场景 | 公式 |
|---|---|
| 器械（``volume>0``） | ``volume / 1000`` —— Garmin 已算好的 kg·reps |
| 自重（``reps>0``） | ``reps × 体重kg × bw_factor``（``reps`` 已是总次数） |
| 静力（``reps=0``） | ``秒 × 体重kg × iso_factor ÷ 3``（duration 已含全部组，不乘组数） |

静力用「机械功当量」：一次重复的向心+离心约 3 秒，故 3 秒等长 ≈ 1 次重复的机械功。
**不表述为折算成次数**（需求 4.2 禁止「虚构成动态重复次数」）。
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.domain.strength import muscles as muscle_mod

DATA_DIR = Path(__file__).parent
EXERCISES_PATH = DATA_DIR / "exercises.json"

TIER_COUNTED = "counted"
TIER_EXCLUDED = "excluded"
TIER_PENDING = "pending"

MODE_MACHINE = "machine"
MODE_BODYWEIGHT = "bodyweight"
MODE_ISOMETRIC = "isometric"
MODE_NONE = "none"

DEFAULT_TIER = TIER_PENDING
DEFAULT_MODE = MODE_NONE

# 静力 → kg·reps 的机械功当量：3 秒等长 ≈ 1 次重复
ISOMETRIC_SEC_PER_REP = 3.0

FORMULA = "strength_iwvl_v3"
UNIT = "iwvl"
LEGACY_FORMULA = "strength_volume_v2"
LEGACY_UNIT = "kg_reps"

_NSCA_REPS_PCT_1RM: tuple[tuple[int, float], ...] = (
    (1, 1.00),
    (2, 0.95),
    (3, 0.93),
    (4, 0.90),
    (5, 0.87),
    (6, 0.85),
    (8, 0.80),
    (10, 0.75),
    (12, 0.70),
    (15, 0.65),
    (20, 0.60),
    (25, 0.55),
)


def _infer_ri_from_reps(reps_per_set: float) -> float:
    if reps_per_set <= 1.0:
        return 0.95
    for r_max, pct in _NSCA_REPS_PCT_1RM:
        if reps_per_set <= r_max:
            return pct
    return 0.50


def _omega_rir(rir: float | None) -> float:
    if rir is None:
        return 1.00
    r = float(rir)
    if r <= 0.0:
        return 1.20
    if r <= 1.0:
        return 1.10
    if r <= 3.0:
        return 1.00
    return 0.80


def _key_of(category: str, sub_category: str | None) -> str:
    cat = str(category or "").strip()
    sub = str(sub_category or "").strip()
    return f"{cat}/{sub}" if sub else f"{cat}/"


_COMPOUND_CATEGORIES: frozenset[str] = frozenset(
    {
        "BENCH_PRESS",
        "SQUAT",
        "DEADLIFT",
        "ROW",
        "SHOULDER_PRESS",
        "LUNGE",
        "PULL_UP",
        "PUSH_UP",
        "HIP_RAISE",
    }
)


def is_compound_key(key: str, item: dict[str, Any] | None = None) -> bool:
    """判断力量动作是否属于复合多关节动作（允许计算 e1RM）。"""
    if item and "is_compound" in item and item["is_compound"] is not None:
        return bool(item["is_compound"])
    cat = str(key or "").split("/", 1)[0].strip().upper()
    return cat in _COMPOUND_CATEGORIES


@lru_cache(maxsize=1)
def _load() -> dict[str, dict[str, Any]]:
    if not EXERCISES_PATH.exists():
        return {}
    doc = json.loads(EXERCISES_PATH.read_text(encoding="utf-8"))
    out: dict[str, dict[str, Any]] = {}
    for key, value in (doc.get("exercises") or {}).items():
        if not isinstance(value, dict):
            continue
        out[key] = {
            "tier": value.get("tier", DEFAULT_TIER),
            "mode": value.get("mode", DEFAULT_MODE),
            "bw_factor": float(value.get("bw_factor") or 0.0),
            "iso_factor": float(value.get("iso_factor") or 0.0),
            "is_compound": is_compound_key(key, value),
            "e1rm_weight_multiplier": float(value.get("e1rm_weight_multiplier") or 1.0),
            "e1rm_include_bw": bool(value.get("e1rm_include_bw", False)),
            "e1rm_bw_factor": float(
                value.get("e1rm_bw_factor") or value.get("bw_factor") or 0.0
            ),
            "why": value.get("why", ""),
        }
    return out


def entry(key: str) -> dict[str, Any]:
    """该动作的归属；清单外返回 ``pending``（不计入）。"""
    return _load().get(
        key,
        {
            "tier": DEFAULT_TIER,
            "mode": DEFAULT_MODE,
            "bw_factor": 0.0,
            "iso_factor": 0.0,
            "is_compound": is_compound_key(key),
            "e1rm_weight_multiplier": 1.0,
            "e1rm_include_bw": False,
            "e1rm_bw_factor": 0.0,
            "why": "清单未登记，默认待定不计入",
        },
    )


def classify(sets: list[dict]) -> list[dict]:
    """给每个 ``summarizedExerciseSets`` 条目附上 ``exercise_key`` / ``tier`` / ``mode``。"""
    for item in sets:
        key = _key_of(item.get("category"), item.get("subCategory"))
        info = entry(key)
        item["exercise_key"] = key
        item["tier"] = info["tier"]
        item["mode"] = info["mode"]
        item["bw_factor"] = info["bw_factor"]
        item["iso_factor"] = info["iso_factor"]
        item["e1rm_weight_multiplier"] = info["e1rm_weight_multiplier"]
        item["e1rm_include_bw"] = info["e1rm_include_bw"]
        item["e1rm_bw_factor"] = info["e1rm_bw_factor"]
    return sets


def effective_e1rm_load(
    item: dict[str, Any] | str,
    raw_weight_kg: float | None,
    body_weight_kg: float | None,
    *,
    max_single_dumbbell_kg: float = 9.5,
) -> tuple[float | None, bool, float]:
    """计算用于 e1RM 估算的等效负重口径 ``(ext_weight_kg, include_bw, bw_factor)``。

    - 自重类动作（``mode == bodyweight``）：沿用自重系数与附加负重；
    - 器械/自由重量动作：Garmin 实录重量已为动作实际总负重（含双哑铃总和或杠铃总重），
      ``e1rm_weight_multiplier`` 默认为 ``1.0``；仅当显式配置 ``> 1.0`` 且
      ``0 < raw_weight_kg <= max_single_dumbbell_kg`` 时才按倍率换算；
    - 负重深蹲类动作（``e1rm_include_bw=True``）：在外部总重基础上通过 ``estimate_e1rm``
      叠算自重基数（如 ``0.70 × 体重``）。
    """
    resolved = entry(item) if isinstance(item, str) else item
    mode = resolved.get("mode")
    raw_w = float(raw_weight_kg or 0.0)
    if mode == MODE_BODYWEIGHT:
        return raw_w, True, float(resolved.get("bw_factor") or 0.70)

    mult = float(resolved.get("e1rm_weight_multiplier") or 1.0)
    ext = raw_w
    if mult > 1.0 and 0.0 < ext <= float(max_single_dumbbell_kg):
        ext = round(ext * mult, 2)
    else:
        ext = round(ext, 2) if raw_weight_kg is not None else 0.0

    include_bw = bool(resolved.get("e1rm_include_bw", False))
    if include_bw and body_weight_kg is not None and body_weight_kg > 0:
        bw_f = float(resolved.get("e1rm_bw_factor") or 0.70)
        return ext, True, bw_f
    return (ext if raw_weight_kg is not None else None), False, 0.0


def unknown_keys(sets: list[dict]) -> list[dict]:
    """清单外的动作（含组数/次数/时长），供同步时报告。"""
    known = _load()
    agg: dict[str, dict[str, Any]] = {}
    for item in sets:
        key = _key_of(item.get("category"), item.get("subCategory"))
        if key in known:
            continue
        d = agg.setdefault(
            key,
            {
                "key": key,
                "category": item.get("category"),
                "sub_category": item.get("subCategory"),
                "sets": 0,
                "reps": 0,
                "duration_sec": 0.0,
                "volume": 0,
            },
        )
        d["sets"] += int(item.get("sets") or 0)
        d["reps"] += int(item.get("reps") or 0)
        d["duration_sec"] += float(item.get("duration") or 0) / 1000.0
        d["volume"] += int(item.get("volume") or 0)
    for d in agg.values():
        d["duration_sec"] = round(d["duration_sec"], 1)
    return sorted(agg.values(), key=lambda x: -x["sets"])


def estimate_load(
    sets: list[dict],
    body_weight_kg: float | None,
) -> tuple[float, dict[str, Any]]:
    """计算一次力量活动的原始负荷（kg·reps）与明细。

    **体重缺失时**：器械动作照常可算（用 Garmin volume）；
    自重/静力动作标记不可计算，**不用假体重顶上**。
    """
    body = float(body_weight_kg or 0.0)
    total = 0.0
    by_mode: dict[str, float] = {}
    excluded: dict[str, int] = {}
    not_computable: list[str] = []
    counted_sets = excluded_sets = 0

    for item in classify(list(sets)):
        key = item["exercise_key"]
        tier = item["tier"]
        mode = item["mode"]
        sets_n = int(item.get("sets") or 0)
        reps = int(item.get("reps") or 0)
        secs = float(item.get("duration") or 0) / 1000.0
        volume_g = float(item.get("volume") or 0)

        if tier != TIER_COUNTED:
            excluded[key] = excluded.get(key, 0) + sets_n
            excluded_sets += sets_n
            continue

        bw_f = float(item.get("bw_factor") or 0.0)
        if mode == MODE_MACHINE and volume_g > 0:
            value = volume_g / 1000.0
        elif (mode == MODE_BODYWEIGHT or (mode == MODE_MACHINE and bw_f > 0)) and reps > 0:
            if body <= 0:
                not_computable.append(f"{key}（缺体重，无法换算自重负荷）")
                continue
            # Garmin summarizedExerciseSets[].reps 已是该动作全部组的累计总次数，
            # 不再乘 sets_n（修复 S-1 重复乘组数导致自重负荷系统性高估问题）。
            value = reps * body * bw_f
        elif mode == MODE_ISOMETRIC and secs > 0:
            if body <= 0:
                not_computable.append(f"{key}（缺体重，无法换算等长负荷）")
                continue
            # Garmin 的 duration 是该动作的**累计**保持时间（含所有组），
            # 故不再乘 sets —— 否则会把组数重复计入。
            value = secs * body * float(item.get("iso_factor") or 0.0) / ISOMETRIC_SEC_PER_REP
        else:
            excluded[key] = excluded.get(key, 0) + sets_n
            excluded_sets += sets_n
            continue

        counted_sets += sets_n
        by_mode[mode] = by_mode.get(mode, 0.0) + value
        total += value

    detail: dict[str, Any] = {
        "formula": FORMULA,
        "unit": UNIT,
        "by_mode": {k: round(v, 1) for k, v in by_mode.items()},
        "counted_sets": counted_sets,
        "excluded_sets": excluded_sets,
        "excluded": dict(sorted(excluded.items())),
        "body_weight_kg": body or None,
        "isometric_sec_per_rep": ISOMETRIC_SEC_PER_REP,
    }
    if not_computable:
        detail["not_computable"] = not_computable
    return round(total, 1), detail


def compute_iwvl(
    sets: list[dict],
    body_weight_kg: float | None,
    *,
    e1rm_map: dict[str, float] | None = None,
) -> tuple[float, dict[str, Any]]:
    """计算强度加权容量负荷（``strength_iwvl_v3``）与 17 肌群有效硬组数。

    公式：``IWVL = Σ (W_eff × reps × (0.50 + 1.25 × RI^2) × ω_RIR)``，
    同时保留原始 ``tonnage`` 与 ``avg_ri``，并消费 ``muscles.lookup`` 统计有效硬组数。
    """
    body = float(body_weight_kg or 0.0)
    iwvl_total = 0.0
    tonnage_total = 0.0
    ri_weighted_reps = 0.0
    total_eff_reps = 0.0
    by_mode: dict[str, float] = {}
    excluded: dict[str, int] = {}
    not_computable: list[str] = []
    effective_hard_sets: dict[str, float] = {}
    counted_sets = excluded_sets = 0

    for item in classify(list(sets)):
        key = item["exercise_key"]
        tier = item["tier"]
        mode = item["mode"]
        sets_n = int(item.get("sets") or 0)
        reps = int(item.get("reps") or 0)
        secs = float(item.get("duration") or 0) / 1000.0
        volume_g = float(item.get("volume") or 0)

        if tier != TIER_COUNTED:
            excluded[key] = excluded.get(key, 0) + sets_n
            excluded_sets += sets_n
            continue

        bw_f = float(item.get("bw_factor") or 0.0)
        if mode == MODE_MACHINE and volume_g > 0 and reps > 0:
            tonnage = volume_g / 1000.0
            w_eff = tonnage / float(reps)
            eff_reps = float(reps)
        elif (mode == MODE_BODYWEIGHT or (mode == MODE_MACHINE and bw_f > 0)) and reps > 0:
            if body <= 0:
                not_computable.append(f"{key}（缺体重，无法换算自重负荷）")
                continue
            w_eff = body * bw_f
            added_g = float(item.get("maxWeight") or 0.0)
            if added_g > 0:
                w_eff += added_g / 1000.0
            eff_reps = float(reps)
            tonnage = w_eff * eff_reps
        elif mode == MODE_ISOMETRIC and secs > 0:
            if body <= 0:
                not_computable.append(f"{key}（缺体重，无法换算等长负荷）")
                continue
            w_eff = body * float(item.get("iso_factor") or 0.0)
            eff_reps = secs / ISOMETRIC_SEC_PER_REP
            tonnage = w_eff * eff_reps
        else:
            excluded[key] = excluded.get(key, 0) + sets_n
            excluded_sets += sets_n
            continue

        reps_per_set = eff_reps / max(1, sets_n)
        known_e1rm = (e1rm_map or {}).get(key)
        if known_e1rm and known_e1rm > 0:
            ri = max(0.25, min(1.05, w_eff / float(known_e1rm)))
        else:
            ri = _infer_ri_from_reps(reps_per_set)

        rir_raw = item.get("rir")
        omega_ri = 0.50 + 1.25 * (ri**2)
        omega_rir = _omega_rir(float(rir_raw) if rir_raw is not None else None)
        iwvl = tonnage * omega_ri * omega_rir

        counted_sets += sets_n
        tonnage_total += tonnage
        iwvl_total += iwvl
        ri_weighted_reps += ri * eff_reps
        total_eff_reps += eff_reps
        by_mode[mode] = by_mode.get(mode, 0.0) + iwvl

        if sets_n > 0 and (ri >= 0.60 or reps_per_set >= 12.0):
            hit = muscle_mod.lookup(key)
            for m in hit.primary:
                effective_hard_sets[m.code] = round(
                    effective_hard_sets.get(m.code, 0.0) + float(sets_n), 1
                )
            for m in hit.secondary:
                effective_hard_sets[m.code] = round(
                    effective_hard_sets.get(m.code, 0.0) + 0.5 * float(sets_n), 1
                )

    avg_ri = round(ri_weighted_reps / total_eff_reps, 3) if total_eff_reps > 0 else None
    detail: dict[str, Any] = {
        "formula": FORMULA,
        "unit": UNIT,
        "iwvl": round(iwvl_total, 1),
        "tonnage": round(tonnage_total, 1),
        "avg_ri": avg_ri,
        "effective_hard_sets": dict(sorted(effective_hard_sets.items())),
        "by_mode": {k: round(v, 1) for k, v in by_mode.items()},
        "counted_sets": counted_sets,
        "excluded_sets": excluded_sets,
        "excluded": dict(sorted(excluded.items())),
        "body_weight_kg": body or None,
        "isometric_sec_per_rep": ISOMETRIC_SEC_PER_REP,
    }
    if not_computable:
        detail["not_computable"] = not_computable
    return round(iwvl_total, 1), detail


def add_exercise(
    key: str,
    *,
    tier: str = TIER_COUNTED,
    mode: str = MODE_NONE,
    bw_factor: float = 0.0,
    iso_factor: float = 0.0,
    why: str = "用户补充",
) -> bool:
    """把新动作追加进清单；已存在则不动。"""
    if not key or "/" not in key:
        return False
    doc = json.loads(EXERCISES_PATH.read_text(encoding="utf-8"))
    exercises = doc.get("exercises") or {}
    if key in exercises:
        return False
    exercises[key] = {
        "tier": tier,
        "mode": mode,
        "bw_factor": bw_factor,
        "iso_factor": iso_factor,
        "why": why,
        "sets": 0,
        "reps": 0,
        "duration_sec": 0.0,
        "activities": 0,
    }
    doc["exercises"] = dict(sorted(exercises.items()))
    EXERCISES_PATH.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    _load.cache_clear()
    return True
