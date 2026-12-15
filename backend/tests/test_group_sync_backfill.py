"""合并测试组 3A：重算编排、健康数据回补、同步韧性/状态/刷新、前日回补与日同步 CLI。"""

from __future__ import annotations

import datetime as dt
import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest
from sqlmodel import Session, select

from app.adapters.garmin import (
    DATASETS,
    ROLLING_HEALTH_DATASETS,
    GarminAdapter,
    GarminSyncResult,
    _pick_latest_weight,
)
from app.api import ops as ops_api
from app.config import Settings
from app.db.models import AcwrRow, AuditEventRow, DailyReportRow, TaskRunRow
from app.domain.garmin_standardize import standardize_day
from app.domain.load import CHRONIC_CTL_DAYS, acwr_for
from app.errors import AppError
from app.schemas.domain import AcwrSnapshot, StandardDaily
from app.schemas.enums import AuditCategory, ErrorCode, TaskStatus, TaskType
from app.services import daily_pipeline, recompute_service, report_service
from app.services.health_backfill import backfill_recent_incomplete_health, refresh_rolling_health
from app.services.sync_status import build_sync_status, verification_message
from app.storage import raw_store, task_state
from app.storage.derived_store import load_range, upsert_acwr
from app.storage.standard_store import get_standard, upsert_standard
from tests.conftest import make_settings

TODAY = dt.date.today()
START = TODAY - dt.timedelta(days=40)
SCRIPT_DAILY = Path(__file__).resolve().parents[1] / "scripts" / "daily_sync.py"


def _seed_std(session: Session, start: dt.date, days: int) -> None:
    for i in range(days):
        upsert_standard(
            session,
            StandardDaily(
                date=start + dt.timedelta(days=i), resting_heart_rate=50, max_heart_rate=180,
                hrv_last_night_avg=60.0, sleep_duration_sec=8 * 3600, steps=8000,
                body_battery_wake=70,
            ),
        )


def _patch_min_standardize(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        GarminAdapter, "standardize",
        lambda self, day: StandardDaily(
            date=day, resting_heart_rate=50, max_heart_rate=180, hrv_last_night_avg=60.0,
            sleep_duration_sec=8 * 3600, steps=8000, body_battery_wake=70,
        ),
    )


@pytest.fixture()
def recompute_wire(monkeypatch, test_settings):
    monkeypatch.setattr(recompute_service, "_settings", lambda: test_settings)
    state: dict[dt.date, list[dict]] = {}
    monkeypatch.setattr(
        raw_store, "read_raw_json",
        lambda _root, ds, day: state.get(day) if ds == "activities" else None,
    )
    return state


# ============================================================
# 1. 重算编排（需求第 10 章 + Q4 + 崩溃恢复 + 聚合重生成）
# ============================================================
def test_recompute_range_backfill_acwr_and_reports(db_session, recompute_wire) -> None:
    _seed_std(db_session, START, 41)
    earliest = TODAY - dt.timedelta(days=5)
    day_load = TODAY - dt.timedelta(days=3)
    recompute_wire[day_load] = [
        {"activityType": {"typeKey": "running"}, "duration": 1800, "averageHR": 140}
    ]
    assert load_range(db_session, day_load, day_load) == []

    # 10.6：先生成历史日报，验证重算会提升版本并覆盖区间内每一天
    hist = TODAY - dt.timedelta(days=10)
    report_service.generate_daily(db_session, hist, recompute_service._settings())
    orig_ver = db_session.exec(
        select(DailyReportRow).where(DailyReportRow.date == hist)
    ).first().version

    out = recompute_service.request(db_session, earliest)
    assert out["from"] == earliest.isoformat() and out["to"] == TODAY.isoformat()
    assert out["days"] == 6 and out["status"] == TaskStatus.SUCCESS.value
    assert out["daily_report_generated"] is True
    rows_load = load_range(db_session, day_load, day_load)
    assert len(rows_load) == 1 and rows_load[0].combined > 0

    # 任务登记在 task_run；结束后外部可再次生成当天日报覆盖
    tr = db_session.get(TaskRunRow, out["task_id"])
    assert tr.task_type == TaskType.RECOMPUTE.value and tr.status == TaskStatus.SUCCESS.value
    assert tr.finished_at is not None
    report_service.generate_daily(db_session, TODAY, recompute_service._settings())
    today_rows = db_session.exec(select(DailyReportRow).where(DailyReportRow.date == TODAY)).all()
    assert len(today_rows) == 1 and today_rows[0].version >= 2

    # 区间内每一天都有日报
    dates = {r.date for r in db_session.exec(select(DailyReportRow)).all()}
    assert {earliest + dt.timedelta(days=i) for i in range(6)} <= dates

    # 历史日重算刷新版本 + 全程 ACWR 回放一致
    big = TODAY - dt.timedelta(days=20)
    recompute_wire[big] = [
        {"activityType": {"typeKey": "running"}, "duration": 5400, "averageHR": 155}
    ]
    recompute_service.request(db_session, big)
    hist_row = db_session.exec(select(DailyReportRow).where(DailyReportRow.date == hist)).first()
    assert hist_row.version > orig_ver

    loads = {x.date: x.combined for x in load_range(db_session, START, TODAY)}
    for delta in (20, 15, 10, 7, 1, 0):
        d = TODAY - dt.timedelta(days=delta)
        exp = acwr_for(loads, d, lookback_start=d - dt.timedelta(days=CHRONIC_CTL_DAYS * 2))
        row = db_session.exec(select(AcwrRow).where(AcwrRow.date == d)).first()
        assert row is not None
        assert row.atl_7d == pytest.approx(exp.acute_ewma, rel=1e-6)
        assert row.ctl_42d == pytest.approx(exp.chronic_ewma, rel=1e-6)


