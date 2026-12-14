"""合并测试组 4：训练服务/接口/源数据、日内压力电量、周/月报、计划卡片、策略关联与结构化目标。"""

from __future__ import annotations

import datetime as dt
import gzip
import io
import json
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.adapters.garmin import RAW_REFRESH_WINDOW_DAYS, ROLLING_HEALTH_DATASETS, GarminAdapter
from app.api.plans import get_weekly
from app.api.reports import reports_index
from app.config import Settings, get_settings
from app.db.models import (
    BaselineRow,
    DailyReportRow,
    RiskAssessmentRow,
    StandardDailyRow,
    TrainingSessionRow,
    WeeklyPlanRow,
)
from app.domain import rule_registry as rr
from app.domain.adjustment import judge_day
from app.domain.quality import may_generate_plan
from app.domain.wellness_intraday import (
    assess_day_completeness,
    parse_stress_json_3min,
    parse_wellness_zip,
)
from app.errors import AppError
from app.main import app
from app.schemas.api import WeeklyPlan
from app.schemas.domain import (
    EnvironmentDaily,
    StandardDaily,
    TrainingLoad,
    TrainingSession,
    WeekPlanDay,
)
from app.schemas.enums import (
    AuditCategory,
    ErrorCode,
    SessionStatus,
    Sport,
    StrategyChangeType,
)
from app.services import plan_service, strategy_service
from app.services.intraday_wellness_service import coverage_summary, get_day_intraday_wellness
from app.services.report_link import (
    active_strategy_summary,
    build_strategy_link,
    linkage_complete,
    strategy_changes_in_window,
)
from app.services.report_service import (
    analyze_monthly,
    generate_daily,
    generate_monthly,
    generate_weekly,
    load_goal_progress,
)
from app.services.training_service import activity_detail, calendar_month
from app.storage import raw_store
from app.storage.activity_source import ActivityRef, load_activities, load_fit_messages, load_sets
from app.storage.audit_store import record as audit_record
from app.storage.derived_store import upsert_load
from app.storage.environment_store import upsert_environment
from app.storage.standard_store import upsert_standard
from app.storage.strategy_store import StrategyVersionStore
from tests.conftest import make_settings

ROOT = "garmin"
WS = dt.date(2026, 10, 12)  # 周一
MONTH = "2026-10"
SETTINGS = Settings(_env_file=None)  # type: ignore[call-arg]
GOALS = ("cardio", "fatLossMuscle", "flexibility", "muscleEndurance", "maxStrength")
COUNTED_SPORTS = frozenset(
    {"running", "strength_training", "indoor_cardio", "lap_swimming", "hiit", "hiking"}
)


def _write_day(base: Path, filename: str, payloads: list[dict]) -> None:
    d = base / ROOT / "activities"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{filename}.json").write_text(json.dumps(payloads, ensure_ascii=False), encoding="utf-8")


