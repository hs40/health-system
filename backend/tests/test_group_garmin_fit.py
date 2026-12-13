"""合并测试组 3B：FIT 明细补齐/告警/调度、FIT 解析引擎、Garmin 标准化/数据集与环境归一化。"""

from __future__ import annotations

import datetime as dt
import gzip
import json
from pathlib import Path

import pytest
from apscheduler.triggers.cron import CronTrigger
from fastapi.testclient import TestClient

from app.adapters.garmin import (
    DATASETS,
    OPTIONAL_DATASETS,
    GarminAdapter,
    _epoch_ms_to_local,
    _grams_to_kg,
)
from app.adapters.weather import LocationInfo, WeatherResult
from app.config import Settings, get_settings
from app.main import app
from app.orchestrator import scheduler as sched
from app.parsers.fit import (
    ParsedFit,
    RecordPoint,
    _apply_scale,
    _build_records,
    _jsonable,
    _mesg_name,
    _resolve_field,
    parse_fit,
    write_jsonl_gz,
)
from app.schemas.domain import EnvironmentDaily, RawDailyRef, StandardDaily
from app.services import fit_backfill as fb
from app.services.environment_service import _normalize, _pick_daily
from app.storage.activity_source import load_activities, load_fit_messages, load_sets
from app.storage.environment_store import get_environment, upsert_environment
from app.storage.standard_store import from_row, to_row

FIT_DIR = Path(__file__).resolve().parents[2] / "data" / "raw" / "garmin" / "fit"
D_FIT = dt.date(2026, 11, 8)
D_STD = dt.date(2026, 10, 13)
D_DS = dt.date(2026, 10, 15)
D_ENV = dt.date(2026, 10, 16)


def _parsed(aid: str, hrs: list[int]) -> ParsedFit:
    return ParsedFit(
        activity_id=aid, file_sha256="fake-sha256", file_bytes=128,
        messages={"record": [
            {"timestamp": f"2026-11-08T07:00:{i:02d}+00:00", "heart_rate": hr}
            for i, hr in enumerate(hrs)
        ]},
    )


def _write_acts(root: Path, aids: list[str]) -> None:
    d = root / "activities"
    d.mkdir(parents=True, exist_ok=True)
    (d / "2026-11-08.json").write_text(
        json.dumps([
            {"activityId": aid, "activityType": {"typeKey": "running"},
             "startTimeLocal": "2026-11-08 07:00:00", "startTimeGMT": "2026-11-08 07:00:00"}
            for aid in aids
        ], ensure_ascii=False),
        encoding="utf-8",
    )


def _summary(**kw: object) -> dict:
    return {"ok": True, "filled": [], "no_fit": [], "parse_failed": [],
            "skipped": 0, "failures": {}, **kw}