def test_recompute_merge_queue_q4_block_and_pending_preservation(
    db_session, recompute_wire, monkeypatch
) -> None:
    _seed_std(db_session, START, 41)
    running = task_state.begin(
        db_session, TaskType.RECOMPUTE, "recompute:running-demo", checkpoint="from=x"
    )
    assert recompute_service.blocking_task(db_session) is not None
    assert recompute_service.running_task(db_session) is not None
    assert running.status == TaskStatus.RETRY.value

    # Q4：执行期间生成日报被 409 拦截
    with pytest.raises(AppError) as ei:
        report_service.generate_daily(db_session, TODAY, recompute_service._settings())
    assert ei.value.code == ErrorCode.TASK_IN_PROGRESS and ei.value.http_status == 409

    # 10.3/10.4：执行中收到新变更 → 合并队列，不新建 TaskRunRow
    before = len(db_session.exec(select(TaskRunRow)).all())
    queued = TODAY - dt.timedelta(days=9)
    out = recompute_service.request(db_session, queued)
    assert out["merged"] is True and out["task_id"] == running.id
    assert out["queued_from"] == queued.isoformat()
    assert len(db_session.exec(select(TaskRunRow)).all()) == before

    task_state.finish(db_session, running.id, TaskStatus.SUCCESS)
    assert recompute_service.is_running(db_session) is False
    out2 = recompute_service.request(db_session, TODAY - dt.timedelta(days=1))
    assert out2["merged"] is False and out2["from"] == queued.isoformat()

    # v5.0.6 P2-9：run() 结束后若存在执行中写入的 pending，清空标记并自动衔接排空一轮
    orig = report_service.recompute_day_load
    fired = {"v": False}

    def hook(s, day, st):
        if not fired["v"]:
            fired["v"] = True
            recompute_service.request(s, TODAY - dt.timedelta(days=20))
        return orig(s, day, st)

    monkeypatch.setattr(report_service, "recompute_day_load", hook)
    out3 = recompute_service.request(db_session, TODAY - dt.timedelta(days=3))
    row3 = db_session.get(TaskRunRow, out3["task_id"])
    assert out3["from"] == (TODAY - dt.timedelta(days=20)).isoformat()
    assert recompute_service._pending_start(row3) is None