def _write_fit(base: Path, aid: str, rows: list[object], *, bad_line: bool = False) -> None:
    d = base / ROOT / "fit_jsonl"
    d.mkdir(parents=True, exist_ok=True)
    with gzip.open(d / f"{aid}.jsonl.gz", "wt", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
        if bad_line:
            f.write("not-json\n")


def _act(aid: str, type_key: str, start_local: str, **extra: object) -> dict:
    return {
        "activityId": aid, "activityName": f"训练{aid}",
        "activityType": {"typeKey": type_key}, "startTimeLocal": start_local,
        "startTimeGMT": start_local, "durationSeconds": 1800, **extra,
    }


def _seed_std_range(
    session: Session, start: dt.date, days: int, *, base_hr: int = 50, base_hrv: float = 60.0,
    with_load: bool = False, weight_kg: float | None = None,
) -> None:
    for i in range(days):
        d = start + dt.timedelta(days=i)
        upsert_standard(
            session,
            StandardDaily(
                date=d, resting_heart_rate=base_hr + i % 2, max_heart_rate=180,
                hrv_last_night_avg=base_hrv + i, sleep_duration_sec=7 * 3600 + i * 60,
                steps=8000 + i * 100, active_calories=400 + i * 10,
                body_battery_wake=70, weight_kg=weight_kg,
            ),
        )
        if with_load:
            upsert_load(
                session,
                TrainingLoad(date=d, by_sport={"running": 40.0 + i}, combined=40.0 + i,
                             method="hr_based"),
            )


# ============================================================
# 1. 训练服务（月历 / 筛选 / 详情模板 / 心率三态）与原始活动读取
# ============================================================
def test_training_calendar_filter_and_navigation(tmp_path: Path) -> None:
    _write_day(tmp_path, "2026-11-05", [
        _act("a3", "running", "2026-11-05 18:00:00", distance=6120.0, averageHR=148),
        _act("a1", "strength_training", "2026-11-05 07:00:00"),
        _act("a2", "walking", "2026-11-05 12:00:00"),
    ])
    _write_day(tmp_path, "2026-10-31", [_act("b1", "running", "2026-10-31 08:00:00")])

    data = calendar_month(tmp_path / ROOT, "2026-11")
    assert len(data["days"]) == 30 and data["days"][0]["date"] == "2026-11-01"
    assert data["days"][-1]["date"] == "2026-11-30" and data["days"][0]["items"] == []
    items = data["days"][4]["items"]
    assert [x["activity_id"] for x in items] == ["a1", "a2", "a3"]
    assert [x["seq"] for x in items] == [1, 2, 3]
    assert items[0]["start_time"] == "07:00" and items[0]["duration_sec"] == 1800
    assert items[2]["distance_km"] == 6.12 and items[2]["avg_hr"] == 148.0
    assert items[2]["name"] == "训练a3"

    # 筛选保留完整月历与原始 seq
    filt = calendar_month(tmp_path / ROOT, "2026-11", "running")
    assert len(filt["days"]) == 30 and filt["filter"] == "running"
    it_f = filt["days"][4]["items"][0]
    assert it_f["seq"] == 3 and it_f["type"] == "running"
    assert (filt["prev_ym"], filt["next_ym"]) == ("2026-10", "2026-12")
    assert {t["key"] for t in filt["types"]} == {"strength_training", "running", "walking"}

    # 空日自然日导航 + 序号与越界
    empty = activity_detail(tmp_path / ROOT, "2026-11-04")
    assert empty["has_training"] is False and empty["total"] == 0 and empty["activity"] is None
    assert (empty["prev_date"], empty["next_date"]) == ("2026-11-03", "2026-11-05")
    first = activity_detail(tmp_path / ROOT, "2026-11-05", 1)
    assert first["has_training"] is True and first["total"] == 3
    assert first["activity"]["activity_id"] == "a1"
    assert activity_detail(tmp_path / ROOT, "2026-11-05", 2)["activity"]["activity_id"] == "a2"
    assert activity_detail(tmp_path / ROOT, "2026-11-05", 9)["activity"] is None


def test_training_detail_templates_and_hr_data_states(tmp_path: Path) -> None:
    # 跑步：Karvonen 五区 + 分段 + 训练效果
    _write_day(tmp_path, "2026-11-05", [_act(
        "a1", "running", "2026-11-05 07:00:00", distance=2375.56, duration=1550.74,
        averagePaceMinPerKm=10.88, maxPaceMinPerKm=6.84, averageHR=130, maxHR=155, calories=159,
        trainingEffectLabel="AEROBIC_BASE",
        aerobicTrainingEffectMessage="MAINTAINING_AEROBIC_BASE_7",
        anaerobicTrainingEffectMessage="NO_ANAEROBIC_BENEFIT_0",
    )])
    _write_fit(tmp_path, "a1", [
        {"m": "record", "d": {"timestamp": "2026-11-05T07:00:00+00:00", "heart_rate": 120}},
        {"m": "record", "d": {"timestamp": "2026-11-05T07:00:01+00:00", "heart_rate": 135}},
        {"m": "record", "d": {"timestamp": "2026-11-05T07:00:02+00:00", "heart_rate": 160}},
        {"m": "lap", "d": {"intensity": "interval", "total_timer_time": 60.0,
                           "total_distance": 250.0, "avg_heart_rate": 150}},
    ])
    run = activity_detail(tmp_path / ROOT, "2026-11-05")["activity"]
    rm = {m["label"]: m["value"] for m in run["metrics"]}
    assert run["template"] == "running" and rm["训练类型"] == "跑步" and rm["距离"] == "2.38 km"
    assert rm["平均配速"] == "10'53\"/km" and rm["最佳配速"] == "6'50\"/km"
    assert rm["平均心率 / 最高心率（bpm）"] == "130 / 155"
    assert [z["seconds"] for z in run["hr_zones"]["zones"]] == [1, 1, 0, 1, 0]
    assert run["hr_zones"]["method"] == "karvonen" and len(run["hr_series"]) == 3
    assert run["segments"][0]["label"] == "间歇" and run["training_effect"]["label"] == "有氧基础"
    assert run["hr_data_state"] == "ok"

    # 力量：时间轴 + 肌群表 + 17 分区热力图
    _write_day(tmp_path, "2026-11-06", [_act(
        "s1", "strength_training", "2026-11-06 07:00:00", duration=1431.97,
        totalSets=18, totalReps=120, averageHR=130, maxHR=148,
    )])
    _write_fit(tmp_path, "s1", [
        {"m": "set", "d": {"set_type": "active", "category": ["bench_press", "bench_press"],
                           "category_subtype": [None, None], "duration": 40.0, "weight": 4.0,
                           "repetitions": 12, "start_time": "2026-11-06T07:00:00+00:00"}},
        {"m": "set", "d": {"set_type": "rest", "duration": 45.0,
                           "start_time": "2026-11-06T07:00:40+00:00"}},
    ])
    st = activity_detail(tmp_path / ROOT, "2026-11-06")["activity"]
    assert st["template"] == "strength" and st["timeline"]["active_seconds"] == 40.0
    assert st["timeline"]["rest_seconds"] == 45.0
    assert st["timeline"]["segments"][1]["kind"] == "rest"
    assert st["timeline"]["segments"][0]["weight_kg"] == 4.0 and len(st["muscle_table"]) > 0
    assert all("primary_moves" in r and "secondary_moves" in r for r in st["muscle_table"])
    levels = {m["code"]: m["level"] for m in st["muscles"]}
    assert len(st["muscles"]) == 17 and levels["CHEST"] == "primary" and levels["CALVES"] == "none"

    # 游泳 / 冥想(other) / HIIT
    _write_day(tmp_path, "2026-11-07", [_act(
        "w1", "lap_swimming", "2026-11-07 07:00:00", distance=1000, duration=2972.9,
        poolLength=2500, unitOfPoolLength={"unitId": 1, "unitKey": "meter", "factor": 100},
        strokes=720, activeLengths=40, averageSwolf=44, averageHR=127, maxHR=169,
    )])
    _write_fit(tmp_path, "w1", [{"m": "length", "d": {
        "swim_stroke": "breaststroke", "total_strokes": 11, "avg_speed": 1.159,
        "total_elapsed_time": 21.562, "length_type": "active",
    }}])
    sw = activity_detail(tmp_path / ROOT, "2026-11-07")["activity"]
    assert sw["template"] == "swimming" and sw["swimming"]["pool_length_m"] == 25.0
    assert sw["swimming"]["strokes"] == 720 and sw["swimming"]["stroke_types"] == ["蛙泳"]

    _write_day(tmp_path, "2026-11-08", [_act(
        "m1", "meditation", "2026-11-08 09:00:00", duration=600.07, averageHR=70, maxHR=78
    )])
    med = activity_detail(tmp_path / ROOT, "2026-11-08")["activity"]
    mm = {x["label"]: x["value"] for x in med["metrics"]}
    assert med["template"] == "other" and "距离" not in mm and "平均配速" not in mm

    _write_day(tmp_path, "2026-11-09", [_act(
        "h1", "hiit", "2026-11-09 07:00:00", duration=1074.2, averageHR=135, maxHR=157
    )])
    _write_fit(tmp_path, "h1", [{"m": "set", "d": {
        "set_type": "active", "category": ["run", "run"], "category_subtype": [None, None],
        "duration": 30.0, "weight": 0.0, "start_time": "2026-11-09T07:00:00+00:00",
    }}])
    hiit = activity_detail(tmp_path / ROOT, "2026-11-09")["activity"]
    assert hiit["template"] == "hiit" and hiit["segments"][0]["name_zh"] == "跑步"
    assert {x["label"]: x["value"] for x in hiit["metrics"]}["距离"] == "该运动不支持"

    # hr_data_state 另外两态：fit_missing & no_hr_samples
    nas = tmp_path / "nas"
    _write_day(nas, "2026-11-05", [_act("a2", "running", "2026-11-05 07:00:00")])
    miss = activity_detail(nas / ROOT, "2026-11-05")["activity"]
    assert miss["hr_data_state"] == "fit_missing" and miss["hr_series"] == []
    assert miss["hr_zones"]["counted_seconds"] == 0

    nohr = tmp_path / "nohr"
    _write_day(nohr, "2026-11-05", [_act("a3", "running", "2026-11-05 07:00:00")])
    _write_fit(nohr, "a3", [{"m": "record", "d": {"timestamp": "2026-11-05T07:00:00+00:00"}}])
    nh = activity_detail(nohr / ROOT, "2026-11-05")["activity"]
    assert nh["hr_data_state"] == "no_hr_samples" and len(nh["hr_series"]) == 1


def test_activity_source_load_activities_sets_and_fit_messages(tmp_path: Path) -> None:
    aid = "652990997"
    assert load_activities(tmp_path / "nope") == {}
    assert load_sets(tmp_path / ROOT, "no-such") == []
    assert load_fit_messages(tmp_path / ROOT, aid).source == "missing"

    _write_day(tmp_path, "2026-10-20", [
        {"activityId": aid, "activityName": "力量训练",
         "activityType": {"typeKey": "strength_training"},
         "startTimeLocal": "2026-10-20 16:10:33", "startTimeGMT": "2026-10-20 08:10:33",
         "duration": 3126.5, "durationSeconds": 3126, "averageHR": 113},
        {"activityId": "2", "activityType": {"typeKey": "running"}},
    ])
    acts = load_activities(tmp_path / ROOT)
    assert set(acts) == {aid, "2"} and isinstance(acts[aid], ActivityRef)
    assert acts[aid].start_local == dt.datetime(2026, 10, 20, 16, 10, 33)
    assert acts[aid].start_utc == dt.datetime(2026, 10, 20, 8, 10, 33)
    assert acts[aid].duration_sec == 3126 and acts[aid].payload["averageHR"] == 113
    assert acts["2"].start_local is None and acts["2"].duration_sec == 0

    _write_fit(tmp_path, aid, [
        {"m": "record", "d": {"heart_rate": 120}},
        {"m": "record", "d": {"heart_rate": None}},
        {"m": "session", "d": {"avg_heart_rate": 130}},
        {"m": "lap", "d": {"total_distance": 1000}},
        {"m": "set", "d": {"category": "SQUAT", "reps": 10}},
        {"m": "set", "d": {"category": "PLANK", "duration": 30}},
        {"m": "length", "d": {"swim_stroke": "breaststroke"}},
    ], bad_line=True)
    res = load_fit_messages(tmp_path / ROOT, aid)
    assert res.source == "present"
    assert sorted(res.by_type) == ["lap", "length", "record", "session", "set"]
    assert [r["heart_rate"] for r in res.by_type["record"]] == [120, None]
    assert [s["category"] for s in load_sets(tmp_path / ROOT, aid)] == ["SQUAT", "PLANK"]


# ============================================================
# 2. 训练接口（API + OpenAPI）、活动累积合并与同步失败披露
# ============================================================
@pytest.fixture()
def activities_client(tmp_path: Path) -> Iterator[TestClient]:
    _write_day(tmp_path / "raw", "2026-11-05", [
        _act("a1", "running", "2026-11-05 07:00:00", distance=5000, averageHR=130, maxHR=150)
    ])
    _write_fit(tmp_path / "raw", "a1", [
        {"m": "record", "d": {"timestamp": "2026-11-05T07:00:00+00:00", "heart_rate": 130}},
        {"m": "record", "d": {"timestamp": "2026-11-05T07:00:01+00:00", "heart_rate": 135}},
        {"m": "record", "d": {"timestamp": "2026-11-05T07:00:02+00:00", "heart_rate": 140}},
    ])
    app.dependency_overrides[get_settings] = lambda: Settings(  # type: ignore[call-arg]
        _env_file=None, raw_data_dir=tmp_path / "raw"
    )
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_activities_api_and_openapi_contract(activities_client: TestClient, tmp_path: Path) -> None:
    c = activities_client
    cal = c.get("/api/activities/calendar", params={"ym": "2026-11"}).json()
    assert len(cal["days"]) == 30 and cal["filter"] == "all"
    assert cal["days"][4]["items"][0]["type"] == "running"
    assert c.get("/api/activities/calendar", params={"ym": "2026-11", "type": "walking"}).json()[
        "days"
    ][4]["items"] == []
    for bad in ("2026-13", "2026/11", "abc"):
        assert c.get("/api/activities/calendar", params={"ym": bad}).status_code == 400

    det = c.get("/api/activities/detail", params={"date": "2026-11-05"}).json()
    assert det["total"] == 1 and det["seq"] == 1 and det["activity"]["hr_data_state"] == "ok"
    assert [p["hr"] for p in det["activity"]["hr_series"]] == [130, 135, 140]
    assert det["activity"]["hr_zones"]["counted_seconds"] == 3
    assert (det["prev_date"], det["next_date"]) == ("2026-11-04", "2026-11-06")

    empty = c.get("/api/activities/detail", params={"date": "2026-11-04"}).json()
    assert empty["has_training"] is False and empty["activity"] is None
    assert (empty["prev_date"], empty["next_date"]) == ("2026-11-03", "2026-11-05")
    for bad in ("2026-02-30", "2026/11/05", "abc"):
        assert c.get("/api/activities/detail", params={"date": bad}).status_code == 400
    assert c.get("/api/activities/detail", params={"date": "2026-11-05", "seq": 9}).json()[
        "activity"
    ] is None
    r_zero = c.get("/api/activities/detail", params={"date": "2026-11-05", "seq": 0})
    assert r_zero.status_code == 422

    # 缺 fit_jsonl → fit_missing
    raw2 = tmp_path / "no_fit"
    _write_day(raw2, "2026-11-05", [_act("a1", "running", "2026-11-05 07:00:00")])
    app.dependency_overrides[get_settings] = lambda: Settings(  # type: ignore[call-arg]
        _env_file=None, raw_data_dir=raw2
    )
    a2 = TestClient(app).get(
        "/api/activities/detail", params={"date": "2026-11-05"}
    ).json()["activity"]
    assert a2["hr_data_state"] == "fit_missing" and a2["hr_series"] == []
    assert a2["hr_zones"]["counted_seconds"] == 0

    # OpenAPI 响应模型契约
    app.openapi_schema = None
    schema = app.openapi()
    for path, model in (("/api/activities/detail", "DetailResponse"),
                        ("/api/activities/calendar", "CalendarResponse")):
        ref = schema["paths"][path]["get"]["responses"]["200"]["content"]["application/json"][
            "schema"
        ].get("$ref")
        assert ref == f"#/components/schemas/{model}"
    assert {"hr_data_state", "hr_series", "hr_zones"} <= set(
        schema["components"]["schemas"]["ActivityDetail"]["properties"]
    )


def test_activity_accumulation_merge_keep_and_freeze(tmp_path: Path, monkeypatch) -> None:
    a = {"activityId": 1, "activityName": "run",
         "activityType": {"typeKey": "running"}, "duration": 1800}
    b = {"activityId": 2, "activityName": "str", "activityType": {"typeKey": "strength_training"}}
    s = make_settings(tmp_path)
    adapter = GarminAdapter(s)
    recent = dt.date.today() - dt.timedelta(days=1)
    old = dt.date.today() - dt.timedelta(days=RAW_REFRESH_WINDOW_DAYS + 5)

    for day, init in ((recent, [a]), (old, [a])):
        p = s.raw_data_dir / ROOT / "activities" / f"{day.isoformat()}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(init), encoding="utf-8")

    # 窗口内合并新增 + 留 superseded 备份
    monkeypatch.setattr(
        GarminAdapter, "client",
        lambda self: type("_C", (), {"get_activities_by_date": lambda _s, _a, _b: [a, b]})(),
    )
    res1 = adapter.sync_day(recent, datasets=["activities"])
    assert {str(x["activityId"]) for x in adapter.read_raw("activities", recent)} == {"1", "2"}
    assert "activities" in res1.written
    assert list((s.raw_data_dir / ROOT / "_superseded" / "activities").glob(f"{recent}.*.json"))

    # API 少返回时不丢本地已有活动
    monkeypatch.setattr(
        GarminAdapter, "client",
        lambda self: type("_C", (), {"get_activities_by_date": lambda _s, _a, _b: [a]})(),
    )
    adapter.sync_day(recent, datasets=["activities"])
    assert {str(x["activityId"]) for x in adapter.read_raw("activities", recent)} == {"1", "2"}

    # 超窗口冻结不覆盖
    monkeypatch.setattr(
        GarminAdapter, "client",
        lambda self: type("_C", (), {"get_activities_by_date": lambda _s, _a, _b: [a, b]})(),
    )
    res_old = adapter.sync_day(old, datasets=["activities"])
    assert {str(x["activityId"]) for x in adapter.read_raw("activities", old)} == {"1"}
    assert "activities" not in res_old.written


def test_activity_sync_disclosure_and_audit_restore(db_session, test_settings) -> None:
    d = dt.date(2026, 10, 20)
    _seed_std_range(db_session, d - dt.timedelta(days=1), 2)
    clean = generate_daily(db_session, d, test_settings)
    dirty = generate_daily(db_session, d, test_settings, sync_errors={"activities": "ReadTimeout"})
    assert any("活动数据同步失败" in x for x in dirty.limitations)
    assert dirty.quality.grade == clean.quality.grade
    assert dirty.quality.missing == clean.quality.missing
    assert may_generate_plan(dirty.quality) == may_generate_plan(clean.quality)

    other = generate_daily(db_session, d, test_settings, sync_errors={"sleep": "boom"})
    assert not any("活动数据同步失败" in x for x in other.limitations)

    audit_record(
        db_session, AuditCategory.DATA_SOURCE, ref=d.isoformat(),
        detail={"source": "garmin", "errors": {"activities": "ReadTimeout: timeout"}},
        audit_dir=test_settings.audit_dir,
    )
    restored = generate_daily(db_session, d, test_settings)
    assert any("活动数据同步失败" in x for x in restored.limitations)


# ============================================================
# 3. 逐分钟压力与身体电量解析与服务降级
# ============================================================
def test_wellness_intraday_parsing_completeness_and_service(tmp_path: Path, monkeypatch) -> None:
    assert {"stress", "body_battery", "lifestyle_logging"} <= set(ROLLING_HEALTH_DATASETS)
    for gran, pts, exp in (("1min", 0, "empty"), ("1min", 800, "partial"),
                           ("1min", 1200, "complete"), ("3min", 399, "partial"),
                           ("3min", 400, "complete")):
        assert assess_day_completeness({"granularity": gran, "total_points": pts}) == exp

    t0 = dt.datetime(2026, 10, 1, 0, 0, tzinfo=dt.UTC)
    t1 = dt.datetime(2026, 10, 1, 0, 1, tzinfo=dt.UTC)

    class _FakeDecoder:
        def __init__(self, _stream):
            pass

        def read(self):
            return ({"stress_level_mesgs": [
                {"stress_level_time": t1, "stress_level_value": 35, 3: 68},
                {"stress_level_time": t0, "stress_level_value": -1, 3: 70},
                {"stress_level_time": t0, "stress_level_value": 20, 3: None},
            ]}, [])

    monkeypatch.setattr("app.domain.wellness_intraday.Decoder", _FakeDecoder)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("123_WELLNESS.fit", b"fake")
    res1 = parse_wellness_zip(buf.getvalue(), date_str="2026-10-01")
    assert (res1["granularity"], res1["source"], res1["total_points"], res1["valid_stress_points"],
            res1["valid_bb_points"], res1["stress_avg"], res1["stress_max"],
            res1["bb_min"], res1["bb_max"], res1["completeness"]) == (
        "1min", "health_snapshot_wellness_fit", 2, 2, 2, 27.5, 35, 68, 70, "partial"
    )
    assert res1["points"][0]["t"] < res1["points"][1]["t"]

    empty_buf = io.BytesIO()
    with zipfile.ZipFile(empty_buf, "w") as zf:
        zf.writestr("dummy.txt", "hello")
    assert parse_wellness_zip(empty_buf.getvalue(), date_str="2026-01-01")["total_points"] == 0

    res3 = parse_stress_json_3min({
        "calendarDate": "2026-12-06",
        "stressValuesArray": [[1796486400000, 42], [1796486580000, -1]],
        "bodyBatteryValuesArray": [[1796486400000, "MEASURED", 55, 3.0],
                                   [1796486580000, "MEASURED", 54, 3.0]],
    })
    assert (res3["granularity"], res3["total_points"], res3["valid_stress_points"],
            res3["valid_bb_points"], res3["stress_avg"], res3["bb_min"], res3["bb_max"]) == (
        "3min", 2, 1, 2, 42.0, 54, 55
    )

    # 服务优先 1min 派生，缺失回落 3min 原始
    raw_root, derived_root = tmp_path / "raw" / ROOT, tmp_path / "derived"
    (derived_root / "intraday_wellness").mkdir(parents=True)
    (raw_root / "stress").mkdir(parents=True)
    d1, d2 = dt.date(2026, 8, 1), dt.date(2026, 11, 1)
    (derived_root / "intraday_wellness" / f"{d1}.json").write_text(json.dumps({
        "date": d1.isoformat(), "granularity": "1min", "source": "health_snapshot_wellness_fit",
        "completeness": "complete", "total_points": 1440,
        "points": [{"t": 1000, "s": 20, "bb": 80}],
    }), encoding="utf-8")
    (raw_root / "stress" / f"{d1}.json").write_text(
        json.dumps({"stressValuesArray": [[1000, 99]]}), encoding="utf-8"
    )
    (raw_root / "stress" / f"{d2}.json").write_text(json.dumps({
        "stressValuesArray": [[2000, 30]], "bodyBatteryValuesArray": [[2000, "M", 65, 3]]
    }), encoding="utf-8")
    assert get_day_intraday_wellness(raw_root, derived_root, d1)["granularity"] == "1min"
    assert get_day_intraday_wellness(raw_root, derived_root, d1)["total_points"] == 1440
    r2 = get_day_intraday_wellness(raw_root, derived_root, d2)
    assert r2["granularity"] == "3min" and r2["points"][0]["bb"] == 65
    cov = coverage_summary(raw_root, derived_root, d1, d1)
    assert cov["one_min"]["complete_days"] == 1 and cov["effective_covered_days"] == 1


# ============================================================
# 4. 周报、周计划、执行块、计划卡片
# ============================================================
def test_weekly_report_and_plan_generation_contract(db_session, monkeypatch) -> None:
    _seed_std_range(db_session, WS, 7, base_hr=50, base_hrv=60.0)
    _seed_std_range(db_session, WS - dt.timedelta(days=7), 7, base_hr=52, base_hrv=55.0)
    for i, pri, st in ((1, "P1", "A"), (4, "P1", "B"), (2, "P2", "A"), (3, "P4", "A")):
        db_session.add(RiskAssessmentRow(
            date=WS + dt.timedelta(days=i), priority=pri, data_state=st,
            triggered_rules=["P1-LOAD-HRV"] if pri == "P1" else [],
            evidence={}, missing_inputs=[], rule_version=rr.RULE_VERSION,
        ))
    db_session.commit()

    rep = generate_weekly(db_session, WS, SETTINGS)
    assert rep.week_start == WS and rep.recovery["resting_heart_rate_avg"] is not None
    assert rep.recovery["hrv_avg"] is not None
    assert rep.recovery["sleep_avg_hours"] == pytest.approx(7.0, abs=0.2)
    assert rep.recovery["delta_vs_prev_week"]["resting_heart_rate_avg"] < 0
    assert rep.goal_progress["steps_total"] is not None
    assert (rep.review["rest_days"], rep.review["reduce_days"], rep.review["progress_days"],
            rep.review["maintain_days"], rep.review["assessed_days"]) == (2, 1, 0, 1, 4)
    assert sorted(rep.review["priorities"]) == ["P1", "P1", "P2", "P4"]
    assert generate_weekly(db_session, WS, SETTINGS).week_start == WS  # 幂等

    with pytest.raises(AppError) as ei:
        generate_weekly(db_session, WS + dt.timedelta(days=1), SETTINGS)
    assert ei.value.code == ErrorCode.VALIDATION

    # 周计划版本自增 & 确认状态机（使用独立周一避免锁定后续确定性生成）
    ws_lock = WS + dt.timedelta(days=14)
    with pytest.raises(AppError) as ei2:
        plan_service.confirm_weekly_plan(db_session, ws_lock, SETTINGS)
    assert ei2.value.code == ErrorCode.NOT_FOUND

    def _wp(note: str) -> WeeklyPlan:
        days = [WeekPlanDay(date=ws_lock + dt.timedelta(days=i), weekday=i, note=note)
                for i in range(7)]
        return WeeklyPlan(week_start=ws_lock, days=days)

    assert plan_service.save_weekly_plan(db_session, _wp("v1"), "draft").version == 1
    assert plan_service.save_weekly_plan(db_session, _wp("v2"), "draft").version == 2
    latest = plan_service.latest_weekly_plan(db_session, ws_lock)
    assert latest is not None and latest.version == 2 and latest.days[0].note == "v2"
    conf = plan_service.confirm_weekly_plan(db_session, ws_lock, SETTINGS)
    assert conf.status == "confirmed" and conf.version == 3

    # 确定性周计划：不调 LLM、夜班标记、无整周天气连坐、心率区与力量组休 >= 60s/90s
    monkeypatch.setattr(
        "app.adapters.llm.LlmAdapter.chat_json",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("LLM must not be called")),
    )
    night = WS + dt.timedelta(days=3)
    p_night = plan_service.generate_weekly_plan(db_session, WS, SETTINGS, night_shift_days=[night])
    assert len(p_night.days) == 7 and p_night.days[3].is_night_shift is True
    assert p_night.days[0].is_night_shift is False
    if p_night.days[4].session is not None:
        assert p_night.days[4].session.target_hr_zone in ("Z1", "Z2", None)

    # 单日降雪不把整周切室内；无天气正常生成；强度与组休约束
    upsert_environment(db_session, EnvironmentDaily(
        date=WS, location_id="101220601", location_name="宜秀区", temp_c=2.0,
        is_snow=True, weather_text="小雪", available=True,
    ))
    p_snow = plan_service.generate_weekly_plan(db_session, WS, SETTINGS, no_night_shift=True)
    cardio = [d.session for d in p_snow.days
              if d.session and d.session.sport in (Sport.RUNNING, Sport.INDOOR_CARDIO)]
    assert cardio and all(s.sport is Sport.RUNNING for s in cardio)
    assert all(s.target_hr_zone in {"Z1", "Z2", "Z3", "Z4", "Z5"} for s in cardio)
    for d in p_snow.days:
        if d.session and d.session.sport is Sport.STRENGTH:
            assert d.session.target_hr_zone is None and d.session.strength
            assert all(st.rest_sec >= 60 for st in d.session.strength)
            assert all(st.rest_sec >= 90 for st in d.session.strength if st.load_kg is not None)