# ============================================================
# 1. FIT 逐秒明细补齐、就地解析、告警与调度任务
# ============================================================
def test_fit_backfill_write_fill_isolate_and_ensure_jsonl(tmp_path: Path) -> None:
    root = tmp_path / "garmin"
    assert fb.write_parsed_fit(root, _parsed("655296550", [130, 135, 140])) == 3
    r0 = load_fit_messages(root, "655296550", {"record"})
    assert r0.source == "present"
    assert [r["heart_rate"] for r in r0.by_type["record"]] == [130, 135, 140]

    # 只补缺 gz，不覆盖已有 gz，单条 fetch/parse 失败隔离
    r1 = tmp_path / "g1"
    _write_acts(r1, ["a1", "a2", "b1", "b2", "b3"])
    fb.write_parsed_fit(r1, _parsed("a1", [999]))
    fetched: list[str] = []

    def _fetcher(aid: str) -> bytes | None:
        fetched.append(aid)
        return None if aid == "b1" else b"fake-fit"

    def _parser(path: Path) -> ParsedFit:
        if path.stem == "b2":
            raise RuntimeError("decode failed")
        return _parsed(path.stem, [130, 135])

    res = fb.backfill_missing(r1, load_activities(r1), _fetcher, parse=_parser)
    assert "a1" not in fetched and res.skipped == 1
    assert set(res.ok) == {"a2", "b3"} and res.no_fit == ["b1"] and res.parse_failed == ["b2"]
    assert res.failures["b1"] and "decode failed" in res.failures["b2"]
    hr_of = lambda root_d, aid: [  # noqa: E731
        r["heart_rate"] for r in load_fit_messages(root_d, aid, {"record"}).by_type["record"]
    ]
    assert hr_of(r1, "a1") == [999] and hr_of(r1, "a2") == [130, 135]

    # ensure_fit_jsonl：无 .fit 且无 fetcher → False
    r2 = tmp_path / "g2"
    assert fb.ensure_fit_jsonl(r2, "655588430") is False
    assert not (r2 / "fit_jsonl" / "655588430.jsonl.gz").exists()

    # 已有 .fit → 复用，零 fetcher 调用
    (r2 / "fit").mkdir(parents=True)
    (r2 / "fit" / "655588430.fit").write_bytes(b"FAKE-FIT")
    calls: list[str] = []
    set_fit = ParsedFit(
        activity_id="655588430", file_sha256="f", file_bytes=8,
        messages={"set": [{"set_type": "active", "category": ["plank", "plank"],
                           "category_subtype": [0, 0], "repetitions": 20,
                           "duration": 0, "weight": 0, "start_time": None} for _ in range(3)]},
    )
    assert fb.ensure_fit_jsonl(
        r2, "655588430", fetcher=lambda a: calls.append(a) or None, parse=lambda p: set_fit
    ) is True
    assert calls == [] and len(load_sets(r2, "655588430")) == 3

    # 已有 gz → 幂等跳过 fetcher 与 parse
    r3 = tmp_path / "g3"
    fb.write_parsed_fit(r3, _parsed("655588430", [999]))
    c3: list[str] = []
    assert fb.ensure_fit_jsonl(
        r3, "655588430",
        fetcher=lambda a: c3.append(a) or None,
        parse=lambda p: c3.append("p") or _parsed("655588430", [1]),
    ) is True
    assert c3 == []
    assert hr_of(r3, "655588430") == [999]

    # 缺 .fit 时调 fetcher 并落盘；解析失败隔离不留坏 gz
    r4 = tmp_path / "g4"
    c4: list[str] = []
    assert fb.ensure_fit_jsonl(
        r4, "a_dl", fetcher=lambda a: c4.append(a) or b"DL", parse=lambda p: _parsed("a_dl", [130])
    ) is True
    assert c4 == ["a_dl"] and (r4 / "fit" / "a_dl.fit").read_bytes() == b"DL"
    (r4 / "fit" / "a_bad.fit").write_bytes(b"BAD")
    assert fb.ensure_fit_jsonl(
        r4, "a_bad", fetcher=lambda a: None,
        parse=lambda p: (_ for _ in ()).throw(RuntimeError("decode failed")),
    ) is False
    assert not (r4 / "fit_jsonl" / "a_bad.jsonl.gz").exists()


