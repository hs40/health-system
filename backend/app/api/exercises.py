"""Garmin 官方动作解析与示意图接口。"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse

from app.config import Settings, get_settings
from app.domain.strength import catalog, muscles, notes
from app.errors import AppError
from app.schemas.api import ExerciseDetailInfo
from app.schemas.enums import ErrorCode
from app.services.exercise_catalog_sync import sync_exercise_catalog

router = APIRouter(prefix="/exercises", tags=["exercises"])

_SAFE_IMAGE_RE = re.compile(r"^[A-Z0-9_]+__[A-Z0-9_]+\.jpg$")
_REPO_STATIC_IMAGES = Path(__file__).resolve().parents[3] / "frontend" / "public" / "exercises"
_CONTAINER_STATIC_IMAGES = Path("/usr/share/nginx/html/exercises")


def _safe_under(root: Path, filename: str) -> Path | None:
    try:
        root_resolved = root.resolve()
        candidate = (root_resolved / filename).resolve()
        if candidate.is_relative_to(root_resolved) and candidate.is_file():
            return candidate
    except OSError:
        return None
    return None


@router.get("/detail", response_model=ExerciseDetailInfo)
def get_exercise_detail(key: str = Query(...)) -> dict:
    """按 ``CATEGORY/SUBCATEGORY`` 查询动作完整解析、肌群、器械与示意图。"""
    detail = catalog.lookup_detail(key, user_moves=notes.load_moves())
    if detail is None:
        raise AppError(ErrorCode.NOT_FOUND, f"未找到动作：{key}")
    return detail


@router.get("/images/{filename}")
def get_exercise_image(
    filename: str,
    settings: Settings = Depends(get_settings),
) -> FileResponse:
    """返回动作官方示意图（严格文件名白名单 + 防路径穿越）。"""
    if not _SAFE_IMAGE_RE.match(filename):
        raise AppError(ErrorCode.VALIDATION, "非法动作图片文件名")

    search_roots = (
        Path(settings.exercise_catalog_dir) / "images",
        _REPO_STATIC_IMAGES,
        _CONTAINER_STATIC_IMAGES,
    )
    for root in search_roots:
        resolved = _safe_under(root, filename)
        if resolved is not None:
            return FileResponse(
                resolved,
                media_type="image/jpeg",
                headers={"Cache-Control": "public, max-age=604800"},
            )
    raise AppError(ErrorCode.NOT_FOUND, f"未找到动作示意图：{filename}")


@router.post("/sync")
def trigger_exercise_catalog_sync(settings: Settings = Depends(get_settings)) -> dict:
    """手动触发 Garmin 官方动作库增量同步（写入持久化目录并刷新缓存）。"""
    rt_dir = Path(settings.exercise_catalog_dir)
    res = sync_exercise_catalog(
        exercises_out=rt_dir / "garmin_exercises.json",
        catalog_out=rt_dir / "garmin_exercise_catalog.json",
        images_dir=rt_dir / "images",
        fallback_images_dir=_REPO_STATIC_IMAGES,
        existing_catalog_path=catalog.BUILTIN_CATALOG_PATH,
    )
    catalog.reload_cache()
    muscles.reload_cache()
    return res