def test_weekly_execution_and_missing_daily_disclosure(db_session, test_settings) -> None:
    _seed_std_range(db_session, WS, 7)
    fri, sun = dt.date(2026, 10, 16), dt.date(2026, 10, 18)
    specs = {
        WS: ("running", 30, "Z2", 30, 135),
        WS + dt.timedelta(days=1): ("running", 30, "Z2", 20, 135),
        WS + dt.timedelta(days=2): ("hiit", 25, "Z4", 0, None),
        WS + dt.timedelta(days=3): ("running", 30, "Z2", 30, 122),
        fri: ("running", 25, "Z2", 25, 135),
        WS + dt.timedelta(days=5): (None, None, None, 0, None),
        sun: ("running", 30, "Z2", 32, 135),
    }
    for day, (sport, mins, zone, act_min, hr) in specs.items():
        acts = [{"sport": sport, "minutes": act_min, "average_hr": hr}] if sport and act_min else []
        j = judge_day(
            day, planned_sport=sport, planned_min=mins, target_zone=zone, adjusted=(day == fri),
            activities=acts, counted_sports=COUNTED_SPORTS, as_of=day,
        )
        payload = {"load": None, "acwr": None}
        if j.status is not None:
            payload["yesterday_completion"] = j.to_dict()
        db_session.add(DailyReportRow(date=day + dt.timedelta(days=1), payload=payload, version=1))
    db_session.commit()

    ex = generate_weekly(db_session, WS, test_settings).execution
    assert ex["status_counts"] == {
        "completed": 2, "partial": 2, "missed": 1, "adjustedCompleted": 1
    }
    assert (ex["planned_volume_min"], ex["actual_volume_min"]) == (170, 137)
    assert ex["adjusted_days"] == [fri.isoformat()] and ex["missing_days"] == []
    reasons = {d["date"]: d.get("reason") for d in ex["day_details"]}
    assert "时长不足" in reasons[(WS + dt.timedelta(days=1)).isoformat()]
    assert "强度不符" in reasons[(WS + dt.timedelta(days=3)).isoformat()]
    assert reasons[fri.isoformat()] is None

    # 删除承载周日完成度的次日（下周一）日报 → missing_days 披露周日
    row = db_session.exec(
        select(DailyReportRow).where(DailyReportRow.date == sun + dt.timedelta(days=1))
    ).first()
    db_session.delete(row)
    db_session.commit()
    ex2 = generate_weekly(db_session, WS, test_settings).execution
    assert ex2["missing_days"] == [sun.isoformat()]
    assert sun.isoformat() not in {d["date"] for d in ex2["day_details"]}
    assert (ex2["planned_volume_min"], ex2["actual_volume_min"]) == (140, 105)