def test_recompute_crash_recovery_per_day_isolation_and_aggregates(
    db_session, recompute_wire, test_settings, monkeypatch
) -> None:
    # 慢性 EWMA 为 0 时 acwr_42d 存 NULL
    d_zero = dt.date(2026, 10, 20)
    upsert_acwr(db_session, AcwrSnapshot(date=d_zero, ctl_42d=0.0, atl_7d=0.0, acwr_42d=None))
    assert db_session.exec(select(AcwrRow).where(AcwrRow.date == d_zero)).first().acwr_42d is None

    # 僵尸任务收割（blocking_task + generate_daily 自收割）
    z1 = task_state.begin(db_session, TaskType.RECOMPUTE, "recompute:z1", checkpoint="from=x")
    z1.started_at = dt.datetime.now() - dt.timedelta(hours=8)
    db_session.add(z1)
    db_session.commit()
    assert recompute_service.blocking_task(db_session) is None
    db_session.refresh(z1)
    assert z1.status == TaskStatus.FAILED.value and z1.finished_at is not None

    _seed_std(db_session, START, 41)
    z2 = task_state.begin(db_session, TaskType.RECOMPUTE, "recompute:z2", checkpoint="from=x")
    z2.started_at = dt.datetime.now() - dt.timedelta(hours=7)
    db_session.add(z2)
    db_session.commit()
    rep = report_service.generate_daily(db_session, TODAY, test_settings)
    assert rep.date == TODAY
    db_session.refresh(z2)
    assert z2.status == TaskStatus.FAILED.value and z2.finished_at is not None

    # 单日异常不毒化 session，后续日仍正常计算并落终态
    boom, good = TODAY - dt.timedelta(days=10), TODAY - dt.timedelta(days=9)
    recompute_wire[good] = [
        {"activityType": {"typeKey": "running"}, "duration": 1800, "averageHR": 145}
    ]
    orig = report_service.recompute_day_load
    monkeypatch.setattr(
        report_service, "recompute_day_load",
        lambda s, day, st: (_ for _ in ()).throw(RuntimeError("单日失败"))
        if day == boom else orig(s, day, st),
    )
    out = recompute_service.request(db_session, boom)
    assert any(boom.isoformat() in e for e in out["errors"])
    assert load_range(db_session, good, good) and recompute_service.running_task(db_session) is None
    latest = db_session.exec(select(TaskRunRow).order_by(TaskRunRow.started_at.desc())).first()
    assert latest.status in {TaskStatus.PARTIAL.value, TaskStatus.FAILED.value}

    # 聚合层周/月范围与重生成
    assert recompute_service.week_starts_in_range(dt.date(2026, 10, 1), dt.date(2026, 10, 14)) == [
        dt.date(2026, 9, 28), dt.date(2026, 10, 5), dt.date(2026, 10, 12)
    ]
    assert recompute_service.months_in_range(dt.date(2026, 10, 1), dt.date(2026, 11, 15)) == [
        "2026-10", "2026-11"
    ]
    assert recompute_service.months_in_range(dt.date(2025, 12, 1), dt.date(2026, 1, 31)) == [
        "2025-12", "2026-01"
    ]
    agg = recompute_service.regenerate_aggregates(
        db_session, dt.date(2026, 10, 1), dt.date(2026, 10, 14), test_settings
    )
    assert agg == {"weekly": 3, "monthly": 1}


# ============================================================
# 2. 健康数据延迟自愈回补与 5 天滚动刷新
# ============================================================
class _FakeBackfillGarmin:
    def __init__(self, by_day: dict[dt.date, StandardDaily], *, fail: set[dt.date] | None = None):
        self.by_day, self.fail, self.refreshed = by_day, fail or set(), []

    def refresh_day(self, day: dt.date, *, window_days: int = 5, datasets=None):
        self.refreshed.append(day)
        if day in self.fail:
            raise RuntimeError("network timeout")
        return GarminSyncResult(date=day, superseded=["sleep", "hrv"]), {}

    def standardize(self, day: dt.date) -> StandardDaily:
        return self.by_day.get(day, StandardDaily(date=day))