def test_fit_backfill_alerts_ledger_run_and_api_transition(tmp_path: Path, monkeypatch) -> None:
    assert fb.build_alert(_summary(filled=["a1"]), D_FIT) is None
    alert = fb.build_alert(
        _summary(no_fit=["a1", "a2"], parse_failed=["a3"],
                 failures={"a1": "无 FIT", "a3": "decode failed"}),
        D_FIT,
    )
    assert alert is not None and alert["ref_id"] == "fitBackfill:2026-11-08"
    assert "缺 FIT 2 条" in alert["body"] and "解析失败 1 条" in alert["body"]

    # dingtalk_reasons：部分失败/无尝试静默；整批失败/401 登录失效/连续 3 天缺口上报
    rep_dir = tmp_path / "reports"
    rep_dir.mkdir()
    assert fb.dingtalk_reasons(_summary(filled=["a1"], no_fit=["a2"], failures={"a2": "超时"}),
                               rep_dir, D_FIT) == []
    assert fb.dingtalk_reasons(_summary(skipped=10), rep_dir, D_FIT) == []
    assert "整批补齐失败" in fb.dingtalk_reasons(
        _summary(no_fit=["a1", "a2"], failures={"a1": "x", "a2": "y"}), rep_dir, D_FIT
    )
    assert any("登录" in r for r in fb.dingtalk_reasons(
        _summary(filled=["a1"], no_fit=["a2"], failures={"a2": "取 FIT 异常 401 Unauthorized"}),
        rep_dir, D_FIT,
    ))
    for i in range(3):
        (rep_dir / f"{(D_FIT - dt.timedelta(days=i)).isoformat()}.json").write_text(
            json.dumps(_summary(no_fit=["x"], failures={"x": "y"})), encoding="utf-8"
        )
    assert any("连续" in r for r in fb.dingtalk_reasons(
        _summary(filled=["a1"], no_fit=["a2"], failures={"a2": "超时"}), rep_dir, D_FIT
    ))

    # write_ledger + run_backfill 编排
    lp = fb.write_ledger(
        tmp_path / "garmin_l",
        _summary(filled=["a1"], no_fit=["a2"], failures={"a2": "Garmin 未返回 FIT"}), D_FIT,
    )
    assert lp == tmp_path / "garmin_l" / "_backfill_reports" / "2026-11-08.json"
    assert json.loads(lp.read_text(encoding="utf-8"))["failures"] == {"a2": "Garmin 未返回 FIT"}

    s = Settings(_env_file=None, raw_data_dir=tmp_path / "raw_run")  # type: ignore[call-arg]
    sent, ding = [], []
    monkeypatch.setattr(fb, "load_activities", lambda _r: {"x1": object()})
    monkeypatch.setattr(fb, "_send_message_center", lambda a: sent.append(a))
    monkeypatch.setattr(fb, "_send_dingtalk", lambda _s, r: ding.append(r))
    out = fb.run_backfill(s, fetcher=lambda _a: None, today=D_FIT)
    assert out["no_fit"] == ["x1"] and len(sent) == 1
    assert (tmp_path / "raw_run" / "garmin" / "_backfill_reports" / "2026-11-08.json").exists()
    assert any("整批" in r for rs in ding for r in rs)

    # S5：详情接口 fit_missing → ok
    monkeypatch.undo()
    root_api = tmp_path / "raw_api" / "garmin"
    _write_acts(root_api, ["a1"])
    app.dependency_overrides[get_settings] = lambda: Settings(  # type: ignore[call-arg]
        _env_file=None, raw_data_dir=tmp_path / "raw_api"
    )
    try:
        c = TestClient(app)
        params = {"date": "2026-11-08", "seq": 1}
        assert c.get("/api/activities/detail", params=params).json()["activity"][
            "hr_data_state"
        ] == "fit_missing"
        fb.backfill_missing(
            root_api, load_activities(root_api), lambda _a: b"f",
            parse=lambda p: _parsed(p.stem, [130, 135, 140]),
        )
        after = c.get("/api/activities/detail", params=params).json()["activity"]
        assert after["hr_data_state"] == "ok" and len(after["hr_series"]) == 3
        assert load_fit_messages(root_api, "a1", {"record"}).source == "present"
    finally:
        app.dependency_overrides.clear()