def test_week_plan_cards_on_the_fly_and_legacy_payload(db_session, monkeypatch) -> None:
    tue, wed = dt.date(2026, 10, 13), dt.date(2026, 10, 14)

    def _day_dict(d: dt.date, name: str, mins: int, zone: str | None) -> dict:
        return {
            "date": d.isoformat(), "weekday": d.weekday(), "is_night_shift": False, "note": None,
            "session": {"id": f"wp-{d}", "date": d.isoformat(), "sport": "running", "name": name,
                        "target_hr_zone": zone, "duration_min": mins, "status": "confirmed"},
        }

    db_session.add(WeeklyPlanRow(
        week_start=WS, status="confirmed", version=1,
        payload={"week_start": WS.isoformat(), "days": [
            _day_dict(tue, "1013-有氧轻松跑 Z2 30min", 30, "Z2"),
            _day_dict(wed, "1014-力量训练 45min", 45, None),
        ]},
    ))
    db_session.commit()
    monkeypatch.setattr(
        raw_store, "read_raw_json",
        lambda _r, ds, d: [{"activityType": {"typeKey": "running"},
                            "durationSeconds": 25 * 60, "averageHR": 135}]
        if ds == "activities" and d == tue else None,
    )

    # 无调整 + 旧 payload 无 cards 仍现算
    assert "cards" not in db_session.exec(select(WeeklyPlanRow)).first().payload
    p0 = get_weekly(week_start=WS, session=db_session)
    assert set(p0.cards) == {tue.isoformat(), wed.isoformat()}
    assert all(c["is_adjusted"] is False and c["badge"] is None for c in p0.cards.values())

    # 周二被日报调整 → 卡片带徽标与五项详情
    db_session.add(TrainingSessionRow(
        id=f"session-{tue}", date=tue, sport="running", name="调整1013-有氧轻松跑 Z2 25min",
        payload={"sport": "running", "duration_min": 25, "target_hr_zone": "Z2"}, status="draft",
    ))
    db_session.add(DailyReportRow(
        date=tue, payload={"adjustment_reason": "HRV 偏低，减量", "load": None}, version=1
    ))
    db_session.commit()
    p1 = get_weekly(week_start=WS, session=db_session)
    c_tue, c_wed = p1.cards[tue.isoformat()], p1.cards[wed.isoformat()]
    assert c_tue["is_adjusted"] is True and c_tue["badge"] == "日报已调整"
    assert c_tue["original"] == "1013-有氧轻松跑 Z2 30min"
    assert c_tue["adjusted"] == "调整1013-有氧轻松跑 Z2 25min"
    assert c_tue["reason"] == "HRV 偏低，减量" and c_tue["report_ref"] == f"daily:{tue}"
    assert "running" in c_tue["actual"] and "25min" in c_tue["actual"]
    assert c_wed["is_adjusted"] is False and c_wed["badge"] is None


