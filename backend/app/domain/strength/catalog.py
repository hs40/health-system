"""Garmin 官方动作目录加载与解析查询（支持运行时增量目录优先 + 内置目录兜底）。

名称优先级（保留既有 parity 与个人习惯）：
1. ``moves_zh.json`` 精确键（``CAT/SUB``）
2. Garmin 官方简体中文名（``garmin_exercise_catalog.json``）
3. ``moves_zh.json`` 类别兜底键（``CAT/``）
4. Garmin 官方类别中文名（``category_zh[CAT]``）
5. 英文下划线转空格美化（``prettify``）
"""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.domain.strength import muscles as muscle_mod

DATA_DIR = Path(__file__).parent
BUILTIN_CATALOG_PATH = DATA_DIR / "garmin_exercise_catalog.json"


def runtime_catalog_dir() -> Path | None:
    """获取运行时动作目录（与 ``Settings.exercise_catalog_dir`` 同源，无循环依赖）。"""
    env_dir = os.environ.get("EXERCISE_CATALOG_DIR")
    if env_dir:
        return Path(env_dir)
    try:
        from app.config import get_settings

        return Path(get_settings().exercise_catalog_dir)
    except Exception:  # noqa: BLE001
        return None


def _read_json_safe(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return {}


@lru_cache(maxsize=4)
def _load_catalog_by_dir(runtime_dir_str: str) -> dict[str, Any]:
    builtin = _read_json_safe(BUILTIN_CATALOG_PATH)
    if not runtime_dir_str:
        return builtin
    rt_path = Path(runtime_dir_str) / "garmin_exercise_catalog.json"
    runtime = _read_json_safe(rt_path)
    if not runtime or not isinstance(runtime.get("exercises"), dict):
        return builtin
    rt_ts = str(runtime.get("_updated_at") or "")
    bi_ts = str(builtin.get("_updated_at") or "")
    if rt_ts >= bi_ts or not builtin:
        return runtime
    return builtin


def _catalog() -> dict[str, Any]:
    rt_dir = runtime_catalog_dir()
    key = str(rt_dir.resolve()) if rt_dir is not None else ""
    return _load_catalog_by_dir(key)


def reload_cache() -> None:
    """清理内存缓存，使周同步新落盘的动作目录立即生效。"""
    _load_catalog_by_dir.cache_clear()


def official_name_zh(key: str) -> str | None:
    """仅返回 Garmin 官方简体中文名（供核对报告对照使用）。"""
    ex = (_catalog().get("exercises") or {}).get(str(key))
    if isinstance(ex, dict) and ex.get("name_zh"):
        return str(ex["name_zh"])
    return None


def resolve_name_zh(key: str, user_moves: dict[str, str] | None = None) -> str:
    """按「个人命名 → 官方简体中文 → 类别中文 → 英文美化」解析动作中文名。"""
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

    cat_zh = (doc.get("category_zh") or {}).get(cat)
    if cat_zh:
        return str(cat_zh)

    raw = sub or cat
    return str(raw or "").lower().replace("_", " ")


def lookup_detail(
    key: str,
    *,
    user_moves: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """查询单个动作的完整解析、主次肌群、器械与图像 URL。"""
    k = str(key or "").strip()
    if not k or "/" not in k:
        return None
    cat, _, sub = k.partition("/")
    doc = _catalog()
    ex = (doc.get("exercises") or {}).get(k)

    name_zh = resolve_name_zh(k, user_moves)
    hit = muscle_mod.lookup(k)
    primary = [{"code": m.code, "zh": m.zh, "en": m.en} for m in hit.primary]
    secondary = [{"code": m.code, "zh": m.zh, "en": m.en} for m in hit.secondary]

    if not isinstance(ex, dict):
        if not primary and not secondary and not name_zh:
            return None
        return {
            "key": k,
            "name_zh": name_zh,
            "name_en": (sub or cat).lower().replace("_", " "),
            "workout_types": [],
            "primary_muscles": primary,
            "secondary_muscles": secondary,
            "equipments": [],
            "equipments_zh": [],
            "has_detail": False,
            "difficulty": None,
            "description": None,
            "steps": [],
            "tips": [],
            "image_url": None,
            "garmin_url": None,
        }

    image_file = ex.get("image_file")
    return {
        "key": k,
        "name_zh": name_zh,
        "name_en": str(ex.get("name_en") or (sub or cat).lower().replace("_", " ")),
        "workout_types": list(ex.get("workout_types") or []),
        "primary_muscles": primary,
        "secondary_muscles": secondary,
        "equipments": list(ex.get("equipments") or []),
        "equipments_zh": list(ex.get("equipments_zh") or []),
        "has_detail": bool(ex.get("has_detail")),
        "difficulty": ex.get("difficulty"),
        "description": ex.get("description"),
        "steps": list(ex.get("steps") or []),
        "tips": list(ex.get("tips") or []),
        "image_url": f"/api/exercises/images/{image_file}" if image_file else None,
        "garmin_url": ex.get("garmin_url"),
    }


def catalog_stats() -> dict[str, Any]:
    """返回当前生效动作目录的元信息与统计。"""
    doc = _catalog()
    return {
        "updated_at": doc.get("_updated_at"),
        "source": doc.get("_source"),
        **(doc.get("stats") or {}),
    }
