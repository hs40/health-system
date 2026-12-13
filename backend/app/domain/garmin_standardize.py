"""Garmin 原始日数据 → ``StandardDaily`` 纯映射（无 IO）。"""

from __future__ import annotations

import datetime as dt
from typing import Any

from app.schemas.domain import RawDailyRef, StandardDaily


def _int(v: Any) -> int | None:
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _float(v: Any) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _dict(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


def _grams_to_kg(v: Any) -> float | None:
    f = _float(v)
    return round(f / 1000.0, 1) if f is not None else None


def _epoch_ms_to_local(v: Any) -> dt.datetime | None:
    ms = _int(v)
    if ms is None:
        return None
    # Garmin sleepStartTimestampLocal 名义为本地时间戳，按 UTC 还原墙钟时间
    return dt.datetime.fromtimestamp(ms / 1000.0, tz=dt.UTC).replace(tzinfo=None)


def _first(v: Any) -> Any:
    if isinstance(v, list) and v:
        return v[0].get("value") if isinstance(v[0], dict) else v[0]
    return None


def standardize_day(
    day: dt.date,
    *,
    summary: dict[str, Any] | None = None,
    sleep: dict[str, Any] | None = None,
    hrv: dict[str, Any] | None = None,
    spo2: dict[str, Any] | None = None,
    resp: dict[str, Any] | None = None,
    weight_raw: dict[str, Any] | None = None,
    source_refs: list[RawDailyRef] | None = None,
) -> StandardDaily:
    """把 Garmin 原始日快照 dict 归一化为 ``StandardDaily``。"""
    s, sl, hv, sp, rp, wt = (
        _dict(summary), _dict(sleep), _dict(hrv), _dict(spo2), _dict(resp), _dict(weight_raw)
    )
    dto = _dict(sl.get("dailySleepDTO"))
    hrv_summary = _dict(hv.get("hrvSummary"))
    hrv_base = _dict(hrv_summary.get("baseline"))

    return StandardDaily(
        date=day,
        resting_heart_rate=_int(s.get("restingHeartRate")),
        min_heart_rate=_int(s.get("minHeartRate")),
        max_heart_rate=_int(s.get("maxHeartRate")),
        sleep_duration_sec=_int(dto.get("sleepTimeSeconds")),
        sleep_start_ts=_epoch_ms_to_local(dto.get("sleepStartTimestampLocal")),
        sleep_end_ts=_epoch_ms_to_local(dto.get("sleepEndTimestampLocal")),
        hrv_last_night_avg=_float(hrv_summary.get("lastNightAvg")),
        hrv_low_upper=_float(hrv_base.get("lowUpper")),
        hrv_balanced_low=_float(hrv_base.get("balancedLow")),
        hrv_balanced_high=_float(hrv_base.get("balancedUpper")),
        hrv_weekly_avg=_float(hrv_summary.get("weeklyAvg")),
        hrv_status=(hrv_summary.get("status") or None),
        body_battery_wake=_int(s.get("bodyBatteryMostRecentValue")),
        body_battery_morning=_int(s.get("bodyBatteryAtWakeTime")),
        sleep_score=_int(_dict(_dict(dto.get("sleepScores")).get("overall")).get("value")),
        weight_kg=_grams_to_kg(wt.get("weight") or s.get("weight")),
        steps=_int(s.get("totalSteps")),
        active_calories=_int(s.get("activeKilocalories")),
        intensity_moderate_min=_int(s.get("moderateIntensityMinutes")),
        intensity_vigorous_min=_int(s.get("vigorousIntensityMinutes")),
        spo2_avg=_float(sp.get("averageSpO2") or _first(sp.get("spO2Values"))),
        respiration_avg=_float(
            s.get("avgWakingRespirationValue") or rp.get("avgRespirationRate")
        ),
        source_refs=list(source_refs or []),
    )
