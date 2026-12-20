"""v5.0.8 修复验证测试：天气字段级合并、CORS/异常响应头、时区清理与接口回归。"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine
from sqlmodel.pool import StaticPool

from app.adapters.weather import WeatherAdapter, WeatherResult
from app.db.models import AthleteProfileRow, DailyReportRow, StandardDailyRow
from app.db.session import get_session
from app.domain.dates import local_today
from app.main import app
from app.schemas.domain import EnvironmentDaily, StandardDaily
from app.services.environment_service import _daily_date
from app.services.health_backfill import refresh_rolling_health
from app.services.sse_bridge import evaluate_day_for_host
from app.storage.environment_store import upsert_environment
from sse_specialized.contracts import CORE_ENGINE_COMPAT
from tests.conftest import make_settings, mem_session


def test_p1_1_sse_bridge_merges_in_activity_altitude_with_daily_rain_and_cold(
    tmp_path: Path,
) -> None:
    """P1-1: 当日已有仅含 altitude_m 的 FIT 活动记录时，仍合并 environment_daily 的低温与雨雪。"""
    settings = make_settings(tmp_path)
    day = dt.date(2026, 12, 18)

    with mem_session() as sess:
        sess.add(
            StandardDailyRow(
                date=day,
                sleep_score=82,
                sleep_duration_sec=27000,
                resting_heart_rate=52,
                hrv_last_night_avg=60.0,
                body_battery_morning=80,
                weight_kg=72.0,
            )
        )
        sess.add(
            AthleteProfileRow(
                id="prof-v508-merge",
                version=1,
                metrics_summary=json.dumps(
                    {"home_no_cardio_machines": True, "outdoor_min_temp_c": 5.0}
                ),
            )
        )
        sess.commit()

        upsert_environment(
            sess,
            EnvironmentDaily(
                date=day,
                location_id="101010100",
                location_name="北京",
                available=True,
                temp_c=1.0,
                humidity=75.0,
                is_rain=True,
                is_snow=False,
                precip_mm=4.5,
                weather_text="小雨",
                source="qweather",
            ),
        )

        with patch(
            "app.services.sse_bridge._extract_in_activity_env",
            return_value={"altitude_m": 180.0},
        ):
            res = evaluate_day_for_host(sess, day, settings)

        assert res.environment is not None
        assert res.environment.force_indoor_cardio is True
        assert any("雨" in note or "低温" in note for note in res.arbitration.arbitration_notes)


def test_p2_2_cors_expose_headers_and_specialized_error_headers(tmp_path: Path) -> None:
    """P2-2: CORS 暴露 X-Engine-Version/X-Data-Tier，且 /api/v1/specialized 409/422 含版本头。"""
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)

    def _override_session():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[get_session] = _override_session
    try:
        client = TestClient(app)
        # 1. 跨域 GET / OPTIONS 响应均暴露 X-Engine-Version 与 X-Data-Tier
        opt_res = client.options(
            "/api/v1/specialized/running/vdot",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert opt_res.status_code == 200
        get_res = client.get(
            "/api/v1/specialized/catalogs/vdot",
            headers={"Origin": "http://localhost:5173"},
        )
        expose = get_res.headers.get("access-control-expose-headers", "")
        assert "X-Engine-Version" in expose
        assert "X-Data-Tier" in expose

        # 2. GuardrailViolationError -> 422 含 X-Engine-Version
        r_guardrail = client.post(
            "/api/v1/specialized/hiit/profile-and-prescribe",
            json={
                "profile": {"mas_mps": 4.2},
                "weapon": "GBHIIT",
            },
        )
        assert r_guardrail.status_code == 422
        assert r_guardrail.headers.get("x-engine-version") == CORE_ENGINE_COMPAT

        # 3. 普通 Pydantic 参数校验错误 -> 422 同样含 X-Engine-Version
        r_pydantic = client.post("/api/v1/specialized/hiit/profile-and-prescribe", json={})
        assert r_pydantic.status_code == 422
        assert r_pydantic.headers.get("x-engine-version") == CORE_ENGINE_COMPAT
    finally:
        app.dependency_overrides.clear()


def test_p2_3_health_backfill_uses_today_param_and_daily_date_uses_sched_tz(
    tmp_path: Path,
) -> None:
    """P2-3: health_backfill 的 eff_win 严格基于传入 today；_daily_date 按 sched_tz 转换。"""
    settings = make_settings(tmp_path)
    fake_today = dt.date(2026, 12, 10)
    captured_windows: list[int] = []

    adapter = MagicMock()

    def _fake_refresh_day(day: dt.date, *, window_days: int, datasets):
        captured_windows.append(window_days)
        return SimpleNamespace(
            written=[], superseded=[], skipped=[], missing=[], errors={}
        ), None

    adapter.refresh_day.side_effect = _fake_refresh_day
    adapter.refresh_health_snapshot.return_value = "empty"
    adapter.standardize.side_effect = lambda d: StandardDaily(date=d)

    with mem_session() as sess:
        out = refresh_rolling_health(
            sess,
            adapter,
            fake_today,
            settings,
            window_days=3,
            since=dt.date(2026, 12, 8),
            until=dt.date(2026, 12, 10),
            force=True,
            include_wellness=False,
        )

    # (2026-12-10 - 2026-12-08).days + 2 == 4，不受系统当前日期影响
    assert out["window_days"] == 4
    assert captured_windows and all(w == 4 for w in captured_windows)

    # _daily_date 遵循 settings.sched_tz，不再硬编码 +8h
    utc_item = {"forecastStartTime": "2026-12-10T22:00:00Z"}
    assert _daily_date(utc_item, SimpleNamespace(sched_tz="Asia/Shanghai")) == dt.date(2026, 12, 11)
    assert _daily_date(utc_item, SimpleNamespace(sched_tz="UTC")) == dt.date(2026, 12, 10)


def test_p2_5_hiit_explicit_false_not_overridden_by_policy_and_retry_501(tmp_path: Path) -> None:
    """P2-5: HIIT 显式传 home_no_cardio_machines=false 不被 policy 覆盖；retry 返回 501。"""
    settings = make_settings(tmp_path)
    today = local_today(settings)
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)

    with Session(engine) as sess:
        sess.add(
            StandardDailyRow(
                date=today,
                sleep_score=85,
                sleep_duration_sec=28000,
                resting_heart_rate=50,
                hrv_last_night_avg=65.0,
                body_battery_morning=85,
                weight_kg=70.0,
            )
        )
        sess.add(
            AthleteProfileRow(
                id="prof-v508-hiit",
                version=1,
                metrics_summary=json.dumps({"home_no_cardio_machines": True}),
            )
        )
        sess.add(DailyReportRow(date=dt.date(2026, 12, 1), version=1, payload={}))
        sess.add(DailyReportRow(date=dt.date(2026, 12, 5), version=1, payload={}))
        sess.add(DailyReportRow(date=dt.date(2026, 12, 10), version=1, payload={}))
        sess.commit()

    def _override_session():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[get_session] = _override_session
    try:
        client = TestClient(app)
        # 1. 显式传 home_no_cardio_machines=False 时保留 power_bike，不被 policy=True 改写
        r_hiit = client.post(
            "/api/v1/specialized/hiit/profile-and-prescribe",
            json={
                "profile": {"mas_mps": 4.2, "map_w": 280.0},
                "modality": "power_bike",
                "home_no_cardio_machines": False,
            },
        )
        assert r_hiit.status_code == 200
        assert r_hiit.json()["modality"] == "power_bike"

        # 2. POST /api/ops/tasks/{task_id}/retry 返回 HTTP 501
        r_retry = client.post("/api/ops/tasks/test-id/retry")
        assert r_retry.status_code == 501
        assert r_retry.json()["accepted"] is False

        # 3. GET /api/reports/index SQL 日期过滤生效
        r_idx = client.get("/api/reports/index?kind=daily&start=2026-12-02&end=2026-12-09")
        assert r_idx.status_code == 200
        assert [it["date"] for it in r_idx.json()["items"]] == ["2026-12-05"]
    finally:
        app.dependency_overrides.clear()


def test_p2_5_weather_lookup_city_supports_overseas_range_none(tmp_path: Path) -> None:
    """P2-5: WeatherAdapter.lookup_city(range_code=None) 不带 range 参数以支持海外城市。"""
    settings = make_settings(tmp_path)
    adapter = WeatherAdapter(settings)
    captured: list[dict] = []

    def _fake_req(path: str, params: dict | None = None) -> WeatherResult:
        captured.append(dict(params or {}))
        return WeatherResult(available=True, data={"location": []})

    with patch.object(adapter, "_request", side_effect=_fake_req):
        adapter.lookup_city("Tokyo", range_code=None)
        adapter.lookup_city("北京")

    assert "range" not in captured[0]
    assert captured[1].get("range") == "cn"