def test_health_backfill_complete_incomplete_and_isolation(
    db_session, test_settings, monkeypatch
) -> None:
    # 完整日零刷新
    t1 = dt.date(2026, 11, 25)
    for off in range(1, 5):
        upsert_standard(
            db_session,
            StandardDaily(
                date=t1 - dt.timedelta(days=off), sleep_duration_sec=25000, hrv_last_night_avg=70.0
            ),
        )
    ga0 = _FakeBackfillGarmin({})
    assert backfill_recent_incomplete_health(
        db_session, ga0, t1, test_settings, window_days=5
    ) == []
    assert ga0.refreshed == []

    # 不完整日修复 + 异常/空日隔离
    t2 = dt.date(2026, 11, 22)
    d_fail, d_empty, d_ok = dt.date(2026, 11, 21), dt.date(2026, 11, 20), dt.date(2026, 11, 19)
    upsert_standard(
        db_session,
        StandardDaily(
            date=dt.date(2026, 11, 18), sleep_duration_sec=24000, hrv_last_night_avg=65.0
        ),
    )
    for d in (d_fail, d_empty, d_ok):
        upsert_standard(db_session, StandardDaily(date=d))

    regen: list[dt.date] = []
    monkeypatch.setattr(
        "app.services.health_backfill.generate_daily",
        lambda _s, d, _c, sync_errors=None: regen.append(d),
    )
    ga = _FakeBackfillGarmin(
        {
            d_empty: StandardDaily(date=d_empty),
            d_ok: StandardDaily(
                date=d_ok, sleep_duration_sec=26400, hrv_last_night_avg=72.0, resting_heart_rate=52
            ),
        },
        fail={d_fail},
    )
    repaired = backfill_recent_incomplete_health(db_session, ga, t2, test_settings, window_days=5)
    assert repaired == [d_ok] and regen == [d_ok]
    saved = get_standard(db_session, d_ok)
    assert saved is not None and saved.sleep_duration_sec == 26400
    assert saved.hrv_last_night_avg == 72.0
    assert any(a.ref == f"healthBackfill:{d_ok.isoformat()}" for a in db_session.exec(
        select(AuditEventRow)
    ).all())


def test_weight_priority_and_rolling_health_refresh(db_session, test_settings, monkeypatch) -> None:
    recs = [
        {"weight": 70000, "timestampGMT": 1000, "sourceType": "MANUAL"},
        {"weight": 69200, "timestampGMT": 3000, "sourceType": "MANUAL"},
        {"weight": 71000, "timestampGMT": 5000, "sourceType": "USER_SETTING"},
    ]
    assert _pick_latest_weight(recs)["weight"] == 69200
    assert _pick_latest_weight(
        [{"weight": 69500, "timestampGMT": 2000, "sourceType": "USER_SETTING"}]
    )["weight"] == 69500
    assert standardize_day(
        dt.date(2026, 11, 20), summary={"weight": 71000.0}, weight_raw={"weight": 69100.0}
    ).weight_kg == 69.1

    today, d_w, d_r = dt.date(2026, 11, 30), dt.date(2026, 11, 29), dt.date(2026, 11, 28)
    upsert_standard(
        db_session,
        StandardDaily(
            date=d_w, sleep_duration_sec=25000, hrv_last_night_avg=70.0,
            resting_heart_rate=50, steps=200, max_heart_rate=85, weight_kg=None,
        ),
    )
    upsert_standard(db_session, StandardDaily(date=d_r))

    class _RollingGarmin:
        def refresh_day(self, day: dt.date, *, window_days: int = 5, datasets=None):
            if day == d_w:
                return GarminSyncResult(
                    date=day, written=["weight"], superseded=["daily_summary"]
                ), {}
            if day == d_r:
                return GarminSyncResult(date=day, written=["hrv"], superseded=["sleep"]), {}
            return GarminSyncResult(date=day, skipped=["daily_summary"]), {}

        def standardize(self, day: dt.date) -> StandardDaily:
            if day == d_w:
                return StandardDaily(
                    date=day, sleep_duration_sec=25000, hrv_last_night_avg=70.0,
                    resting_heart_rate=50, steps=9500, max_heart_rate=150, weight_kg=68.9,
                )
            if day == d_r:
                return StandardDaily(
                    date=day, sleep_duration_sec=27000, hrv_last_night_avg=69.0,
                    resting_heart_rate=51,
                )
            return StandardDaily(date=day)

    regen: list[dt.date] = []
    monkeypatch.setattr(
        "app.services.health_backfill.generate_daily",
        lambda _s, d, _c, sync_errors=None: regen.append(d),
    )
    out = refresh_rolling_health(db_session, _RollingGarmin(), today, test_settings, window_days=3)
    assert out["days_checked"] == 3 and out["weight_updated"] == ["2026-11-29"]
    assert out["reports_regenerated"] == ["2026-11-28"] and regen == [d_r]
    sd_w = get_standard(db_session, d_w)
    assert sd_w.weight_kg == 68.9 and sd_w.steps == 9500 and sd_w.max_heart_rate == 150


