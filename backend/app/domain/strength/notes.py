"""力量训练 Notes 生成（``strength-notes.js`` Python 移植，保持逐字对齐）。"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.domain.strength.catalog import resolve_name_zh

DATA_DIR = Path(__file__).parent
MOVES_PATH = DATA_DIR / "moves_zh.json"
CORRECTIONS_PATH = DATA_DIR / "corrections.json"

NOTES_HEADER = "力量明细："
NOTES_LIMIT_UPLOAD = 1024
NOTES_LIMIT_UPDATE = 2048
TITLE_LIMIT = 255
_INF = float("inf")


def _first(value: Any) -> Any:
    return value[0] if isinstance(value, (list, tuple)) and value else value


def _num(value: Any) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def js_number(value: Any) -> str:
    """JS ``String(number)`` 渲染：``4.0`` → ``"4"``，``4.5`` → ``"4.5"``。"""
    f = float(value)
    return str(int(f)) if f.is_integer() else repr(f)


def js_round(value: float) -> int:
    """JS ``Math.round``（.5 向上，不用银行家舍入）。"""
    return math.floor(value + 0.5)


def js_fixed_number(value: float, digits: int) -> str:
    """JS ``+(x).toFixed(digits)`` 等价实现（用二进制真值 ``Decimal(float)`` + HALF_UP）。"""
    fixed = Decimal(float(value)).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
    return js_number(float(fixed))


def prettify(name: Any) -> str:
    return str(name or "").lower().replace("_", " ")


def decode_sub(category: str | None, number: Any) -> str:
    """``category_subtype`` 整数 → 大写动作名（查官方 ``garmin_fit_sdk.Profile``）。"""
    if number is None or not category:
        return ""
    from garmin_fit_sdk import Profile

    table = Profile["types"].get(f"{category}_exercise_name") or {}
    try:
        name = table.get(int(number))
    except (TypeError, ValueError):
        return ""
    return str(name).upper() if name else ""


@lru_cache(maxsize=1)
def load_moves() -> dict[str, str]:
    return dict((json.loads(MOVES_PATH.read_text(encoding="utf-8"))).get("moves") or {})


@lru_cache(maxsize=1)
def load_corrections() -> dict[str, Any]:
    return json.loads(CORRECTIONS_PATH.read_text(encoding="utf-8"))


def data_fingerprints() -> dict[str, str]:
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()[:16]
        for p in (MOVES_PATH, CORRECTIONS_PATH)
    }


def _epoch(value: Any) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)).timestamp()


def fit_groups(fit_sets: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """FIT ``set`` 消息 → ``{"CAT/SUB": {"sets": [...], "start": epoch}}``（仅 active 组）。"""
    groups: dict[str, dict[str, Any]] = {}
    for row in fit_sets:
        if row.get("set_type") != "active":
            continue
        raw_cat = _first(row.get("category"))
        cat = str(raw_cat or "").upper() or "UNKNOWN"
        sub = decode_sub(raw_cat, _first(row.get("category_subtype")))
        group = groups.setdefault(f"{cat}/{sub}", {"sets": [], "start": _INF})
        group["sets"].append({
            "reps": _num(row.get("repetitions")),
            "dur": js_round(_num(row.get("duration"))),
            "weight": _num(row.get("weight")),
        })
        if (start := _epoch(row.get("start_time"))) is not None and start < group["start"]:
            group["start"] = start
    return groups


def pick_fit(
    fit: dict[str, dict[str, Any]],
    used: set[str],
    cat: str,
    sub: str,
    sum_reps: float,
    sum_dur: float,
) -> dict[str, Any] | None:
    """为汇总项挑选对应的 FIT 组（精确键优先，缺 sub 时按次数/时长最接近者）。"""
    exact = f"{cat}/{sub}"
    if exact in fit and exact not in used:
        used.add(exact)
        return fit[exact]
    keys = [k for k in fit if k.startswith(cat + "/") and k not in used]
    if not keys:
        return None
    best_key = (
        keys[0]
        if len(keys) == 1
        else min(
            keys,
            key=lambda k: (
                abs(sum(x["reps"] for x in fit[k]["sets"]) - sum_reps) * 1000
                + abs(sum(x["dur"] for x in fit[k]["sets"]) - sum_dur)
            ),
        )
    )
    used.add(best_key)
    return fit[best_key]


def fmt_per_set(values: Sequence[float], unit: str, single_side: bool) -> str:
    """逐组值 → 文本（单侧 ``10次/侧 × 3组``；双侧 ``10次 × 3组`` / ``10 / 8 次``）。"""
    n = len(values)
    all_equal = all(v == values[0] for v in values)
    if single_side:
        if all_equal:
            return f"{js_number(values[0])}{unit}/侧 × {max(1, js_round(n / 2))}组"
        return " ".join(f"{js_number(v)}{unit}/侧" for v in values)
    if all_equal and n > 1:
        return f"{js_number(values[0])}{unit} × {n}组"
    if n == 1:
        return f"{js_number(values[0])}{unit}"
    return " / ".join(js_number(v) for v in values) + " " + unit


def build_strength_notes(
    activity_id: str | int,
    summarized_sets: Sequence[dict[str, Any]] | None,
    fit_sets: Sequence[dict[str, Any]] | None = None,
    *,
    moves: dict[str, str] | None = None,
    corrections: dict[str, Any] | None = None,
) -> str:
    """生成单条力量活动 notes；无可用动作返回空串（无 FIT 时标注总量，不伪造每组值）。"""
    corr = load_corrections() if corrections is None else corrections
    moves_map = load_moves() if moves is None else moves
    sets = summarized_sets if isinstance(summarized_sets, list) else []

    act_corr = (corr.get("activities") or {}).get(str(activity_id)) or {}
    overrides = act_corr.get("moves") or {}
    excluded = set(corr.get("excludeSubs") or []) | set(act_corr.get("exclude") or [])
    single_side = set(corr.get("singleSide") or [])

    fit = fit_groups(fit_sets or [])
    used: set[str] = set()
    entries: list[tuple[float, str]] = []

    for item in sets:
        cat = item.get("category") or "UNKNOWN"
        if cat == "WARM_UP":
            continue
        sub = item.get("subCategory") or ""
        key = f"{cat}/{sub}"
        if key in excluded:
            continue

        group = pick_fit(
            fit, used, cat, sub, _num(item.get("reps")), _num(item.get("duration")) / 1000
        )
        start = group["start"] if group else _INF
        if overrides.get(key):
            entries.append((start, overrides[key]))
            continue

        zh = resolve_name_zh(key, moves_map)
        is_single = key in single_side
        max_w = _num(item.get("maxWeight"))
        weight = f" @{js_fixed_number(max_w / 1000, 2)}kg" if max_w > 0 else ""

        if group and any(x["reps"] > 0 for x in group["sets"]):
            body = fmt_per_set([x["reps"] for x in group["sets"]], "次", is_single)
            if not weight and any(x["weight"] > 0 for x in group["sets"]):
                weight = f" @{js_number(max(x['weight'] for x in group['sets']))}kg"
        elif group and group["sets"]:
            body = fmt_per_set([x["dur"] for x in group["sets"]], "s", is_single)
        else:
            reps, n_sets = _num(item.get("reps")), _num(item.get("sets"))
            if reps > 0:
                body = f"共{js_number(reps)}次（{js_number(n_sets)}组，缺逐组明细）"
            else:
                secs = js_round(_num(item.get("duration")) / 1000)
                body = f"共{js_number(secs)}s（{js_number(n_sets)}组，缺逐组明细）"

        entries.append((start, f"{zh} {body}{weight}"))

    entries.sort(key=lambda e: e[0])
    return (NOTES_HEADER + "；".join(text for _, text in entries)) if entries else ""


def truncate_notes(notes: str, limit: int) -> str:
    return notes[:limit]