# ============================================================
# 5. 月报、12 周滚动计划、策略关联、五项长期目标与结构化冲突
# ============================================================
def test_monthly_report_and_plan12w(db_session, monkeypatch) -> None:
    with pytest.raises(AppError) as ei1:
        generate_monthly(db_session, "2026-13", SETTINGS)
    assert ei1.value.code == ErrorCode.VALIDATION
    with pytest.raises(AppError) as ei2:
        analyze_monthly(db_session, MONTH, SETTINGS)
    assert ei2.value.code == ErrorCode.NOT_FOUND

    for m, base_hr, base_hrv in (("2026-09", 52, 55.0), (MONTH, 50, 60.0)):
        y, mo = (int(x) for x in m.split("-"))
        start = dt.date(y, mo, 1)
        nxt = dt.date(y + 1, 1, 1) if mo == 12 else dt.date(y, mo + 1, 1)
        for i in range((nxt - start).days):
            upsert_standard(db_session, StandardDaily(
                date=start + dt.timedelta(days=i), resting_heart_rate=base_hr + i % 3,
                hrv_last_night_avg=base_hrv + i, sleep_duration_sec=7 * 3600 + i * 60,
                steps=8000, active_calories=400, weight_kg=70.0,
            ))

    # 依从性：4 planned, 2 completed → 0.5
    days_wp = [{"date": (WS + dt.timedelta(days=i)).isoformat(), "weekday": i,
                "is_night_shift": False, "session": {"id": f"s{i}"}, "note": None}
               for i in range(4)]
    db_session.add(WeeklyPlanRow(
        week_start=WS, payload={"days": days_wp, "status": "draft", "version": 1},
        status="draft", version=1,
    ))
    for i in range(2):
        db_session.add(TrainingSessionRow(
            id=f"s{i}", date=WS + dt.timedelta(days=i), sport="running",
            name="跑", payload={}, status="confirmed",
        ))
    db_session.commit()

    rep = generate_monthly(db_session, MONTH, SETTINGS)
    assert rep.month == MONTH and rep.review["days_with_data"] == 31
    assert rep.goal_progress["steps_total"] == 8000 * 31
    assert rep.goal_progress["weight_avg_kg"] == 70.0
    assert rep.goal_progress["delta_vs_prev_month"]["resting_heart_rate_avg"] < 0
    assert rep.long_term_adjustment is None
    ad = rep.goal_progress["adherence"]
    assert ad["planned_sessions"] == 4 and ad["completed_sessions"] == 2
    assert ad["adherence_rate"] == 0.5
    assert generate_monthly(db_session, MONTH, SETTINGS).month == MONTH  # 幂等

    monkeypatch.setattr(
        "app.adapters.llm.LlmAdapter.chat_json",
        lambda self, msgs, model=None, required_keys=(): {
            "deviation": "依从性偏低", "corrections": ["降低周目标"], "adjustment": "转入基础期"
        },
    )
    assert analyze_monthly(db_session, MONTH, SETTINGS).long_term_adjustment == "转入基础期"

    # Web UI 运行时 LLM 配置必须透传给 analyze_monthly 的 LlmAdapter
    from app.adapters.llm import LlmAdapter
    from app.storage.config_store import save_llm_config

    save_llm_config(
        db_session,
        provider="custom",
        base_url="https://custom.llm.local/v1",
        model_daily="m-daily",
        model_reasoning="m-reason",
        api_key="sk-test-runtime",
    )
    db_session.commit()
    seen_runtime: list[object] = []
    orig_init = LlmAdapter.__init__

    def spy_init(self, settings, *, runtime=None):
        seen_runtime.append(runtime)
        orig_init(self, settings, runtime=runtime)

    monkeypatch.setattr(LlmAdapter, "__init__", spy_init)
    analyze_monthly(db_session, MONTH, SETTINGS)
    assert seen_runtime and seen_runtime[0] is not None
    assert getattr(seen_runtime[0], "base_url", None) == "https://custom.llm.local/v1"

    # 12 周计划结构、跨季重评、冬季权重与最新查询
    p1 = plan_service.generate_plan12w(db_session, SETTINGS, start_date=dt.date(2026, 10, 14))
    assert p1.start_date == dt.date(2026, 10, 12) and len(p1.weeks) == 13
    phases = [w.phase for w in p1.weeks]
    assert (phases[0], phases[3], phases[4], phases[8], phases[11], phases[12]) == (
        "base", "deload", "build", "peak", "deload", "transition"
    )
    assert [w.week_index for w in p1.weeks if w.evaluation_due] == [4, 8, 12]
    assert p1.goal_weights["cardio"] == 0.46 and p1.goal_weights["fatLossMuscle"] == 0.23

    p2 = plan_service.generate_plan12w(
        db_session, SETTINGS, start_date=dt.date(2026, 10, 19), force_new_cycle=True
    )
    assert plan_service.latest_plan12w(db_session).start_date == p2.start_date
    p_custom = plan_service.generate_plan12w(
        db_session, SETTINGS, start_date=dt.date(2026, 10, 12),
        goal_weights={"endurance": 1.0}, force_new_cycle=True,
    )
    assert p_custom.goal_weights == {"endurance": 1.0}

    p_cross = plan_service.generate_plan12w(
        db_session, SETTINGS, start_date=dt.date(2026, 11, 16), force_new_cycle=True
    )
    assert {"autumn", "winter"} <= {w.season for w in p_cross.weeks}
    assert all(w.season_focus and w.long_term_priority for w in p_cross.weeks)
    p_win = plan_service.generate_plan12w(
        db_session, SETTINGS, start_date=dt.date(2026, 12, 7), force_new_cycle=True
    )
    assert p_win.weeks[0].season == "winter"
    assert p_win.weeks[0].long_term_priority[0] == "fatLossMuscle"