# ============================================================
# 3. 同步韧性、状态快照、refresh 透传、前日回补与占位睡眠替换
# ============================================================
def test_sync_failure_resilience_and_lifestyle_overwrite(
    db_session, test_settings, monkeypatch
) -> None:
    day = dt.date(2026, 10, 27)
    err_msg = "Garmin 登录失败：Failed to retrieve social profile"
    monkeypatch.setattr(
        GarminAdapter, "client",
        lambda self: (_ for _ in ()).throw(AppError(ErrorCode.EXTERNAL_UNKNOWN, err_msg)),
    )
    res = GarminAdapter(test_settings).sync_day(day)
    assert res.status == "failed" and res.written == [] and res.fetched == []
    assert set(res.errors) == set(DATASETS) and all(err_msg in m for m in res.errors.values())

    _patch_min_standardize(monkeypatch)
    sync, report = daily_pipeline.run_daily(db_session, day, test_settings)
    assert sync.status == "failed" and report.date == day
    assert any("活动数据同步失败" in x for x in report.limitations)
    auds = db_session.exec(
        select(AuditEventRow).where(
            AuditEventRow.category == AuditCategory.DATA_SOURCE.value,
            AuditEventRow.ref == day.isoformat(),
        )
    ).all()
    assert auds and auds[-1].detail["status"] == "failed" and auds[-1].detail["errors"]

    # lifestyle_logging 进滚动刷新并可覆盖同日空白模板
    assert "lifestyle_logging" in ROLLING_HEALTH_DATASETS
    adapter = GarminAdapter(test_settings)
    calls = {"n": 0}

    def _get_life(d: str):
        calls["n"] += 1
        return {
            "calendarDate": d,
            "dailyLogsReport": [{"name": "Alcohol"} if calls["n"] == 1
                                else {"name": "Alcohol", "logStatus": "YES"}],
        }

    monkeypatch.setattr(adapter, "client", lambda: type("_G", (), {
        "get_lifestyle_logging_data": staticmethod(_get_life)
    })())
    assert "lifestyle_logging" in adapter.sync_day(TODAY, datasets=["lifestyle_logging"]).written
    assert "lifestyle_logging" in adapter.sync_day(TODAY, datasets=["lifestyle_logging"]).written
    assert adapter.read_raw("lifestyle_logging", TODAY)["dailyLogsReport"][0]["logStatus"] == "YES"


def test_sync_status_and_refresh_forwarding(db_session, tmp_path: Path, monkeypatch) -> None:
    # 校验失败消息幂等 + 零差异静默
    m = verification_message(db_session, diff_total=3, report_path="cloud-verify-x.json")
    assert m is not None and m.title.startswith("数据校验失败")
    assert "3" in m.body and "cloud-verify-x.json" in m.body
    assert verification_message(db_session, diff_total=0, report_path=None) is None
    assert verification_message(db_session, diff_total=2, report_path="r1.json") is not None
    assert verification_message(db_session, diff_total=2, report_path="r1.json") is None

    # 覆盖率快照与运维台端点
    raw = tmp_path / "raw" / "garmin"
    for name, dates in (("daily_summary", ["2026-10-18", "2026-10-19", "2026-10-20"]),
                        ("weight", ["2026-10-15", "2026-10-19"])):
        (raw / name).mkdir(parents=True)
        for x in dates:
            (raw / name / f"{x}.json").write_text("{}", encoding="utf-8")
    snap = build_sync_status(raw)
    assert snap["datasets"]["daily_summary"] == {"files": 3, "latest": "2026-10-20"}
    assert snap["datasets"]["weight"]["files"] == 2
    assert build_sync_status(tmp_path / "nope")["datasets"] == {}

    monkeypatch.setattr(ops_api, "get_settings", lambda: make_settings(tmp_path))
    api_out = ops_api.sync_status(session=db_session)
    assert api_out["datasets"]["weight"]["files"] == 2
    assert "tredict_activity_mirror" not in api_out

    # run_daily refresh 透传
    seen: list[bool] = []
    monkeypatch.setattr(
        daily_pipeline, "sync_daily",
        lambda _s, d, _st, *, refresh=False: seen.append(refresh) or GarminSyncResult(date=d),
    )
    monkeypatch.setattr(daily_pipeline, "generate_report", lambda *a, **k: object())
    d = dt.date(2026, 10, 31)
    daily_pipeline.run_daily(db_session, d, Settings(_env_file=None), refresh=True)  # type: ignore[call-arg]
    daily_pipeline.run_daily(db_session, d, Settings(_env_file=None))  # type: ignore[call-arg]
    assert seen == [True, False]


