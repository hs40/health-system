"""Garmin 官方动作目录加载与中文名解析（运行时增量目录优先 + 内置兜底）。"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.domain.strength import muscles as muscle_mod
from app.domain.strength.muscles import runtime_catalog_dir

DATA_DIR = Path(__file__).parent
BUILTIN_CATALOG_PATH = DATA_DIR / "garmin_exercise_catalog.json"


def _read_json_safe(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return {}


@lru_cache(maxsize=4)
def _load_catalog_by_dir(runtime_dir_str: str, mtime_ns: int = 0) -> dict[str, Any]:
    del mtime_ns
    builtin = _read_json_safe(BUILTIN_CATALOG_PATH)
    if not runtime_dir_str:
        return builtin
    runtime = _read_json_safe(Path(runtime_dir_str) / "garmin_exercise_catalog.json")
    if not runtime or not isinstance(runtime.get("exercises"), dict):
        return builtin
    rt_ts, bi_ts = str(runtime.get("_updated_at") or ""), str(builtin.get("_updated_at") or "")
    return runtime if (rt_ts >= bi_ts or not builtin) else builtin


def _catalog() -> dict[str, Any]:
    rt_dir = runtime_catalog_dir()
    if rt_dir is None:
        return _load_catalog_by_dir("", 0)
    rt_file = rt_dir / "garmin_exercise_catalog.json"
    try:
        mtime_ns = rt_file.stat().st_mtime_ns if rt_file.exists() else 0
    except OSError:
        mtime_ns = 0
    return _load_catalog_by_dir(str(rt_dir.resolve()), mtime_ns)


def reload_cache() -> None:
    _load_catalog_by_dir.cache_clear()


def official_name_zh(key: str) -> str | None:
    ex = (_catalog().get("exercises") or {}).get(str(key))
    return str(ex["name_zh"]) if isinstance(ex, dict) and ex.get("name_zh") else None


def resolve_name_zh(key: str, user_moves: dict[str, str] | None = None) -> str:
    """按「个人精确 → 官方简体 → 个人类别 → 官方类别 → 英文美化」解析中文名。"""
    k = str(key or "")
    cat, _, sub = k.partition("/")
    if user_moves and user_moves.get(k):
        return str(user_moves[k])
    doc = _catalog()
    ex = (doc.get("exercises") or {}).get(k)
    if sub and isinstance(ex, dict) and ex.get("name_zh"):
        return str(ex["name_zh"])
    if user_moves and cat and user_moves.get(f"{cat}/"):
        return str(user_moves[f"{cat}/"])
    if cat_zh := (doc.get("category_zh") or {}).get(cat):
        return str(cat_zh)
    return str(sub or cat or "").lower().replace("_", " ")


def lookup_detail(
    key: str, *, user_moves: dict[str, str] | None = None
) -> dict[str, Any] | None:
    """查询单个动作的解析、主次肌群、器械与图像 URL。"""
    k = str(key or "").strip()
    if not k or "/" not in k:
        return None
    cat, _, sub = k.partition("/")
    ex = (_catalog().get("exercises") or {}).get(k)
    ex_d = ex if isinstance(ex, dict) else {}

    name_zh = resolve_name_zh(k, user_moves)
    hit = muscle_mod.lookup(k)
    primary = [{"code": m.code, "zh": m.zh, "en": m.en} for m in hit.primary]
    secondary = [{"code": m.code, "zh": m.zh, "en": m.en} for m in hit.secondary]
    if not ex_d and not primary and not secondary and not name_zh:
        return None

    image_file = ex_d.get("image_file")
    return {
        "key": k,
        "name_zh": name_zh,
        "name_en": str(ex_d.get("name_en") or (sub or cat).lower().replace("_", " ")),
        "workout_types": list(ex_d.get("workout_types") or []),
        "primary_muscles": primary,
        "secondary_muscles": secondary,
        "equipments": list(ex_d.get("equipments") or []),
        "equipments_zh": list(ex_d.get("equipments_zh") or []),
        "has_detail": bool(ex_d.get("has_detail")),
        "difficulty": ex_d.get("difficulty"),
        "description": ex_d.get("description"),
        "steps": list(ex_d.get("steps") or []),
        "tips": list(ex_d.get("tips") or []),
        "image_url": f"/api/exercises/images/{image_file}" if image_file else None,
        "garmin_url": ex_d.get("garmin_url"),
    }


def catalog_stats() -> dict[str, Any]:
    doc = _catalog()
    return {
        "updated_at": doc.get("_updated_at"),
        "source": doc.get("_source"),
        **(doc.get("stats") or {}),
    }
