"""环境数据读写（按 (date, location_id) upsert，查询优先可用且最新记录）。"""

from __future__ import annotations

import datetime as dt

from sqlmodel import Session, select

from app.db.models import EnvironmentDailyRow
from app.schemas.domain import EnvironmentDaily
from app.storage._common import upsert_by_key

_ENV_FIELDS = (
    "location_name", "lat", "lon", "available", "temp_c", "humidity",
    "precip_mm", "weather_text", "is_rain", "is_snow", "wind_scale", "source",
)


def upsert_environment(session: Session, env: EnvironmentDaily) -> None:
    """按 (date, location_id) 写入或更新环境数据。"""
    data = {f: getattr(env, f) for f in _ENV_FIELDS}
    data["fetched_at"] = env.fetched_at or dt.datetime.now()
    upsert_by_key(
        session, EnvironmentDailyRow, {"date": env.date, "location_id": env.location_id}, data
    )


def get_environment(
    session: Session, day: dt.date, location_id: str = ""
) -> EnvironmentDaily | None:
    """取指定日期的环境数据（``location_id`` 为空时优先可用且最新抓取记录）。"""
    stmt = select(EnvironmentDailyRow).where(EnvironmentDailyRow.date == day)
    if location_id:
        stmt = stmt.where(EnvironmentDailyRow.location_id == location_id)
    stmt = stmt.order_by(
        EnvironmentDailyRow.available.desc(),  # type: ignore[attr-defined]
        EnvironmentDailyRow.fetched_at.desc(),  # type: ignore[attr-defined]
    )
    row = session.exec(stmt).first()
    if row is None:
        return None
    return EnvironmentDaily(
        date=row.date,
        location_id=row.location_id,
        **{f: getattr(row, f) for f in _ENV_FIELDS},
        fetched_at=row.fetched_at,
    )