def test_fit_backfill_scheduler_job(monkeypatch) -> None:
    """默认 23:30 注册 fit_backfill（错开 23:00 local_evening_sync），异常绝不抛穿进程。"""
    assert Settings(_env_file=None).fit_backfill_cron == "30 23 * * *"  # type: ignore[call-arg]
    job = sched.build_scheduler().get_job("fit_backfill")
    assert job is not None and isinstance(job.trigger, CronTrigger)
    fields = {f.name: str(f) for f in job.trigger.fields}
    assert fields["hour"] == "23" and fields["minute"] == "30"

    sentinel = {"ok": True, "filled": ["655296550"]}
    monkeypatch.setattr(sched, "get_settings", lambda: object())
    monkeypatch.setattr(sched, "run_backfill", lambda *a, **k: sentinel)
    assert sched.run_fit_backfill_job() == sentinel

    monkeypatch.setattr(
        sched, "run_backfill", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("garmin down"))
    )
    err = sched.run_fit_backfill_job()
    assert err["ok"] is False and err["errors"]


# ============================================================
# 2. FIT 解析引擎（纯函数 + 真实样本集成）
# ============================================================
def test_fit_parser_pure_functions_and_jsonl_roundtrip(tmp_path: Path) -> None:
    assert _mesg_name("record_mesgs") == ("record", 20)
    assert _mesg_name("session_mesgs")[0] == "session"
    assert _mesg_name("233") == ("private_233", 233) and _mesg_name("79") == ("private_79", 79)

    name, defn = _resolve_field(79, "0")
    assert name == "vo2_max" and defn is not None and defn["scale"] == pytest.approx(2048 / 7)
    assert _resolve_field(20, "107") == ("private_107", None)
    assert _resolve_field(20, "heart_rate") == ("heart_rate", None)

    assert _apply_scale(11757, defn) == pytest.approx(11757 / (2048 / 7))
    assert _apply_scale(74, None) == 74
    assert _apply_scale(True, defn) is True and _apply_scale("x", defn) == "x"

    t0 = dt.datetime(2026, 10, 14, 9, 43, 12, tzinfo=dt.UTC)
    pts = _build_records([
        {"timestamp": t0, "heart_rate": 74, "cadence": 80, "fractional_cadence": 0.5},
        {"timestamp": t0, "speed": 2.5, "altitude": 100.0},
        {"heart_rate": 100},
        {"timestamp": None},
    ])
    assert len(pts) == 2 and pts[0].cadence == pytest.approx(80.5)
    assert pts[1].speed == pytest.approx(2.5) and pts[1].altitude == pytest.approx(100.0)

    jout = _jsonable({
        "when": dt.datetime(2026, 10, 17, 12, 0, tzinfo=dt.UTC),
        "pair": [1, 2], "blob": b"\x01\x02",
        "inner": {"k": dt.datetime(2026, 1, 1, tzinfo=dt.UTC)},
    })
    assert jout["when"] == "2026-10-17T12:00:00+00:00" and jout["blob"] == "0102"
    assert jout["inner"]["k"] == "2026-01-01T00:00:00+00:00" and json.dumps(jout)

    gz = tmp_path / "1.jsonl.gz"
    parsed = ParsedFit(
        activity_id="1", file_sha256="x", file_bytes=0,
        records=[RecordPoint(seq=0, t=1, hr=100)],
        messages={
            "record": [{"timestamp": dt.datetime(2026, 1, 1, tzinfo=dt.UTC), "heart_rate": 100}],
            "private_233": [{"private_2": [0, 0, 0, 64]}],
        },
    )
    assert write_jsonl_gz(parsed, gz) == 2
    with gzip.open(gz, "rt", encoding="utf-8") as fh:
        rows = [json.loads(ln) for ln in fh]
    assert [r["m"] for r in rows] == ["private_233", "record"] and rows[1]["d"]["heart_rate"] == 100