def test_report_strategy_link_immutability_and_changes(db_session) -> None:
    # 无策略时关联块结构仍完整 + 重算标志保留原时间
    link0 = build_strategy_link(
        db_session, report_generated_at=dt.datetime(2026, 10, 16, 8, 0),
        data_range=(dt.date(2026, 9, 18), dt.date(2026, 10, 16)),
        rule_version=rr.RULE_VERSION, model_version="deepseek-chat", risk_state="normal",
    )
    for k in ("report_generated_at", "data_range", "rule_version", "model_version",
              "strategy_version_id", "strategy_version_number", "risk_state", "is_recalculation"):
        assert k in link0
    assert link0["data_range"] == {"start": "2026-09-18", "end": "2026-10-16"}
    assert link0["strategy_version_id"] is None and link0["is_recalculation"] is False
    assert linkage_complete(link0)

    recalc = build_strategy_link(
        db_session, report_generated_at=dt.datetime(2026, 10, 20, 9, 0),
        data_range=(dt.date(2026, 10, 16), dt.date(2026, 10, 16)),
        rule_version=rr.RULE_VERSION, model_version="",
        is_recalculation=True, recalc_of_generated_at=dt.datetime(2026, 10, 16, 8, 0),
    )
    assert recalc["is_recalculation"] is True
    assert recalc["recalc_of_generated_at"] == "2026-10-16T08:00:00"

    # 有活跃策略 + 日报接线 + 策略变化不改写历史日报 + 窗口变化列表
    for m, mean, std, p10, p90 in (("hrv_last_night_avg", 60, 5, 52, 68),
                                   ("resting_heart_rate", 52, 3, 48, 56),
                                   ("sleep_duration_sec", 25200, 3600, 18000, 32400)):
        db_session.add(BaselineRow(
            metric=m, version=1, window_days=28, mean=mean, std=std, p10=p10, p90=p90, mature=True
        ))
    base = dt.date(2026, 1, 1)
    for i in range(30):
        d = base + dt.timedelta(days=i)
        db_session.add(StandardDailyRow(
            date=d, resting_heart_rate=52, sleep_duration_sec=25200, hrv_last_night_avg=60
        ))
        db_session.add(DailyReportRow(
            date=d, payload={"risk": {"level": "normal", "triggered_rules": []}}
        ))
    db_session.commit()

    s = Settings(_env_file=None, validate_min_replay_match=0.80)  # type: ignore[call-arg]
    strategy_service.ensure_initial_version(db_session, s, on_date=dt.date(2026, 10, 16))
    summary = active_strategy_summary(db_session)
    assert summary["strategy_version_number"] == "season-1.0.0" and summary["season"] == "autumn"
    assert summary["status"] == "active"

    store = StrategyVersionStore(db_session)
    active = store.get_active()
    link1 = build_strategy_link(
        db_session, report_generated_at=dt.datetime.now(),
        data_range=(dt.date(2026, 10, 10), dt.date(2026, 10, 16)),
        rule_version=rr.RULE_VERSION, model_version="deepseek-chat",
    )
    assert link1["strategy_version_id"] == active.strategy_version_id
    assert link1["strategy_status"] == "active" and link1["strategy_effective_at"] is not None

    day = dt.date(2026, 1, 20)
    generate_daily(db_session, day, s)
    before = db_session.exec(
        select(DailyReportRow).where(DailyReportRow.date == day)
    ).first().payload
    assert before["strategy"]["rule_version"] == rr.RULE_VERSION
    assert before["strategy"]["risk_state"]

    v2 = store.create_version(
        payload={"season": "winter", "focus": "冬训"},
        change_type=StrategyChangeType.AI_OPTIMIZE, change_reason="换季优化", created_by="ai",
    )
    store.set_validation(v2.strategy_version_id, status="passed", result={"ok": True})
    store.activate(v2.strategy_version_id)
    store.append_event(event_type="optimize", target_version_id=v2.strategy_version_id)

    after = db_session.exec(
        select(DailyReportRow).where(DailyReportRow.date == day)
    ).first().payload
    assert before == after and after["strategy"]["strategy_version_number"] != v2.version_number
    changes = strategy_changes_in_window(
        db_session, start=dt.date(2020, 1, 1), end=dt.date(2030, 1, 1)
    )
    assert any(c["version_number"] == v2.version_number for c in changes)
    assert all("changed_at" in c and "event_type" in c for c in changes)


