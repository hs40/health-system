"""生活日志净化（零艾司唑仑）、周均体重四档温和预警、血氧警示与哑铃配置测试。"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

from app.config import Settings
from app.db.models import EnvironmentDailyRow, TrainingSessionRow, WeeklyPlanRow
from app.domain.daily_adjustment import CoachDecision, CoachRuleInput, evaluate_daily_adjustment
from app.domain.lifestyle import evaluate_weekly_weight_alerts, parse_lifestyle_raw
from app.main import app
from app.schemas.api import SystemConfigUpdateRequest, WeeklyPlan
from app.schemas.domain import StandardDaily, TrainingSession, WeekPlanDay
from app.schemas.enums import SessionStatus, Sport
from app.services.daily_coach_service import _upsert_session_row as _upsert_session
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


def test_no_estazolam_code_or_rules_left_in_backend_app():
    app_root = Path(__file__).resolve().parent.parent / "app"
    hits = []
    for p in app_root.rglob("*.py"):
        txt = p.read_text(encoding="utf-8")
        if "estazolam" in txt.lower() or "艾司唑仑" in txt:
            hits.append(str(p.relative_to(app_root)))
    assert hits == [], f"后端仍残留艾司唑仑引用: {hits}"


def test_parse_lifestyle_raw_alcohol_and_night_shift_ignores_legacy_sleep_meds():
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
                "name": "安眠药",
                "logStatus": "YES",
                "details": [{"amount": 2}],
            },
            {"behaviourId": 3721, "name": "夜班", "logStatus": "YES"},
        ],
    }
    parsed = parse_lifestyle_raw(raw, d)
    assert parsed["alcohol"] is True
    assert parsed["alcohol_label"] == "啤酒 3 瓶"
    assert parsed["night_shift"] is True
    assert "estazolam_mg" not in parsed
    assert "estazolam_tier" not in parsed


@pytest.mark.parametrize(
    ("delta", "expected_code", "expected_level"),
    [
        (-1.2, "weight_weekly_drop_gt_1kg", "warn"),
        (-0.7, "weight_weekly_drop_gt_05kg", "info"),
        (-0.5, None, None),
        (0.0, None, None),
        (0.5, None, None),
        (0.7, "weight_weekly_gain_gt_05kg", "info"),
        (1.2, "weight_weekly_gain_gt_1kg", "warn"),
    ],
)
def test_weekly_weight_alerts_four_mutually_exclusive_tiers(delta, expected_code, expected_level):
    prev_w = [75.0, 75.0, 75.0, 75.0]
    cur_w = [round(75.0 + delta, 2)] * 4
    summary, alerts = evaluate_weekly_weight_alerts(cur_w, prev_w)
    assert summary["comparable"] is True
    assert summary["alert_code"] == expected_code
    assert summary["alert_level"] == expected_level
    if expected_code is None:
        assert alerts == []
    else:
        assert len(alerts) == 1
        assert alerts[0]["code"] == expected_code
        assert alerts[0]["level"] == expected_level


def test_weekly_weight_alerts_require_at_least_3_days_both_windows():
    summary, alerts = evaluate_weekly_weight_alerts([73.0, 73.0], [75.0, 75.0, 75.0])
    assert summary["comparable"] is False
    assert alerts == []
    summary2, alerts2 = evaluate_weekly_weight_alerts([73.0, 73.0, 73.0], [75.0, 75.0])
    assert summary2["comparable"] is False
    assert alerts2 == []


def test_weight_alert_does_not_lock_or_downgrade_training():
    """体重四档温和警示绝不自动降级或锁死训练计划。"""
    verdict = evaluate_daily_adjustment(
        CoachRuleInput(
            on_date=dt.date(2026, 12, 3),
            sleep_hours=7.5,
            sleep_score=80,
            hrv_status="BALANCED",
            body_battery_morning=78,
            acwr=1.05,
            planned_session=TrainingSession(
                id="s-run",
                date=dt.date(2026, 12, 3),
                sport=Sport.RUNNING,
                name="轻松跑",
                target_hr_zone="Z2",
                duration_min=45,
            ),
        )
    )
    assert verdict.decision is CoachDecision.MAINTAIN


def test_daily_and_weekly_report_lifestyle_spo2_and_weight_alerts(tmp_path):
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    s = _settings(tmp_path)
    garmin = s.raw_data_dir / "garmin"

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
            ]
        },
    )
    _write_json(garmin / "spo2" / "2026-12-03.json", {"lowestSpO2": 78, "averageSpO2": 93.0})
    _write_json(
        garmin / "lifestyle_logging" / "2026-12-03.json",
        {"dailyLogsReport": [{"behaviourId": 3721, "name": "夜班", "logStatus": "YES"}]},
    )
    _write_json(garmin / "spo2" / "2026-12-04.json", {"lowestSpO2": 84, "averageSpO2": 95.0})

    with Session(engine) as sess:
        # 上周（11-23..11-29）均重 76.0，本周（11-30..12-06）均重 74.8（-1.2kg -> warn）
        for offset in range(7):
            upsert_standard(
                sess,
                StandardDaily(
                    date=dt.date(2026, 11, 23) + dt.timedelta(days=offset),
                    resting_heart_rate=52,
                    hrv_last_night_avg=62.0,
                    hrv_status="BALANCED",
                    sleep_duration_sec=int(7.2 * 3600),
                    sleep_score=78,
                    body_battery_morning=75,
                    weight_kg=76.0,
                ),
            )
        for day_num in (30, 1, 2):
            d = dt.date(2026, 11, 30) if day_num == 30 else dt.date(2026, 12, day_num)
            upsert_standard(
                sess,
                StandardDaily(
                    date=d,
                    resting_heart_rate=52,
                    hrv_last_night_avg=62.0,
                    hrv_status="BALANCED",
                    sleep_duration_sec=int(7.2 * 3600),
                    sleep_score=78,
                    body_battery_morning=75,
                    weight_kg=74.8,
                ),
            )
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
                weight_kg=74.8,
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
                weight_kg=74.8,
            ),
        )

        rep = generate_daily(sess, dt.date(2026, 12, 3), s)
        assert rep.lifestyle is not None
        assert rep.lifestyle["alcohol_prev"] is True
        assert rep.lifestyle["spo2_below_80"] is True
        codes = [a["code"] for a in rep.lifestyle["gentle_alerts"]]
        assert "spo2_below_80" in codes
        assert "weight_weekly_drop_gt_05kg" in codes
        assert any("80%" in adv for adv in rep.advisory)

        rep_next = generate_daily(sess, dt.date(2026, 12, 4), s)
        assert rep_next.lifestyle is not None
        assert rep_next.lifestyle["night_shift_prev"] is True

        weekly = generate_weekly(sess, dt.date(2026, 11, 30), s)
        assert weekly.lifestyle is not None
        assert weekly.lifestyle["alcohol_days"] == 1
        assert weekly.lifestyle["spo2_below_80_days"] == 1
        assert "2026-12-03" in weekly.plan_vs_actual["night_shift_days"]
        w_codes = [a["code"] for a in weekly.lifestyle["gentle_alerts"]]
        assert "weekly_spo2_below_80" in w_codes
        assert "weight_weekly_drop_gt_1kg" in w_codes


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
                status="confirmed",
                version=1,
            )
        )
        sess.commit()

        prop_run = generate_daily_proposal(sess, run_day, s, use_llm=False)
        assert prop_run.decision == "WEATHER_SWAP"
        assert prop_run.proposed_session is not None
        assert prop_run.proposed_session.sport is Sport.INDOOR_CARDIO

        prop_rest = generate_daily_proposal(sess, rest_day, s, use_llm=False)
        assert prop_rest.decision == "MAINTAIN"
        assert prop_rest.proposed_session is None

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
