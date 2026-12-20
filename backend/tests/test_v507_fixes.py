"""v5.0.7 全量修复与 P1/P2 回归验证测试。"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine, select
from sqlmodel.pool import StaticPool

from app.db.models import (
    AthleteProfileRow,
    DailyPlanProposalRow,
    EnvironmentDailyRow,
    StandardDailyRow,
)
from app.db.session import get_session
from app.domain.dates import local_today
from app.main import app
from app.schemas.domain import EnvironmentDaily
from app.schemas.enums import PriorityLevel
from app.services.daily_coach_service import refresh_today_weather_and_proposal
from app.services.environment_service import get_environment_cached, list_locations, set_locations
from app.services.sse_bridge import evaluate_day_for_host, evaluate_host_arbitration
from app.storage.environment_store import upsert_environment
from sse.acwr import compute_banister_impulse_response
from sse.load.strength import (
    apre_6rm_load_adjustment,
    brzycki_estimate_1rm,
    epley_estimate_1rm,
    nsca_pct_1rm,
)
from sse.metabolic import classify_blood_pressure_acc_aha, jackson_pollock_3site_body_fat
from sse.schemas import ReadinessZone, Sex
from tests.conftest import make_settings, mem_session


def test_p1_1_kept_original_not_overwritten_and_weather_refreshed(tmp_path: Path) -> None:
    """1.1a: kept_original 状态下 refresh_today_weather_and_proposal 不覆盖提案且仍刷新天气。"""
    settings = make_settings(tmp_path)
    settings.qweather_api_host = "test.qweatherapi.com"
    settings.qweather_jwt_kid = "kid"
    settings.qweather_jwt_iss = "iss"
    settings.qweather_jwt_sub = "sub"
    settings.qweather_private_key_path = tmp_path / "k.pem"
    settings.qweather_private_key_path.write_text("dummy", encoding="utf-8")
    today = local_today(settings)

    with mem_session() as sess:
        prop = DailyPlanProposalRow(
            id=f"prop-{today.isoformat()}-kept",
            date=today,
            kind="daily_adjustment",
            decision="maintain",
            status="kept_original",
            coach_rationale="keep original",
            source="fallback_rule",
        )
        sess.add(prop)
        sess.commit()

        called_fetch = {"count": 0}

        def _fake_fetch(s, d, cfg, **_kw):
            called_fetch["count"] += 1
            return EnvironmentDaily(
                date=d, location_id="101010100", location_name="北京",
                available=True, temp_c=12.0, source="qweather",
            )

        with patch("app.services.daily_coach_service.fetch_environment", side_effect=_fake_fetch):
            refresh_today_weather_and_proposal(sess, today, settings)

        rows = list(
            sess.exec(
                select(DailyPlanProposalRow).where(DailyPlanProposalRow.date == today)
            ).all()
        )
        assert len(rows) == 1
        assert rows[0].status == "kept_original"
        assert called_fetch["count"] == 1


def test_p1_1_gate_blocked_still_refreshes_weather(tmp_path: Path) -> None:
    """1.1b: evaluate_daily_plan_gate 阻塞抛异常时依然刷新当日实时天气。"""
    settings = make_settings(tmp_path)
    settings.qweather_api_host = "test.qweatherapi.com"
    settings.qweather_jwt_kid = "kid"
    settings.qweather_jwt_iss = "iss"
    settings.qweather_jwt_sub = "sub"
    settings.qweather_private_key_path = tmp_path / "k.pem"
    settings.qweather_private_key_path.write_text("dummy", encoding="utf-8")
    today = local_today(settings)

    with mem_session() as sess:
        called_fetch = {"count": 0}

        def _fake_fetch(s, d, cfg, **_kw):
            called_fetch["count"] += 1
            return EnvironmentDaily(
                date=d, location_id="101010100", location_name="北京",
                available=True, temp_c=15.0, source="qweather",
            )

        with patch("app.services.daily_coach_service.fetch_environment", side_effect=_fake_fetch):
            # 无日报/无周计划 -> gate 拦截抛 AppError -> except 分支补拉实时天气
            refresh_today_weather_and_proposal(sess, today, settings)

        assert called_fetch["count"] == 1


def test_p1_2_pre_workout_hiit_uses_environment_daily_rain_and_cold(tmp_path: Path) -> None:
    """1.2: 练前无 FIT 活动时，bridge 与 HIIT 消费 environment_daily 低温/雨雪。"""
    settings = make_settings(tmp_path)
    today = local_today(settings)
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)

    with Session(engine) as sess:
        sess.add(
            AthleteProfileRow(
                id=1, age=32, max_hr=182, rest_hr=50,
                personal_policy_json=json.dumps(
                    {"home_no_cardio_machines": True, "outdoor_min_temp_c": 8.0}
                ),
            )
        )
        sess.add(
            StandardDailyRow(
                date=today, resting_heart_rate=50, hrv_last_night_avg=65.0,
                sleep_duration_sec=int(7.5 * 3600), sleep_score=85, body_battery_morning=82,
            )
        )
        upsert_environment(
            sess,
            EnvironmentDaily(
                date=today, location_id="101010100", location_name="北京",
                available=True, temp_c=6.0, is_rain=True, weather_text="小雨", source="qweather",
            ),
        )
        sess.commit()

        dec = evaluate_day_for_host(sess, today, settings)
        assert dec.in_activity_env is None
        assert dec.force_indoor is True

        def _override_session():
            yield sess

        app.dependency_overrides[get_session] = _override_session
        try:
            with TestClient(app) as client:
                r = client.post(
                    "/api/v1/specialized/hiit/profile-and-prescribe",
                    json={
                        "profile": {"mas_mps": 4.4},
                        "modality": "running",
                        "work_sec": 30,
                        "intensity_pct_mas": 105.0,
                        "relief_sec": 30,
                    },
                )
                assert r.status_code == 200
                assert r.headers.get("X-Engine-Version") == "3.1.0"
                assert r.headers.get("X-Data-Tier") in ("T1", "T2", "T0")
                assert r.json()["modality"] == "home_no_equipment"
        finally:
            app.dependency_overrides.clear()


def test_p1_3_environment_cache_does_not_leak_across_cities() -> None:
    """1.3: 当日已有北京缓存时，查 location='上海' 返回 None，绝不串台返回北京天气。"""
    day = dt.date(2026, 12, 18)
    with mem_session() as sess:
        sess.add(
            EnvironmentDailyRow(
                date=day, location_id="101010100", location_name="北京",
                available=True, temp_c=3.0, weather_text="晴", source="qweather",
            )
        )
        sess.commit()

        bj = get_environment_cached(sess, day, "北京")
        assert bj is not None and bj.location_name == "北京"
        sh = get_environment_cached(sess, day, "上海")
        assert sh is None


def test_p1_5_and_p2_environment_refresh_422_and_starrett_full_catalog() -> None:
    """1.5 & P2.5: refresh 传 int 日期返回 422；starrett 完整返回 areas/pains/faults/archetypes。"""
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as sess:
        def _override_session():
            yield sess

        app.dependency_overrides[get_session] = _override_session
        try:
            with TestClient(app) as client:
                r_bad = client.post("/api/environment/refresh", json={"date": 20261215})
                assert r_bad.status_code == 422

                r_star = client.get("/api/v1/specialized/catalogs/starrett?limit=50")
                assert r_star.status_code == 200
                body = r_star.json()
                assert body["areas_total"] == 14
                assert body["pains_total"] == 18
                assert body["faults_total"] == 24
                assert len(body["archetypes"]) == 7
                assert len(body["movement_hierarchy"]) == 3
        finally:
            app.dependency_overrides.clear()


def test_p2_locations_persisted_and_host_yellow_maintain_and_core_formulas(tmp_path: Path) -> None:
    """验证 locations SQLite 持久化、宿主 YELLOW->MAINTAIN 下沉策略、以及 §8.2 新增公式。"""
    settings = make_settings(tmp_path)
    with mem_session() as sess:
        set_locations(sess, ["北京", "上海"])
        assert list_locations(sess, settings) == ["北京", "上海"]

    # 宿主桥接 YELLOW -> MAINTAIN 且 volume_multiplier == 1.0
    dec = evaluate_host_arbitration(
        as_of_date=dt.date(2026, 12, 18),
        sleep_score=72.0,
    )
    assert dec.readiness.zone is ReadinessZone.YELLOW
    assert dec.host_priority is PriorityLevel.MAINTAIN
    assert dec.arbitration.volume_multiplier == 1.0

    # Core §8.2 公式与 13-14RM 插值 + Banister 脉冲模型
    assert 0.65 < nsca_pct_1rm(13) < 0.67
    assert 0.65 < nsca_pct_1rm(14) < nsca_pct_1rm(13)
    assert epley_estimate_1rm(100.0, 10) == 133.33
    assert brzycki_estimate_1rm(100.0, 10) == 133.33
    delta, next_w, _ = apre_6rm_load_adjustment(10, 100.0)
    assert delta == 2.5 and next_w == 102.5
    db, bf = jackson_pollock_3site_body_fat(Sex.MALE, 32, 45.0)
    assert 1.05 < db < 1.10 and 8.0 < bf < 20.0
    assert classify_blood_pressure_acc_aha(118, 76) == "Normal"
    assert classify_blood_pressure_acc_aha(135, 82) == "Hypertension Stage 1"
    ban = compute_banister_impulse_response(
        {dt.date(2026, 12, 1): 100.0}, dt.date(2026, 12, 1), dt.date(2026, 12, 5)
    )
    assert len(ban) == 5 and ban[dt.date(2026, 12, 1)].ctl_42d == 100.0
