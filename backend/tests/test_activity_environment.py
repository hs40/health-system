"""活动实测环境提取与 Garmin 室外活动天气归档单测。"""

from __future__ import annotations

import gzip
import json
from pathlib import Path

from app.adapters.garmin import GarminAdapter, is_outdoor_gps_activity
from app.storage.activity_source import load_activity_environment
from tests.conftest import make_settings


def _write_fit_jsonl(raw_root: Path, activity_id: str, rows: list[dict]) -> None:
    p = raw_root / "fit_jsonl" / f"{activity_id}.jsonl.gz"
    p.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(p, "wt", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def test_environment_priority_activity_weather_and_record_altitude(tmp_path: Path) -> None:
    raw_root = tmp_path / "raw" / "garmin"
    wx_dir = raw_root / "activity_weather"
    wx_dir.mkdir(parents=True, exist_ok=True)
    # Garmin Connect /weather 默认 °F 与 mph
    (wx_dir / "1001.json").write_text(
        json.dumps({"temp": 68.0, "relativeHumidity": 50.0, "windSpeed": 10.0}),
        encoding="utf-8",
    )
    _write_fit_jsonl(
        raw_root,
        "1001",
        [
            {"m": "weather_conditions", "d": {"temperature": 25.0, "relative_humidity": 60}},
            {"m": "session", "d": {"avg_temperature": 31.0, "enhanced_avg_altitude": 120.0}},
            {"m": "record", "d": {"enhanced_altitude": 100.0}},
        ],
    )
    env = load_activity_environment(
        raw_root,
        "1001",
        activity_payload={"avgElevation": 80.0},
        record_altitudes=[42.0, 44.0, 46.0],
    )
    assert env.temp_c == 20.0
    assert env.temp_source == "garmin_activity_weather"
    assert env.humidity_pct == 50.0
    assert env.wind_mps == 4.47
    assert env.altitude_m == 44.0
    assert env.altitude_source == "garmin_activity_record"
    assert env.wbgt_c is not None and 10.0 < env.wbgt_c < 22.0


def test_environment_explicit_celsius_and_kmh_and_thermistor_fallback(tmp_path: Path) -> None:
    raw_root = tmp_path / "raw" / "garmin"
    wx_dir = raw_root / "activity_weather"
    wx_dir.mkdir(parents=True, exist_ok=True)
    (wx_dir / "1002.json").write_text(
        json.dumps({
            "temp": 28.5,
            "tempUnit": "C",
            "relativeHumidity": 70.0,
            "windSpeed": 18.0,
            "windSpeedUnit": "km/h",
        }),
        encoding="utf-8",
    )
    env = load_activity_environment(raw_root, "1002")
    assert env.temp_c == 28.5
    assert env.wind_mps == 5.0
    assert env.temp_source == "garmin_activity_weather"

    # 回退到腕表热敏电阻时必须标记 watch_thermistor
    _write_fit_jsonl(
        raw_root,
        "1003",
        [
            {"m": "session", "d": {"avg_temperature": 32.4, "avg_altitude": 1520.0}},
            {"m": "record", "d": {"enhanced_altitude": 1550.0}},
        ],
    )
    env3 = load_activity_environment(raw_root, "1003")
    assert env3.temp_c == 32.4
    assert env3.temp_source == "watch_thermistor"
    assert env3.altitude_m == 1550.0
    assert env3.altitude_source == "fit_record"


def test_environment_missing_returns_none_gracefully(tmp_path: Path) -> None:
    raw_root = tmp_path / "raw" / "garmin"
    env = load_activity_environment(raw_root, "missing_id")
    assert env.temp_c is None
    assert env.humidity_pct is None
    assert env.altitude_m is None
    assert env.wbgt_c is None
    assert env.temp_source is None


def test_garmin_outdoor_gps_detection_and_weather_sync(tmp_path: Path) -> None:
    assert is_outdoor_gps_activity({
        "activityId": 1,
        "activityType": {"typeKey": "running"},
        "startLatitude": 31.2,
        "startLongitude": 121.5,
    })
    assert not is_outdoor_gps_activity({
        "activityId": 2,
        "activityType": {"typeKey": "strength_training"},
    })
    assert not is_outdoor_gps_activity({
        "activityId": 3,
        "activityType": {"typeKey": "indoor_cardio"},
        "indoor": True,
    })

    settings = make_settings(tmp_path)
    adapter = GarminAdapter(settings)

    class _FakeClient:
        def get_activity_weather(self, aid: str) -> dict:
            return {"temp": 59.0, "relativeHumidity": 45}

    written = adapter.sync_activity_weather(1, client_obj=_FakeClient())
    assert written is True
    # append-only: second call without force skips
    assert adapter.sync_activity_weather(1, client_obj=_FakeClient()) is False
    wx_path = adapter.raw_root / "activity_weather" / "1.json"
    saved = json.loads(wx_path.read_text(encoding="utf-8"))
    assert saved["temp"] == 59.0
