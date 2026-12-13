"""同步校验引擎纯函数单元测试。"""

from __future__ import annotations

import datetime as dt

import pytest

from app.domain.verify import (
    FAIL_STATES,
    STATE_AMBIGUOUS,
    STATE_MISMATCH,
    STATE_MISSING_LOCAL,
    STATE_MISSING_REMOTE,
    STATE_OK,
    CheckResult,
    canonical_sha256,
    check_standard_daily,
    compare_online_garmin,
    diff_fields,
    exit_code,
    rehydrate_record_row,
    same_value,
    summarize,
)
from app.parsers.fit import _build_records
from app.services.verify_service import code_fingerprint

DAY = dt.date(2026, 10, 17)


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        (1.0, 1.0 + 1e-12, True),
        (100.0, 100.5, False),
        (True, 1, False),
        (False, 0, False),
        (True, True, True),
        (None, None, True),
        (None, 1, False),
        ("BALANCED", "BALANCED", True),
        ("BALANCED", "LOW", False),
        (dt.datetime(2026, 10, 16, 23, 14, 51), dt.datetime(2026, 10, 16, 23, 14, 51), True),
        (dt.datetime(2026, 10, 16, 23, 14, 51), dt.datetime(2026, 10, 16, 23, 14, 52), False),
    ],
)
def test_same_value(a, b, expected) -> None:
    assert same_value(a, b) is expected


def test_diff_fields_three_states() -> None:
    assert diff_fields({"a": None}, {"a": None}, ("a",)) == []
    assert diff_fields({"a": None}, {"a": 71.0}, ("a",)) == [
        {"field": "a", "reason": "db_missing", "recomputed": 71.0}
    ]
    assert diff_fields({"a": 71.0}, {"a": None}, ("a",)) == [
        {"field": "a", "reason": "db_only", "db": 71.0}
    ]
    val_diff = diff_fields({"a": 60}, {"a": 71}, ("a",))
    assert val_diff == [{"field": "a", "reason": "value", "db": 60, "recomputed": 71}]
    assert diff_fields({"a": 1, "id": 9}, {"a": 1, "date": DAY}, ("a",)) == []


def test_canonical_sha256_stability() -> None:
    assert canonical_sha256({"a": 1, "b": 2}) == canonical_sha256({"b": 2, "a": 1})
    assert canonical_sha256({"a": "中文", "b": 2}) == canonical_sha256({"b": 2, "a": "中文"})
    assert canonical_sha256({"t": dt.datetime(2026, 10, 16, 23, 14, 51)}) == canonical_sha256(
        {"t": "2026-10-16 23:14:51"}
    )


def test_check_standard_daily() -> None:
    row = {"steps": 2023, "resting_heart_rate": 49, "weight_kg": None}
    assert check_standard_daily(DAY, row, dict(row)).state == STATE_OK
    mismatch = check_standard_daily(DAY, {"steps": 2023}, {"steps": 2024})
    assert mismatch.state == STATE_MISMATCH
    assert mismatch.detail["problems"]["fields"][0]["field"] == "steps"
    assert mismatch.entity_id == "2026-10-17"


def test_compare_online_garmin() -> None:
    remote = [{"activityId": 1, "duration": 100}, {"activityId": 2, "duration": 200}]
    local = {
        "1": {"activityId": 1, "duration": 100, "distanceMeters": 1000},
        "3": {"activityId": 3, "duration": 300},
    }
    out = compare_online_garmin(remote, local)
    assert out["only_remote"] == ["2"]
    assert out["only_local"] == ["3"]
    assert out["field_mismatch"] == []
    assert out["unverifiable_fields"] == ["distanceMeters"]

    out2 = compare_online_garmin(
        [{"activityId": 1, "duration": 100}],
        {"1": {"activityId": 1, "duration": 999}},
    )
    assert out2["field_mismatch"] == [{"activity_id": "1", "fields": ["duration"]}]


def test_summarize_and_exit_code() -> None:
    results = [
        CheckResult("e", "1", STATE_OK),
        CheckResult("e", "2", STATE_MISMATCH),
        CheckResult("e", "3", STATE_AMBIGUOUS),
        CheckResult("e", "4", STATE_MISSING_REMOTE),
    ]
    assert summarize(results) == {
        STATE_OK: 1,
        STATE_MISMATCH: 1,
        STATE_MISSING_LOCAL: 0,
        STATE_MISSING_REMOTE: 1,
        STATE_AMBIGUOUS: 1,
    }
    assert exit_code([CheckResult("e", "1", STATE_AMBIGUOUS)]) == 0
    assert exit_code([CheckResult("e", "1", STATE_MISMATCH)]) == 1
    assert exit_code([CheckResult("e", "1", STATE_OK)], online_failed=True) == 1
    assert exit_code([CheckResult("e", "1", STATE_OK)], online_diff=3) == 1
    assert exit_code([CheckResult("e", "1", STATE_OK)], online_diff=3, needs_repair=True) == 3
    assert exit_code([CheckResult("e", "1", STATE_OK)], online_diff=0) == 0
    assert frozenset({STATE_MISMATCH, STATE_MISSING_LOCAL, STATE_MISSING_REMOTE}) == FAIL_STATES


def test_code_fingerprint_covers_two_algorithms() -> None:
    fp = code_fingerprint()
    assert set(fp) == {"standardize", "build_records"}
    assert all(len(v) == 16 for v in fp.values())
    assert fp == code_fingerprint()


def test_rehydrate_record_row_and_build_records() -> None:
    row = {"timestamp": "2025-07-04T11:52:37.000Z", "heart_rate": 115}
    out = rehydrate_record_row(row)
    assert isinstance(out["timestamp"], dt.datetime)
    want = dt.datetime(2025, 7, 4, 11, 52, 37, tzinfo=dt.UTC)
    assert out["timestamp"].timestamp() == want.timestamp()

    dt_row = {"timestamp": dt.datetime(2025, 7, 4, 11, 52, 37)}
    assert rehydrate_record_row(dt_row) is dt_row
    assert rehydrate_record_row({"timestamp": "not-a-date"})["timestamp"] == "not-a-date"
    assert rehydrate_record_row({}) == {}

    points = _build_records([
        rehydrate_record_row({
            "timestamp": "2025-07-04T11:52:37.000Z",
            "heart_rate": 115,
            "enhanced_speed": 2.5,
            "power": 180,
            "cadence": 84,
            "enhanced_altitude": 12.0,
            "distance": 100.0,
        }),
        rehydrate_record_row({"heart_rate": 116}),
    ])
    assert len(points) == 1
    p = points[0]
    assert (p.seq, p.hr, p.speed, p.power, p.cadence, p.altitude, p.distance) == (
        0, 115, 2.5, 180.0, 84.0, 12.0, 100.0
    )
