"""逐分钟压力与身体电量解析、完整度评估与滚动同步回归测试。"""

from __future__ import annotations

import datetime as dt
import io
import json
import zipfile
from pathlib import Path

from app.adapters.garmin import ROLLING_HEALTH_DATASETS
from app.domain.wellness_intraday import (
    assess_day_completeness,
    parse_stress_json_3min,
    parse_wellness_zip,
)
from app.services.intraday_wellness_service import coverage_summary, get_day_intraday_wellness


def _make_empty_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("dummy.txt", "hello")
    return buf.getvalue()


def test_rolling_datasets_include_stress_and_body_battery() -> None:
    assert "stress" in ROLLING_HEALTH_DATASETS
    assert "body_battery" in ROLLING_HEALTH_DATASETS
    assert "lifestyle_logging" in ROLLING_HEALTH_DATASETS


def test_assess_day_completeness_thresholds() -> None:
    assert assess_day_completeness({"granularity": "1min", "total_points": 0}) == "empty"
    assert assess_day_completeness({"granularity": "1min", "total_points": 800}) == "partial"
    assert assess_day_completeness({"granularity": "1min", "total_points": 1200}) == "complete"
    assert assess_day_completeness({"granularity": "3min", "total_points": 399}) == "partial"
    assert assess_day_completeness({"granularity": "3min", "total_points": 400}) == "complete"


def test_parse_wellness_zip_with_mocked_fit_messages(monkeypatch) -> None:
    t0 = dt.datetime(2026, 10, 1, 0, 0, tzinfo=dt.UTC)
    t1 = dt.datetime(2026, 10, 1, 0, 1, tzinfo=dt.UTC)

    class _FakeDecoder:
        def __init__(self, _stream):
            pass

        def read(self):
            return (
                {
                    "stress_level_mesgs": [
                        {"stress_level_time": t1, "stress_level_value": 35, 3: 68},
                        {"stress_level_time": t0, "stress_level_value": -1, 3: 70},
                        {"stress_level_time": t0, "stress_level_value": 20, 3: None},
                    ]
                },
                [],
            )

    monkeypatch.setattr("app.domain.wellness_intraday.Decoder", _FakeDecoder)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("123_WELLNESS.fit", b"fake-fit-bytes")

    res = parse_wellness_zip(buf.getvalue(), date_str="2026-10-01")
    assert res["granularity"] == "1min"
    assert res["source"] == "health_snapshot_wellness_fit"
    assert res["total_points"] == 2
    assert res["valid_stress_points"] == 2
    assert res["valid_bb_points"] == 2
    assert res["stress_avg"] == 27.5
    assert res["stress_max"] == 35
    assert res["bb_min"] == 68
    assert res["bb_max"] == 70
    assert res["completeness"] == "partial"
    assert res["points"][0]["t"] < res["points"][1]["t"]


def test_parse_stress_json_3min_merges_stress_and_bb() -> None:
    payload = {
        "calendarDate": "2026-12-06",
        "stressValuesArray": [[1796486400000, 42], [1796486580000, -1]],
        "bodyBatteryValuesArray": [
            [1796486400000, "MEASURED", 55, 3.0],
            [1796486580000, "MEASURED", 54, 3.0],
        ],
    }
    res = parse_stress_json_3min(payload)
    assert res["granularity"] == "3min"
    assert res["total_points"] == 2
    assert res["valid_stress_points"] == 1
    assert res["valid_bb_points"] == 2
    assert res["stress_avg"] == 42.0
    assert res["bb_min"] == 54
    assert res["bb_max"] == 55


def test_service_prefers_1min_derived_and_falls_back_to_3min(tmp_path: Path) -> None:
    raw_root = tmp_path / "raw" / "garmin"
    derived_root = tmp_path / "derived"
    (derived_root / "intraday_wellness").mkdir(parents=True)
    (raw_root / "stress").mkdir(parents=True)

    d1 = dt.date(2026, 8, 1)
    d2 = dt.date(2026, 11, 1)

    (derived_root / "intraday_wellness" / f"{d1.isoformat()}.json").write_text(
        json.dumps(
            {
                "date": d1.isoformat(),
                "granularity": "1min",
                "source": "health_snapshot_wellness_fit",
                "completeness": "complete",
                "total_points": 1440,
                "points": [{"t": 1000, "s": 20, "bb": 80}],
            }
        ),
        encoding="utf-8",
    )
    (raw_root / "stress" / f"{d1.isoformat()}.json").write_text(
        json.dumps({"stressValuesArray": [[1000, 99]]}),
        encoding="utf-8",
    )
    (raw_root / "stress" / f"{d2.isoformat()}.json").write_text(
        json.dumps(
            {
                "stressValuesArray": [[2000, 30]],
                "bodyBatteryValuesArray": [[2000, "M", 65, 3]],
            }
        ),
        encoding="utf-8",
    )

    r1 = get_day_intraday_wellness(raw_root, derived_root, d1)
    assert r1["granularity"] == "1min"
    assert r1["total_points"] == 1440

    r2 = get_day_intraday_wellness(raw_root, derived_root, d2)
    assert r2["granularity"] == "3min"
    assert r2["points"][0]["bb"] == 65

    cov = coverage_summary(raw_root, derived_root, d1, d1)
    assert cov["one_min"]["complete_days"] == 1
    assert cov["effective_covered_days"] == 1

    # 空 zip 不崩
    assert parse_wellness_zip(_make_empty_zip(), date_str="2026-01-01")["total_points"] == 0
