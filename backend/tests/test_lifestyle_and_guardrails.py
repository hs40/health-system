"""生活日志显式展示、饮酒+0.5mg 艾司唑仑血氧警示、调课防锁定与哑铃配置测试。"""

from __future__ import annotations

import datetime as dt
import json

from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

from app.config import Settings
from app.db.models import EnvironmentDailyRow, TrainingSessionRow, WeeklyPlanRow
from app.domain.lifestyle import parse_lifestyle_raw
from app.main import app
from app.schemas.api import SystemConfigUpdateRequest, WeeklyPlan
from app.schemas.domain import StandardDaily, TrainingSession, WeekPlanDay
from app.schemas.enums import SessionStatus, Sport
from app.services.coach_service import _upsert_session
from app.services.daily_coach_service import generate_daily_proposal
from app.services.reports.daily_report import generate_daily
from app.services.reports.period_report import generate_weekly
from app.storage.config_store import effective_training_profile
from app.storage.standard_store import upsert_standard


def _settings(tmp_path) -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        raw_data_dir=tmp_path / "raw",
        db_path=tmp_path / "db" / "health.db",
        audit_dir=tmp_path / "audit",
        garmin_tokenstore=tmp_path / "tokens",
    )


def _write_json(path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def test_parse_lifestyle_raw_alcohol_estazolam_and_night_shift():
    d = dt.date(2026, 12, 3)
    raw = {
        "calendarDate": "2026-12-03",
        "dailyLogsReport": [
            {
                "behaviourId": 1,
                "name": "Alcohol",
                "logStatus": "YES",
                "details": [{"subTypeName": "BEER", "amount": 3}],
            },
            {
                "behaviourId": 9916,
                "name": "安眠药（艾司唑仑0.25mg）",
                "logStatus": "YES",
                "details": [{"amount": 2}],
            },
            {"behaviourId": 3721, "name": "夜班", "logStatus": "YES"},
        ],
    }
    parsed = parse_lifestyle_raw(raw, d)
    assert parsed["alcohol"] is True
    assert parsed["alcohol_label"] == "啤酒 3 瓶"
    assert parsed["estazolam_mg"] == 0.5
    assert parsed["estazolam_tier"] == "0.5mg"
    assert parsed["night_shift"] is True


def test_daily_and_weekly_report_lifestyle_and_combo_spo2_gentle_alert(tmp_path):
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    s = _settings(tmp_path)
    garmin = s.raw_data_dir / "garmin"

    # 2026-12-02 (周一) 晚：饮酒 + 0.5mg 艾司唑仑 → 2026-12-03 早间日报最低 SpO2 78% (<80%)
    _write_json(
        garmin / "lifestyle_logging" / "2026-12-02.json",
        {
            "dailyLogsReport": [
                {
                    "behaviourId": 1,
                    "name": "Alcohol",
                    "logStatus": "YES",
                    "details": [{"subTypeName": "SPIRIT", "amount": 3}],
                },
                {
                    "behaviourId": 9916,
                    "name": "安眠药（艾司唑仑0.25mg）",
                    "logStatus": "YES",
                    "details": [{"amount": 2}],
                },
            ]
        },
    )
    _write_json(garmin / "spo2" / "2026-12-03.json", {"lowestSpO2": 78, "averageSpO2": 93.0})

    # 2026-12-03 晚：0.25mg 艾司唑仑 + 夜班
    _write_json(
        garmin / "lifestyle_logging" / "2026-12-03.json",
        {
            "dailyLogsReport": [
                {
                    "behaviourId": 9916,
                    "name": "安眠药（艾司唑仑0.25mg）",
                    "logStatus": "YES",
                    "details": [{"amount": 1}],
                },
                {"behaviourId": 3721, "name": "夜班", "logStatus": "YES"},
            ]
        },
    )
    _write_json(garmin / "spo2" / "2026-12-04.json", {"lowestSpO2": 84, "averageSpO2": 95.0})

    with Session(engine) as sess:
        upsert_standard(
            sess,
            StandardDaily(
                date=dt.date(2026, 12, 3),
                resting_heart_rate=54,
                hrv_last_night_avg=48.0,
                hrv_status="LOW",
                sleep_duration_sec=int(6.2 * 3600),
                sleep_score=52,
                body_battery_morning=38,
            ),
        )
        upsert_standard(
            sess,
            StandardDaily(
                date=dt.date(2026, 12, 4),
                resting_heart_rate=51,
                hrv_last_night_avg=66.0,
                hrv_status="BALANCED",
                sleep_duration_sec=int(6.0 * 3600),
                sleep_score=74,
                body_battery_morning=66,
            ),
        )

        rep_combo = generate_daily(sess, dt.date(2026, 12, 3), s)
        assert rep_combo.lifestyle is not None
        assert rep_combo.lifestyle["alcohol_prev"] is True
        assert rep_combo.lifestyle["alcohol_day_plus_1_crash"] is True
        assert rep_combo.lifestyle["estazolam_prev_tier"] == "0.5mg"
        assert rep_combo.lifestyle["spo2_lowest"] == 78
        assert rep_combo.lifestyle["spo2_below_80"] is True
        assert rep_combo.lifestyle["alcohol_estazolam_05_combo"] is True
        codes = [a["code"] for a in rep_combo.lifestyle["gentle_alerts"]]
        assert "alcohol_estazolam_05_spo2_below_80" in codes
        assert any("80%" in adv for adv in rep_combo.advisory)

        rep_next = generate_daily(sess, dt.date(2026, 12, 4), s)
        assert rep_next.lifestyle is not None
        assert rep_next.lifestyle["estazolam_prev_tier"] == "0.25mg"
        assert rep_next.lifestyle["night_shift_prev"] is True

        weekly = generate_weekly(sess, dt.date(2026, 11, 30), s)
        assert weekly.lifestyle is not None
        assert weekly.lifestyle["alcohol_days"] == 1
        assert weekly.lifestyle["estazolam_025_days"] == 1
        assert weekly.lifestyle["estazolam_050_days"] == 1
        assert weekly.lifestyle["spo2_below_80_days"] == 1
        assert weekly.lifestyle["combo_with_spo2_below_80_days"] == 1
        assert "2026-12-03" in weekly.plan_vs_actual["night_shift_days"]
        assert weekly.lifestyle["gentle_alerts"]


def test_daily_coach_weather_attribute_rest_day_and_upsert_sport_update(tmp_path):
    """验证：天气不报 AttributeError；休息日不生成力量课；_upsert_session 同步更新 sport 列。"""
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    s = _settings(tmp_path)
    monday = dt.date(2026, 11, 30)
    run_day = dt.date(2026, 12, 1)
    rest_day = dt.date(2026, 12, 2)

    with Session(engine) as sess:
        upsert_standard(
            sess,
            StandardDaily(
                date=run_day,
                resting_heart_rate=50,
                hrv_last_night_avg=68.0,
                hrv_status="BALANCED",
                sleep_duration_sec=int(7.6 * 3600),
                sleep_score=82,
                body_battery_morning=80,
            ),
        )
        # 休息日设置常规恢复（不触发 UPGRADE_MAKEUP），验证 MAINTAIN + planned=None 不伪造力量课
        upsert_standard(
            sess,
            StandardDaily(
                date=rest_day,
                resting_heart_rate=52,
                hrv_last_night_avg=64.0,
                hrv_status="BALANCED",
                sleep_duration_sec=int(7.0 * 3600),
                sleep_score=70,
                body_battery_morning=68,
            ),
        )
        # 存在寒冷环境记录 → 以前 daily_coach_service 读取 env_dec.force_indoor 会抛 AttributeError
        sess.add(
            EnvironmentDailyRow(
                date=run_day,
                available=True,
                temp_c=2.5,
                is_rain=False,
                is_snow=False,
                weather_text="晴",
            )
        )
        wp = WeeklyPlan(
            week_start=monday,
            days=[
                WeekPlanDay(
                    date=monday + dt.timedelta(days=i),
                    weekday=i,
                    session=(
                        TrainingSession(
                            id=f"s-{i}",
                            date=monday + dt.timedelta(days=i),
                            sport=Sport.RUNNING,
                            name="轻松有氧跑 45min",
                            target_hr_zone="Z2",
                            duration_min=45,
                            status=SessionStatus.DRAFT,
                        )
                        if (monday + dt.timedelta(days=i)) == run_day
                        else None
                    ),
                )
                for i in range(7)
            ],
        )
        sess.add(
            WeeklyPlanRow(
                week_start=monday,
                payload=wp.model_dump(mode="json"),
                status="draft",
                version=1,
            )
        )
        sess.commit()

        # 寒冷天气原定跑步 → 切换为 indoorCardio，绝不是 strength
        prop_run = generate_daily_proposal(sess, run_day, s, use_llm=False)
        assert prop_run.decision == "WEATHER_SWAP"
        assert prop_run.proposed_session is not None
        assert prop_run.proposed_session.sport is Sport.INDOOR_CARDIO

        # 原定休息日 + MAINTAIN → 不调用 LLM，不伪造力量课
        prop_rest = generate_daily_proposal(sess, rest_day, s, use_llm=False)
        assert prop_rest.decision == "MAINTAIN"
        assert prop_rest.proposed_session is None

        # _upsert_session 从 strength 覆盖为 running 时，sport/name 列必须同步更新
        str_ts = TrainingSession(
            id=f"session-{run_day.isoformat()}",
            date=run_day,
            sport=Sport.STRENGTH,
            name="旧力量课",
            duration_min=40,
            status=SessionStatus.DRAFT,
        )
        _upsert_session(sess, str_ts)
        run_ts = TrainingSession(
            id=f"session-{run_day.isoformat()}",
            date=run_day,
            sport=Sport.RUNNING,
            name="新轻松跑",
            duration_min=45,
            target_hr_zone="Z2",
            status=SessionStatus.DRAFT,
        )
        _upsert_session(sess, run_ts)
        row = sess.get(TrainingSessionRow, f"session-{run_day.isoformat()}")
        assert row is not None
        assert row.sport == "running"
        assert row.name == "新轻松跑"


def test_ops_config_update_dumbbell_weights(tmp_path, monkeypatch):
    from app.api.ops import update_runtime_config

    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    s = _settings(tmp_path)
    monkeypatch.setattr("app.api.ops.get_settings", lambda: s)

    with Session(engine) as sess:
        res = update_runtime_config(
            SystemConfigUpdateRequest(
                dumbbell_weights_kg=[8.0, 4.0, 4.0, 9.5], dumbbell_is_pair=True
            ),
            sess,
        )
        assert res.dumbbell_weights_kg == [4.0, 8.0, 9.5]
        assert res.dumbbell_is_pair is True
        prof = effective_training_profile(sess, s)
        assert prof.dumbbell_weights_kg == (4.0, 8.0, 9.5)
        assert TestClient(app) is not None