@pytest.mark.parametrize("preseed_raw", [False, True])
def test_previous_day_backfill_and_load_compute(
    db_session, tmp_path: Path, monkeypatch, preseed_raw: bool
) -> None:
    day, yday = dt.date(2026, 10, 27), dt.date(2026, 10, 26)
    act = {
        "activityId": 655296550, "activityName": "安庆市 - 1026-长距离 Z2",
        "activityType": {"typeKey": "running"}, "duration": 3861.7,
        "durationSeconds": 3861.7, "averageHR": 132.0, "maxHR": 141.0, "distance": 6954.1,
    }
    s = make_settings(tmp_path)
    if preseed_raw:
        p = s.raw_data_dir / "garmin" / "activities" / f"{yday}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps([act], ensure_ascii=False), encoding="utf-8")

    calls: list[tuple[dt.date, tuple[str, ...] | None]] = []

    def _fake_sync(self, d, *, datasets=None):
        calls.append((d, tuple(datasets) if datasets else None))
        if not preseed_raw and d == yday and datasets == ["activities"]:
            p = self._raw_path("activities", yday)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps([act], ensure_ascii=False), encoding="utf-8")
        return GarminSyncResult(date=d)

    monkeypatch.setattr(GarminAdapter, "sync_day", _fake_sync)
    _patch_min_standardize(monkeypatch)
    _, rep = daily_pipeline.run_daily(db_session, day, s)
    assert ((yday, ("activities",)) in calls) is (not preseed_raw)
    assert rep.yesterday_training is not None and rep.yesterday_training["date"] == yday.isoformat()
    assert rep.yesterday_training["activities"][0]["sport"] == "running"
    loads = load_range(db_session, yday, yday)
    assert loads and loads[0].combined > 0


def test_refresh_day_replaces_placeholder_sleep_and_absorbs_error(
    tmp_path: Path, monkeypatch
) -> None:
    day = TODAY - dt.timedelta(days=1)
    s = make_settings(tmp_path)
    adapter = GarminAdapter(s)
    placeholder = {"dailySleepDTO": {"calendarDate": day.isoformat(),
                                     "sleepStartTimestampLocal": None,
                                     "sleepEndTimestampLocal": None, "sleepTimeSeconds": None}}
    complete = {"dailySleepDTO": {"calendarDate": day.isoformat(),
                                  "sleepStartTimestampLocal": 1792972713000,
                                  "sleepEndTimestampLocal": 1792999233000,
                                  "sleepTimeSeconds": 26520}}
    a = {"activityId": 1, "activityName": "run", "activityType": {"typeKey": "running"}}
    b = {"activityId": 2, "activityName": "str", "activityType": {"typeKey": "strength_training"}}
    for ds, pl in (("sleep", placeholder), ("activities", [a])):
        p = s.raw_data_dir / "garmin" / ds / f"{day.isoformat()}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(pl), encoding="utf-8")

    class _FakeClient:
        def __getattr__(self, name: str):
            if name == "get_sleep_data":
                return lambda _d: complete
            if name == "get_activities_by_date":
                return lambda _a, _b: [a, b]
            return lambda *args, **kw: {}

    monkeypatch.setattr(GarminAdapter, "client", lambda self: _FakeClient())
    adapter.refresh_day(day)
    dto = adapter.read_raw("sleep", day)["dailySleepDTO"]
    assert dto["sleepStartTimestampLocal"] == 1792972713000
    assert dto["sleepEndTimestampLocal"] == 1792999233000
    assert {str(x["activityId"]) for x in adapter.read_raw("activities", day)} == {"1", "2"}

    monkeypatch.setattr(
        GarminAdapter, "client", lambda self: (_ for _ in ()).throw(RuntimeError("网络中断"))
    )
    res, _ = adapter.refresh_day(day)
    assert res.status == "failed" and res.errors


