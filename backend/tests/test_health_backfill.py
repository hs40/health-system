"""近 N 天不完整健康数据延迟自愈回补测试（2026-11-30）。"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from app.adapters.garmin import GarminSyncResult, _pick_latest_weight
from app.config import Settings
from app.db.models import AuditEventRow
from app.domain.garmin_standardize import standardize_day
from app.schemas.domain import StandardDaily
from app.services.health_backfill import (
    backfill_recent_incomplete_health,
    refresh_rolling_health,
)
from app.storage.standard_store import get_standard, upsert_standard


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        raw_data_dir=tmp_path / "raw",
        db_path=tmp_path / "db" / "t.db",
        audit_dir=tmp_path / "audit",
        garmin_tokenstore=tmp_path / "tokens",
    )


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


class _FakeGarmin:
    def __init__(
        self,
        new_by_day: dict[dt.date, StandardDaily],
        *,
        fail_days: set[dt.date] | None = None,
    ):
        self.new_by_day = new_by_day
        self.fail_days = fail_days or set()
        self.refreshed: list[dt.date] = []

    def refresh_day(self, day: dt.date, *, window_days: int = 5, datasets=None):
        self.refreshed.append(day)
        if day in self.fail_days:
            raise RuntimeError("network timeout")
        return GarminSyncResult(date=day, superseded=["sleep", "hrv"]), {}

    def standardize(self, day: dt.date) -> StandardDaily:
        return self.new_by_day.get(day, StandardDaily(date=day))


def test_complete_days_trigger_zero_refresh(session, settings):
    today = dt.date(2026, 11, 25)
    for offset in range(1, 5):
        d = today - dt.timedelta(days=offset)
        upsert_standard(
            session,
            StandardDaily(date=d, sleep_duration_sec=25000, hrv_last_night_avg=70.0),
        )
    adapter = _FakeGarmin({})
    repaired = backfill_recent_incomplete_health(session, adapter, today, settings, window_days=5)
    assert repaired == []
    assert adapter.refreshed == []


def test_incomplete_day_is_refreshed_standardized_and_regenerated(session, settings, monkeypatch):
    today = dt.date(2026, 11, 22)
    missing_day = dt.date(2026, 11, 20)
    # 其余 3 天完整，只有 11-20 缺失睡眠和 HRV
    for d in (dt.date(2026, 11, 21), dt.date(2026, 11, 19), dt.date(2026, 11, 18)):
        upsert_standard(
            session,
            StandardDaily(date=d, sleep_duration_sec=25000, hrv_last_night_avg=68.0),
        )
    upsert_standard(session, StandardDaily(date=missing_day))

    regen_calls: list[dt.date] = []
    monkeypatch.setattr(
        "app.services.health_backfill.generate_daily",
        lambda sess, d, cfg, sync_errors=None: regen_calls.append(d),
    )

    adapter = _FakeGarmin(
        {
            missing_day: StandardDaily(
                date=missing_day,
                sleep_duration_sec=26400,
                hrv_last_night_avg=72.0,
                resting_heart_rate=52,
            )
        }
    )

    repaired = backfill_recent_incomplete_health(session, adapter, today, settings, window_days=5)
    assert repaired == [missing_day]
    assert adapter.refreshed == [missing_day]
    assert regen_calls == [missing_day]

    saved = get_standard(session, missing_day)
    assert saved is not None
    assert saved.sleep_duration_sec == 26400
    assert saved.hrv_last_night_avg == 72.0

    auds = session.exec(select(AuditEventRow)).all()
    assert any(a.ref == "healthBackfill:2026-11-20" for a in auds)


def test_unimproved_or_failed_day_is_isolated(session, settings, monkeypatch):
    today = dt.date(2026, 11, 22)
    d1 = dt.date(2026, 11, 21)  # 抛异常
    d2 = dt.date(2026, 11, 20)  # 刷新后仍为空（未佩戴手表）
    d3 = dt.date(2026, 11, 19)  # 成功补回
    upsert_standard(
        session,
        StandardDaily(
            date=dt.date(2026, 11, 18), sleep_duration_sec=24000, hrv_last_night_avg=65.0
        ),
    )
    for d in (d1, d2, d3):
        upsert_standard(session, StandardDaily(date=d))

    regen_calls: list[dt.date] = []
    monkeypatch.setattr(
        "app.services.health_backfill.generate_daily",
        lambda sess, d, cfg, sync_errors=None: regen_calls.append(d),
    )

    adapter = _FakeGarmin(
        {
            d2: StandardDaily(date=d2),
            d3: StandardDaily(date=d3, sleep_duration_sec=21000, hrv_last_night_avg=66.0),
        },
        fail_days={d1},
    )

    repaired = backfill_recent_incomplete_health(session, adapter, today, settings, window_days=5)
    assert repaired == [d3]
    assert regen_calls == [d3]


def test_pick_latest_weight_and_standardize_priority():
    """同日多条体重优先实测最新一条；标准化优先消费 weight_raw。"""
    records = [
        {"weight": 70000, "timestampGMT": 1000, "sourceType": "MANUAL"},
        {"weight": 69200, "timestampGMT": 3000, "sourceType": "MANUAL"},
        {"weight": 71000, "timestampGMT": 5000, "sourceType": "USER_SETTING"},
    ]
    picked = _pick_latest_weight(records)
    assert picked is not None
    assert picked["weight"] == 69200

    # 仅有 USER_SETTING 时仍能回退
    only_setting = [{"weight": 69500, "timestampGMT": 2000, "sourceType": "USER_SETTING"}]
    assert _pick_latest_weight(only_setting)["weight"] == 69500

    # standardize_day 优先取 weight_raw
    sd = standardize_day(
        dt.date(2026, 11, 20),
        summary={"weight": 71000.0},
        weight_raw={"weight": 69100.0},
    )
    assert sd.weight_kg == 69.1


def test_refresh_rolling_health_updates_weight_without_unnecessary_report_regen(
    session, settings, monkeypatch
):
    """5 天滚动刷新：仅补体重/步数时只更新 standard_daily，关键恢复指标变化才重算日报。"""
    today = dt.date(2026, 11, 30)
    d_weight_only = dt.date(2026, 11, 29)
    d_recovery_fixed = dt.date(2026, 11, 28)

    upsert_standard(
        session,
        StandardDaily(
            date=d_weight_only,
            sleep_duration_sec=25000,
            hrv_last_night_avg=70.0,
            resting_heart_rate=50,
            steps=200,
            max_heart_rate=85,
            weight_kg=None,
        ),
    )
    upsert_standard(
        session,
        StandardDaily(date=d_recovery_fixed, sleep_duration_sec=None, hrv_last_night_avg=None),
    )

    class _RollingGarmin:
        def __init__(self):
            self.calls: list[tuple[dt.date, int, tuple | list | None]] = []

        def refresh_day(self, day: dt.date, *, window_days: int = 5, datasets=None):
            self.calls.append((day, window_days, datasets))
            if day == d_weight_only:
                return GarminSyncResult(
                    date=day, written=["weight"], superseded=["daily_summary"]
                ), {}
            if day == d_recovery_fixed:
                return GarminSyncResult(date=day, written=["hrv"], superseded=["sleep"]), {}
            return GarminSyncResult(date=day, skipped=["daily_summary"]), {}

        def standardize(self, day: dt.date) -> StandardDaily:
            if day == d_weight_only:
                return StandardDaily(
                    date=day,
                    sleep_duration_sec=25000,
                    hrv_last_night_avg=70.0,
                    resting_heart_rate=50,
                    steps=9500,
                    max_heart_rate=150,
                    weight_kg=68.9,
                )
            if day == d_recovery_fixed:
                return StandardDaily(
                    date=day,
                    sleep_duration_sec=27000,
                    hrv_last_night_avg=69.0,
                    resting_heart_rate=51,
                )
            return StandardDaily(date=day)

    regen: list[dt.date] = []
    monkeypatch.setattr(
        "app.services.health_backfill.generate_daily",
        lambda sess, d, cfg, sync_errors=None: regen.append(d),
    )

    ga = _RollingGarmin()
    out = refresh_rolling_health(session, ga, today, settings, window_days=3)

    assert out["days_checked"] == 3
    assert out["weight_updated"] == ["2026-11-29"]
    assert out["reports_regenerated"] == ["2026-11-28"]
    assert regen == [d_recovery_fixed]

    sd_w = get_standard(session, d_weight_only)
    assert sd_w is not None and sd_w.weight_kg == 68.9 and sd_w.steps == 9500
    assert sd_w.max_heart_rate == 150