@pytest.mark.skipif(not FIT_DIR.exists(), reason="本地无 FIT 数据目录")
def test_fit_parser_real_sample_cross_check_and_vo2max() -> None:
    path = FIT_DIR / "651549432.fit"
    if not path.exists():
        pytest.skip("缺少样本文件 651549432.fit")
    parsed = parse_fit(path)
    assert parsed.activity_id == "651549432" and parsed.record_count > 1000
    assert parsed.counts["record"] == parsed.record_count
    assert round(parsed.messages["private_140"][0]["vo2_max"]) == 40


# ============================================================
# 3. Garmin 标准化口径与数据集扩充
# ============================================================
def test_garmin_standardize_fields_refs_and_helpers(tmp_path: Path) -> None:
    def _from_raw(payloads: dict[str, object]) -> StandardDaily:
        a = GarminAdapter(Settings(_env_file=None))  # type: ignore[call-arg]
        a.read_raw = lambda ds, d: payloads.get(ds)  # type: ignore[method-assign]
        return a.standardize(D_STD)

    sd = _from_raw({
        "daily_summary": {
            "restingHeartRate": 52, "minHeartRate": 48, "maxHeartRate": 76,
            "totalSteps": 1234, "activeKilocalories": 300, "moderateIntensityMinutes": 10,
            "vigorousIntensityMinutes": 5, "bodyBatteryMostRecentValue": 38,
            "bodyBatteryAtWakeTime": 76, "avgWakingRespirationValue": 18,
        },
        "sleep": {"dailySleepDTO": {
            "sleepTimeSeconds": 26400, "sleepStartTimestampLocal": 1791849185000,
            "sleepScores": {"overall": {"value": 77, "qualifierKey": "FAIR"}},
        }},
        "hrv": {"hrvSummary": {"lastNightAvg": 64}},
    })
    assert (sd.resting_heart_rate, sd.min_heart_rate, sd.max_heart_rate) == (52, 48, 76)
    assert (sd.steps, sd.active_calories, sd.intensity_moderate_min) == (1234, 300, 10)
    assert sd.intensity_vigorous_min == 5
    assert (sd.body_battery_wake, sd.body_battery_morning, sd.sleep_score) == (38, 76, 77)
    assert (sd.respiration_avg, sd.sleep_duration_sec, sd.hrv_last_night_avg) == (18.0, 26400, 64.0)

    sd_empty = _from_raw({})
    assert sd_empty.resting_heart_rate is None and sd_empty.sleep_score is None
    assert sd_empty.body_battery_morning is None and sd_empty.hrv_last_night_avg is None

    # 本地时间戳按 UTC 墙钟还原（offset=0）与克转千克
    assert _epoch_ms_to_local(1791849185000) == dt.datetime.fromtimestamp(
        1791849185000 / 1000, tz=dt.UTC
    ).replace(tzinfo=None)
    assert _grams_to_kg(72500) == 72.5 and _grams_to_kg(None) is None

    # source_refs 回溯与存储往返
    s = Settings(_env_file=None, raw_data_dir=tmp_path / "raw")  # type: ignore[call-arg]
    a = GarminAdapter(s)
    assert a.standardize(D_STD).source_refs == []
    for ds, pl in (("daily_summary", {"restingHeartRate": 52}),
                   ("sleep", {"dailySleepDTO": {"sleepTimeSeconds": 26400}}),
                   ("stress", {"avgStressLevel": 30})):
        p = a._raw_path(ds, D_STD)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(pl), encoding="utf-8")
    refs = a.standardize(D_STD).source_refs
    assert {r.dataset for r in refs} == {"daily_summary", "sleep"}
    assert all(r.source == "garmin" and r.date == D_STD and r.path.startswith("garmin/")
               and r.fetched_at is not None for r in refs)
    ref = RawDailyRef(
        source="garmin", dataset="hrv", date=D_STD,
        path="garmin/hrv/2026-10-13.json", fetched_at=dt.datetime(2026, 10, 14, 9, 0),
    )
    assert from_row(to_row(StandardDaily(date=D_STD, resting_heart_rate=50,
                                         source_refs=[ref]))).source_refs == [ref]


