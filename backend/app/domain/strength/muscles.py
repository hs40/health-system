"""Garmin 官方动作 → 17 肌群映射（纯计算，支持运行时目录热覆盖）。"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DATA_DIR = Path(__file__).parent
GARMIN_EXERCISES_PATH = DATA_DIR / "garmin_exercises.json"


@dataclass(frozen=True, slots=True)
class Muscle:
    code: str
    zh: str
    en: str


@dataclass(frozen=True, slots=True)
class MuscleHit:
    primary: tuple[Muscle, ...]
    secondary: tuple[Muscle, ...]
    source: str


@dataclass(frozen=True, slots=True)
class MuscleGroupRow:
    muscle: Muscle
    primary_moves: tuple[str, ...]
    secondary_moves: tuple[str, ...]


# 正/背面肌肉热力标注图固定顺序（17 肌群）
MUSCLE_LABELS: dict[str, tuple[str, str]] = {
    "CHEST": ("胸大肌", "chest"),
    "SHOULDERS": ("三角肌", "shoulders"),
    "BICEPS": ("肱二头肌", "biceps"),
    "TRICEPS": ("肱三头肌", "triceps"),
    "OBLIQUES": ("腹斜肌", "obliques"),
    "FOREARM": ("前臂肌", "forearms"),
    "ABS": ("腹直肌", "abs"),
    "HIPS": ("髋屈肌", "hip flexors"),
    "QUADS": ("股四头肌", "quads"),
    "TRAPS": ("斜方肌", "traps"),
    "LATS": ("背阔肌", "lats"),
    "LOWER_BACK": ("下背部", "lower back"),
    "GLUTES": ("臀肌", "glutes"),
    "ABDUCTORS": ("髋外展肌", "hip abductor"),
    "ADDUCTORS": ("髋内收肌", "hip adductors"),
    "HAMSTRINGS": ("腘绳肌", "hamstrings"),
    "CALVES": ("小腿肌", "calves"),
}

_CATEGORY_MUSCLE_FALLBACKS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "SUSPENSION": (("LATS", "TRAPS"), ("BICEPS", "FOREARM", "SHOULDERS")),
}


def official_muscles() -> tuple[Muscle, ...]:
    return tuple(Muscle(code, zh, en) for code, (zh, en) in MUSCLE_LABELS.items())


def label(code: str) -> Muscle:
    zh, en = MUSCLE_LABELS.get(code, (code, code.lower().replace("_", " ")))
    return Muscle(code=code, zh=zh, en=en)


def runtime_catalog_dir() -> Path | None:
    """获取运行时动作目录（优先环境变量，回退 ``Settings.exercise_catalog_dir``）。"""
    if env_dir := os.environ.get("EXERCISE_CATALOG_DIR"):
        return Path(env_dir)
    try:
        from app.config import get_settings

        return Path(get_settings().exercise_catalog_dir)
    except Exception:  # noqa: BLE001
        return None


@lru_cache(maxsize=4)
def _load_categories_by_path(rt_path_str: str, mtime_ns: int = 0) -> dict:
    del mtime_ns
    if rt_path_str and (rt_path := Path(rt_path_str)).exists():
        try:
            cats = json.loads(rt_path.read_text(encoding="utf-8")).get("categories")
            if isinstance(cats, dict) and cats:
                return cats
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            pass
    if not GARMIN_EXERCISES_PATH.exists():
        return {}
    return json.loads(GARMIN_EXERCISES_PATH.read_text(encoding="utf-8")).get("categories") or {}


def _categories() -> dict:
    rt_dir = runtime_catalog_dir()
    if rt_dir is None:
        return _load_categories_by_path("", 0)
    rt_file = rt_dir / "garmin_exercises.json"
    try:
        mtime_ns = rt_file.stat().st_mtime_ns if rt_file.exists() else 0
    except OSError:
        mtime_ns = 0
    return _load_categories_by_path(str(rt_file.resolve()), mtime_ns)


def reload_cache() -> None:
    _load_categories_by_path.cache_clear()


def _codes(values: object) -> tuple[Muscle, ...]:
    return tuple(label(str(m)) for m in values if m) if isinstance(values, list) else ()


def lookup(key: str) -> MuscleHit:
    """``CATEGORY/SUBCATEGORY`` → 主/次肌群（动作级 → 类别级 → 兜底表）。"""
    cat, _, sub = str(key).partition("/")
    category = _categories().get(cat) or {}
    exercise = (category.get("exercises") or {}).get(sub)
    if exercise is not None:
        return MuscleHit(
            _codes(exercise.get("primaryMuscles")),
            _codes(exercise.get("secondaryMuscles")),
            "exercise",
        )
    if "primaryMuscles" in category or "secondaryMuscles" in category:
        return MuscleHit(
            _codes(category.get("primaryMuscles")),
            _codes(category.get("secondaryMuscles")),
            "category",
        )
    if fallback := _CATEGORY_MUSCLE_FALLBACKS.get(cat):
        return MuscleHit(
            tuple(label(c) for c in fallback[0]), tuple(label(c) for c in fallback[1]), "category"
        )
    return MuscleHit((), (), "none")


def aggregate(moves: list[tuple[str, str]]) -> tuple[MuscleGroupRow, ...]:
    """``(CAT/SUB, 中文名)`` 列表 → 按官方肌群固定顺序聚合。"""
    primary: dict[str, list[str]] = {}
    secondary: dict[str, list[str]] = {}
    for key, zh in moves:
        hit = lookup(key)
        for m in hit.primary:
            primary.setdefault(m.code, []).append(zh)
        for m in hit.secondary:
            secondary.setdefault(m.code, []).append(zh)
    return tuple(
        MuscleGroupRow(m, p, s)
        for m in official_muscles()
        for p, s in [(tuple(primary.get(m.code, ())), tuple(secondary.get(m.code, ())))]
        if p or s
    )