def test_five_long_term_goals_reports_index_and_hard_block(db_session) -> None:
    """五项长期目标进展（含 flexibility）、报告索引与周计划硬性安全冲突阻断。"""
    # 空区间 → 全 insufficient
    gp_empty = load_goal_progress(db_session, WS, WS + dt.timedelta(days=6))
    assert set(gp_empty) == set(GOALS)
    assert all(gp_empty[k]["source"] == "insufficient" for k in GOALS)

    # 14 天数据 → 含 delta/baseline，且周报内嵌五项长期目标
    _seed_std_range(db_session, WS - dt.timedelta(days=7), 14, with_load=True, weight_kg=72.2)
    gp = load_goal_progress(db_session, WS, WS + dt.timedelta(days=6))
    for k in GOALS:
        assert gp[k]["label"] and gp[k]["unit"] and isinstance(gp[k]["limitations"], list)
        assert gp[k]["source"] in {"measured", "derived", "insufficient"}
        if gp[k]["source"] == "insufficient":
            assert gp[k]["value"] is None
    assert gp["cardio"]["source"] in {"measured", "derived"}
    assert "baseline" in gp["cardio"] and "delta" in gp["cardio"]

    wrep = generate_weekly(db_session, WS, SETTINGS)
    assert "steps_total" in wrep.goal_progress and set(wrep.goal_progress["goals"]) == set(GOALS)

    # 报告索引
    for i in (0, 1, 2):
        generate_daily(db_session, WS + dt.timedelta(days=i), SETTINGS)
    idx = reports_index(kind="daily", start=None, end=None, session=db_session)
    assert {WS.isoformat(), (WS + dt.timedelta(days=1)).isoformat()} <= {
        p["key"] for p in idx["items"]
    }
    bad_idx = TestClient(app).get("/api/reports/index", params={"kind": "hourly"})
    assert bad_idx.status_code in (400, 422)

    # 结构化冲突与硬阻断
    def _mk_plan(zones: dict[int, str]) -> WeeklyPlan:
        return WeeklyPlan(
            week_start=WS, status="draft", version=1,
            days=[WeekPlanDay(
                date=WS + dt.timedelta(days=i), weekday=i,
                session=TrainingSession(
                    id=f"s-{WS + dt.timedelta(days=i)}", date=WS + dt.timedelta(days=i),
                    sport=Sport.RUNNING, name="训练", target_hr_zone=zones[i],
                    duration_min=40, status=SessionStatus.DRAFT,
                ) if i in zones else None,
            ) for i in range(7)],
        )

    saved_bad = plan_service.save_weekly_plan(db_session, _mk_plan({2: "Z4", 3: "Z4"}), "draft")
    assert saved_bad.conflicts and "recovery_gap" in {c.kind for c in saved_bad.conflicts}
    assert saved_bad.has_hard_block is True
    hard = next(c for c in saved_bad.conflicts if c.hard_block)
    assert set(hard.days) <= {(WS + dt.timedelta(days=i)).isoformat() for i in range(7)}
    with pytest.raises(AppError) as ei:
        plan_service.confirm_weekly_plan(db_session, WS, SETTINGS)
    assert "安全" in ei.value.message or "阻断" in ei.value.message

    plan_service.save_weekly_plan(
        db_session, _mk_plan({0: "Z2", 2: "Z4", 4: "Z2", 5: "Z2"}), "draft"
    )
    ok_plan = plan_service.confirm_weekly_plan(db_session, WS, SETTINGS)
    assert ok_plan.status == "confirmed" and ok_plan.has_hard_block is False