# ============================================================
# 4. 日同步 CLI 编排与流式日志（scripts/daily_sync.py）
# ============================================================
@pytest.fixture(scope="module")
def daily_cli():
    spec = importlib.util.spec_from_file_location("daily_sync_under_test", SCRIPT_DAILY)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_daily_sync_cli_profiles_ordering_and_targets(daily_cli) -> None:
    keys = lambda p: [s.key for s in daily_cli.PROFILES[p]]  # noqa: E731
    assert set(daily_cli.PROFILES) == {"activity", "health", "verify", "weekly", "all"}
    for p in daily_cli.PROFILES:
        ks = keys(p)
        assert ks and len(ks) == len(set(ks))
    assert all("verify_cloud" not in keys(p) for p in ("activity", "health"))
    assert keys("verify") == ["md_report"] and keys("verify")[-1] == "md_report"
    assert all("upload" not in s.args[0] and "pull" not in s.key for s in daily_cli.STEPS_WEEKLY)
    assert keys("all") == keys("activity") + keys("health") + keys("verify")
    assert keys("activity").index("fit_parse") < keys("activity").index("recompute_reports")
    assert next(s for s in daily_cli.STEPS_HEALTH if s.key == "health_pull").args == (
        "pull_garmin_health.py",
    )
    assert {s.key for s in daily_cli.STEPS_ACTIVITY if s.critical} == {"garmin_pull", "fit_parse"}
    assert daily_cli.EXIT_REPAIRABLE == 3
    for s in daily_cli.PROFILES["verify"]:
        for target in s.repair:
            assert "upload" in target and target in daily_cli.ALL_STEPS
    chained = [s.key for s in list(daily_cli.STEPS_HEALTH) + list(daily_cli.STEPS_VERIFY)]
    assert chained.index("health_pull") < chained.index("md_report") and chained[-1] == "md_report"

    # 目标文件/模块均存在且 recompute 走统一编排
    backend = SCRIPT_DAILY.parents[1]
    for step in daily_cli.ALL_STEPS.values():
        if step.args[0] == "-m":
            assert importlib.util.find_spec(step.args[1]) is not None
        else:
            assert (backend / "scripts" / step.args[0]).exists()
    assert daily_cli.ALL_STEPS["recompute_reports"].args[:2] == (
        "-m", "app.orchestrator.recompute_cli"
    )
    sc = daily_cli._cmd_for(daily_cli.Step("x", "脚本", ("pull_garmin_health.py",)))
    mc = daily_cli._cmd_for(daily_cli.Step("y", "模块", ("-m", "app.orchestrator.recompute_cli")))
    assert sc[:2] == [sys.executable, "-u"] and sc[2].replace("\\", "/").endswith(
        "scripts/pull_garmin_health.py"
    )
    assert mc == [sys.executable, "-u", "-m", "app.orchestrator.recompute_cli"]


def test_daily_sync_cli_execution_dry_run_flush_stall_and_fail(
    daily_cli, tmp_path: Path, monkeypatch
) -> None:
    dr = daily_cli.run_step(daily_cli.PROFILES["activity"][0], io.StringIO(), dry_run=True)
    assert dr.ok is True and dr.exit_code == 0 and dr.tail == ["(dry-run)"]

    # 实时落盘
    monkeypatch.setattr(
        daily_cli, "_cmd_for", lambda _s: [sys.executable, "-u", "-c", "print('hello')"]
    )
    log1 = tmp_path / "ok.log"
    with log1.open("w", encoding="utf-8") as fh:
        r1 = daily_cli.run_step(daily_cli.Step("ok_step", "正常", ("noop",)), fh, dry_run=False)
    t1 = log1.read_text(encoding="utf-8")
    assert r1.ok is True and "=== [ok_step]" in t1 and "hello" in t1

    # 心跳防静默卡死
    monkeypatch.setattr(
        daily_cli, "_cmd_for", lambda _s: [sys.executable, "-u", "-c", "import time; time.sleep(3)"]
    )
    monkeypatch.setattr(daily_cli, "STEP_STALL_WARN_SEC", 1)
    log2 = tmp_path / "slow.log"
    with log2.open("w", encoding="utf-8") as fh:
        r2 = daily_cli.run_step(daily_cli.Step("slow", "慢", ("noop",)), fh, dry_run=False)
    assert r2.ok is True and "[stall]" in log2.read_text(encoding="utf-8")

    # 失败返回码与输出尾部
    monkeypatch.setattr(
        daily_cli, "_cmd_for",
        lambda _s: [sys.executable, "-u", "-c", "import sys; print('boom'); sys.exit(2)"],
    )
    with (tmp_path / "bad.log").open("w", encoding="utf-8") as fh:
        r3 = daily_cli.run_step(daily_cli.Step("bad", "失败", ("noop",)), fh, dry_run=False)
    assert r3.ok is False and r3.exit_code == 2 and "boom" in r3.tail
