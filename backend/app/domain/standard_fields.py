"""标准层 ``standard_daily`` 字段唯一注册表（API 与校验均从此派生）。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class StandardField:
    garmin_key: str
    db_field: str


STANDARD_FIELDS: tuple[StandardField, ...] = (
    StandardField("restingHeartRate", "resting_heart_rate"),
    StandardField("minHeartRate", "min_heart_rate"),
    StandardField("maxHeartRate", "max_heart_rate"),
    StandardField("sleepDurationSec", "sleep_duration_sec"),
    StandardField("sleepStartTs", "sleep_start_ts"),
    StandardField("sleepEndTs", "sleep_end_ts"),
    StandardField("hrvLastNightAvg", "hrv_last_night_avg"),
    StandardField("hrvLowUpper", "hrv_low_upper"),
    StandardField("hrvBalancedLow", "hrv_balanced_low"),
    StandardField("hrvBalancedHigh", "hrv_balanced_high"),
    StandardField("hrvWeeklyAvg", "hrv_weekly_avg"),
    StandardField("hrvStatus", "hrv_status"),
    StandardField("bodyBatteryWake", "body_battery_wake"),
    StandardField("bodyBatteryMorning", "body_battery_morning"),
    StandardField("sleepScore", "sleep_score"),
    StandardField("weightKg", "weight_kg"),
    StandardField("steps", "steps"),
    StandardField("activeCalories", "active_calories"),
    StandardField("intensityModerateMin", "intensity_moderate_min"),
    StandardField("intensityVigorousMin", "intensity_vigorous_min"),
    StandardField("spo2Avg", "spo2_avg"),
    StandardField("respirationAvg", "respiration_avg"),
)

GARMIN_TO_DB: dict[str, str] = {f.garmin_key: f.db_field for f in STANDARD_FIELDS}
DB_FIELDS: tuple[str, ...] = tuple(f.db_field for f in STANDARD_FIELDS)
