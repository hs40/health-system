"""Garmin 官方动作目录、运行时热更新优先级、中文名称优先级与 API 契约测试。"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.domain.strength import catalog, muscles, notes
from app.main import app


def test_official_catalog_loaded_with_rich_details() -> None:
    stats = catalog.catalog_stats()
    assert stats["exercises_total"] >= 1530
    assert stats["with_detail"] >= 150

    detail = catalog.lookup_detail("PUSH_UP/PUSH_UP", user_moves=notes.load_moves())
    assert detail is not None
    assert detail["name_zh"] == "俯卧撑"
    assert detail["has_detail"] is True
    assert len(detail["steps"]) >= 1
    assert detail["image_url"] == "/api/exercises/images/PUSH_UP__PUSH_UP.jpg"
    assert any(m["code"] == "CHEST" for m in detail["primary_muscles"])


def test_resolve_name_zh_priority_user_moves_wins() -> None:
    # 个人命名优先于官方简体中文（官方为「壶铃深蹲」，个人 moves_zh 为「高脚杯深蹲」）
    user_moves = {"SQUAT/GOBLET_SQUAT": "高脚杯深蹲", "SQUAT/": "深蹲"}
    assert catalog.resolve_name_zh("SQUAT/GOBLET_SQUAT", user_moves) == "高脚杯深蹲"

    # 不在 user_moves 中的具体动作回退到 Garmin 官方简体中文（而非类别兜底「深蹲」）
    assert catalog.resolve_name_zh("SQUAT/OVERHEAD_SQUAT", user_moves) == "过顶深蹲"

    # subCategory 为空时回退到类别名
    assert catalog.resolve_name_zh("SQUAT/", user_moves) == "深蹲"


def test_runtime_catalog_overrides_builtin_when_newer(tmp_path: Path, monkeypatch) -> None:
    rt_dir = tmp_path / "rt_catalog"
    rt_dir.mkdir(parents=True)
    future_ts = (dt.datetime.now(dt.UTC) + dt.timedelta(days=30)).isoformat()
    (rt_dir / "garmin_exercise_catalog.json").write_text(
        json.dumps(
            {
                "_version": "2.0",
                "_updated_at": future_ts,
                "_source": "test_runtime",
                "stats": {"exercises_total": 1, "with_detail": 1},
                "category_zh": {"TEST_CAT": "测试类"},
                "exercises": {
                    "TEST_CAT/NEW_MOVE": {
                        "key": "TEST_CAT/NEW_MOVE",
                        "name_zh": "测试新动作",
                        "name_en": "New Move",
                        "workout_types": ["strength"],
                        "primary_muscles": ["CHEST"],
                        "secondary_muscles": [],
                        "equipments": ["DUMBBELL"],
                        "equipments_zh": ["哑铃"],
                        "has_detail": True,
                        "difficulty": "中级",
                        "description": "测试描述",
                        "steps": ["第一步"],
                        "tips": ["注意核心"],
                        "image_file": None,
                        "garmin_url": "https://example.com",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("EXERCISE_CATALOG_DIR", str(rt_dir))
    catalog.reload_cache()
    try:
        detail = catalog.lookup_detail("TEST_CAT/NEW_MOVE")
        assert detail is not None
        assert detail["name_zh"] == "测试新动作"
        assert detail["equipments_zh"] == ["哑铃"]
        assert detail["steps"] == ["第一步"]
    finally:
        monkeypatch.delenv("EXERCISE_CATALOG_DIR", raising=False)
        catalog.reload_cache()


def test_exercises_api_detail_and_image_security(tmp_path: Path, monkeypatch) -> None:
    rt_dir = tmp_path / "api_catalog"
    img_dir = rt_dir / "images"
    img_dir.mkdir(parents=True)
    (img_dir / "PUSH_UP__PUSH_UP.jpg").write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")
    monkeypatch.setenv("EXERCISE_CATALOG_DIR", str(rt_dir))
    catalog.reload_cache()
    muscles.reload_cache()
    try:
        with TestClient(app) as client:
            r = client.get("/api/exercises/detail", params={"key": "PUSH_UP/PUSH_UP"})
            assert r.status_code == 200
            body = r.json()
            assert body["name_zh"] == "俯卧撑"
            assert body["image_url"] == "/api/exercises/images/PUSH_UP__PUSH_UP.jpg"

            r_img = client.get("/api/exercises/images/PUSH_UP__PUSH_UP.jpg")
            assert r_img.status_code == 200
            assert r_img.headers["content-type"].startswith("image/jpeg")

            # 非法文件名 / 路径穿越必须拦截
            r_bad = client.get("/api/exercises/images/..%2Fsecret.jpg")
            assert r_bad.status_code in (400, 404, 422)
            r_bad2 = client.get("/api/exercises/images/bad-name.png")
            assert r_bad2.status_code == 400
    finally:
        monkeypatch.delenv("EXERCISE_CATALOG_DIR", raising=False)
        catalog.reload_cache()
        muscles.reload_cache()


def test_training_service_collects_exercise_details_with_and_without_fit() -> None:
    from app.services.training_service import _collect_exercise_details

    segments = [
        {"kind": "exercise", "key": "PUSH_UP/PUSH_UP", "name_zh": "俯卧撑"},
        {"kind": "rest", "duration_sec": 30},
    ]
    payload = {
        "summarizedExerciseSets": [
            {"category": "BENCH_PRESS", "subCategory": "DUMBBELL_FLOOR_PRESS"},
            {"category": "PUSH_UP", "subCategory": "PUSH_UP"},
        ]
    }
    details = _collect_exercise_details(segments, payload)
    assert "PUSH_UP/PUSH_UP" in details
    assert "BENCH_PRESS/DUMBBELL_FLOOR_PRESS" in details
    assert details["PUSH_UP/PUSH_UP"]["image_url"] == "/api/exercises/images/PUSH_UP__PUSH_UP.jpg"
    assert details["BENCH_PRESS/DUMBBELL_FLOOR_PRESS"]["name_zh"] == "哑铃地板卧推"