class _StrictClient:
    def __init__(self, responses: dict[str, object]) -> None:
        self._responses = responses

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)

        def _call(*_a, **_kw):
            if name not in self._responses:
                raise AssertionError(f"未预期的 Garmin 接口：{name}")
            return self._responses[name]

        return _call


PER_DAY_NEW = {
    "training_readiness": "get_training_readiness", "training_status": "get_training_status",
    "max_metrics": "get_max_metrics", "fitness_age": "get_fitnessage_data",
    "endurance_score": "get_endurance_score", "hill_score": "get_hill_score",
    "rhr_daily": "get_rhr_day", "steps_data": "get_steps_data", "floors": "get_floors",
    "intensity_minutes": "get_intensity_minutes_data", "calories_daily": "get_calories_daily",
    "all_day_events": "get_all_day_events",
}


@pytest.mark.parametrize("dataset,method", sorted(PER_DAY_NEW.items()))
def test_garmin_per_day_dataset_mapping(dataset: str, method: str) -> None:
    a = GarminAdapter(Settings(_env_file=None))  # type: ignore[call-arg]
    assert dataset in DATASETS and dataset in OPTIONAL_DATASETS
    got = a._fetch(_StrictClient({method: {"probe": dataset}}), dataset, D_DS)
    assert got == {"probe": dataset}


def test_garmin_weight_lifestyle_hydration_and_subset_sync(monkeypatch) -> None:
    for name in ("weight", "lifestyle_logging", "hydration"):
        assert name in DATASETS and name in OPTIONAL_DATASETS
    a = GarminAdapter(Settings(_env_file=None))  # type: ignore[call-arg]
    rec = {"samplePk": 1, "calendarDate": "2026-10-15", "weight": 69800.0,
           "sourceType": "MANUAL", "timestampGMT": 1792020840000}
    assert a._fetch(_StrictClient({"get_body_composition": {"dateWeightList": [rec]}}),
                    "weight", D_DS)["weight"] == 69800.0
    assert a._fetch(_StrictClient({"get_body_composition": {"dateWeightList": []}}),
                    "weight", D_DS) is None
    life = {"calendarDate": "2026-10-20",
            "dailyLogsReport": [{"name": "Alcohol", "logStatus": "NO"}]}
    hyd = {"calendarDate": "2026-10-20", "valueInML": 0.0, "goalInML": 3280.0}
    assert a._fetch(_StrictClient({"get_lifestyle_logging_data": life}),
                    "lifestyle_logging", D_DS) == life
    assert a._fetch(_StrictClient({"get_hydration_data": hyd}), "hydration", D_DS) == hyd

    # 空新数据集不判 missing；指定 subset 只拉对应接口
    full_client = _StrictClient({
        "get_user_summary": {"totalSteps": 8000}, "get_sleep_data": {"dailySleepDTO": {}},
        "get_hrv_data": {"hrvSummary": {}}, "get_heart_rates": {}, "get_body_battery": [],
        "get_stress_data": {}, "get_spo2_data": {}, "get_respiration_data": {},
        "get_activities_by_date": [], "get_body_composition": {"dateWeightList": []},
        "get_lifestyle_logging_data": {"calendarDate": D_DS.isoformat(), "dailyLogsReport": []},
        "get_hydration_data": {"calendarDate": D_DS.isoformat(), "valueInML": 0.0},
    })
    monkeypatch.setattr(GarminAdapter, "_write_raw", lambda self, ds, d, p: True)
    monkeypatch.setattr(GarminAdapter, "client", lambda self: full_client)
    res_all = a.sync_day(D_DS)
    assert all(n not in res_all.missing for n in ("weight", "lifestyle_logging", "hydration"))

    monkeypatch.setattr(
        GarminAdapter, "client",
        lambda self: _StrictClient({"get_body_composition": {"dateWeightList": [rec]}}),
    )
    res_sub = a.sync_day(D_DS, datasets=["weight"])
    assert res_sub.fetched == ["weight"] and res_sub.missing == [] and res_sub.errors == {}


