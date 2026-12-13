"""标准化层读写（``StandardDaily`` ↔ ``standard_daily`` 表映射）。"""

from __future__ import annotations

import datetime as dt

from sqlmodel import Session

from app.db.models import StandardDailyRow
from app.schemas.domain import RawDailyRef, StandardDaily
from app.storage._common import get_by_key, list_date_range, upsert_by_key

_FIELDS = (
    "resting_heart_rate", "min_heart_rate", "max_heart_rate",
    "sleep_duration_sec", "sleep_start_ts", "sleep_end_ts",
    "hrv_last_night_avg", "hrv_low_upper", "hrv_balanced_low", "hrv_balanced_high",
    "hrv_weekly_avg", "hrv_status",
    "body_battery_wake", "sleep_score", "body_battery_morning",
    "weight_kg", "steps", "active_calories",
    "intensity_moderate_min", "intensity_vigorous_min", "spo2_avg", "respiration_avg",
)


def _refs_payload(sd: StandardDaily) -> dict:
    return {"refs": [r.model_dump(mode="json") for r in sd.source_refs]}


def to_row(sd: StandardDaily) -> StandardDailyRow:
    return StandardDailyRow(
        date=sd.date, **{f: getattr(sd, f) for f in _FIELDS}, source_refs=_refs_payload(sd)
    )


def from_row(row: StandardDailyRow) -> StandardDaily:
    refs = (row.source_refs or {}).get("refs") or []
    return StandardDaily(
        date=row.date,
        **{f: getattr(row, f) for f in _FIELDS},
        source_refs=[RawDailyRef(**r) for r in refs],
    )


def upsert_standard(session: Session, sd: StandardDaily) -> None:
    """按日期 upsert（标准化层可重建，允许覆盖）。"""
    values = {f: getattr(sd, f) for f in _FIELDS}
    values["source_refs"] = _refs_payload(sd)
    upsert_by_key(session, StandardDailyRow, {"date": sd.date}, values)


def get_standard(session: Session, day: dt.date) -> StandardDaily | None:
    row = get_by_key(session, StandardDailyRow, date=day)
    return from_row(row) if row else None


def load_standard_range(session: Session, start: dt.date, end: dt.date) -> list[StandardDaily]:
    """加载 [start, end] 闭区间的标准化日数据（升序）。"""
    return [from_row(r) for r in list_date_range(session, StandardDailyRow, start, end)]