# ============================================================
# 4. 环境数据归一化与存储优先级
# ============================================================
def test_environment_normalize_pick_and_store_preference(db_session) -> None:
    loc = LocationInfo(location_id="101220601", name="宜秀区", lat="30.51", lon="117.03")
    cur = _normalize(D_ENV, loc, {
        "condition": {"text": "雾", "code": "501"}, "temperature": {"value": 21.25},
        "humidity": 0.91, "precipitation": {"amount": {"value": 0.09}, "type": "rain"},
        "wind": {"scale": 1},
    }, True)
    assert (cur.available, cur.temp_c, cur.humidity, cur.weather_text) == (True, 21.25, 91.0, "雾")
    assert (cur.is_rain, cur.is_snow, cur.precip_mm, cur.wind_scale, cur.location_id) == (
        True, False, 0.09, "1", "101220601"
    )

    daily_item = {
        "forecastStartTime": "2026-10-15T16:00Z", "temperatureMax": {"value": 24.14},
        "daytime": {"condition": {"text": "阵雨"}, "precipitation": {"amount": {"value": 5.01},
                    "type": "rain"}, "wind": {"scale": 3}, "humidity": 0.86},
    }
    d_env = _normalize(D_ENV, loc, {"day": daily_item}, True)
    assert (d_env.temp_c, d_env.humidity, d_env.weather_text, d_env.is_rain, d_env.precip_mm,
            d_env.wind_scale) == (24.14, 86.0, "阵雨", True, 5.01, "3")
    snow = _normalize(D_ENV, loc, {"day": {
        "forecastStartTime": "2026-10-15T16:00Z", "temperatureMax": {"value": -1.0},
        "daytime": {"condition": {"text": "小雪"},
                    "precipitation": {"amount": {"value": 2.0}, "type": "snow"}},
    }}, True)
    assert snow.is_snow is True and snow.is_rain is False and snow.temp_c == -1.0

    # _pick_daily 本地日历匹配 / 无匹配 / 透传不可用
    p_ok = _pick_daily(WeatherResult(available=True, data={"days": [daily_item]}), D_ENV)
    assert p_ok.available is True and p_ok.data["day"] is daily_item
    p_miss = _pick_daily(
        WeatherResult(available=True, data={"days": [daily_item]}), dt.date(2030, 1, 1)
    )
    assert p_miss.available is False and "2030-01-01" in (p_miss.error or "")
    assert _pick_daily(WeatherResult(available=False, error="boom"), D_ENV).available is False

    # 同日失败态与可用态并存优先返回可用态；均不可用时返回最新抓取
    upsert_environment(db_session, EnvironmentDaily(
        date=D_ENV, location_id="", location_name="旧", available=False, source="qweather",
        fetched_at=dt.datetime(2026, 10, 17, 9, 0),
    ))
    upsert_environment(db_session, EnvironmentDaily(
        date=D_ENV, location_id="101220601", location_name="新", available=False, source="qweather",
        fetched_at=dt.datetime(2026, 10, 17, 12, 0),
    ))
    assert get_environment(db_session, D_ENV).location_name == "新"
    upsert_environment(db_session, EnvironmentDaily(
        date=D_ENV, location_id="101220601", location_name="安庆", lat="30.53", lon="117.12",
        available=True, temp_c=27.5, weather_text="雾", source="qweather",
        fetched_at=dt.datetime(2026, 10, 17, 12, 13),
    ))
    got = get_environment(db_session, D_ENV)
    assert got.available is True and got.temp_c == 27.5 and got.location_id == "101220601"

    key_default = Settings.model_fields["qweather_private_key_path"].default
    assert str(key_default).replace("\\", "/").startswith("../secrets/")
