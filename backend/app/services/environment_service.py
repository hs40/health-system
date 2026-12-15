"""环境服务：和风天气实时/逐日预报归一化、落库与常用训练区域管理。"""

from __future__ import annotations

import datetime as dt

from sqlmodel import Session, select

from app.adapters.weather import WeatherAdapter, WeatherResult
from app.config import Settings
from app.db.models import EnvironmentDailyRow
from app.domain.dates import local_today
from app.schemas.domain import EnvironmentDaily
from app.storage.environment_store import get_environment, upsert_environment

_LOCATIONS_OVERRIDE: list[str] = []


def get_environment_cached(
    session: Session, day: dt.date, location: str | None = None
) -> EnvironmentDaily | None:
    """读已落库的环境数据（不发起网络请求）。"""
    location_id = ""
    if location:
        row = session.exec(
            select(EnvironmentDailyRow).where(
                EnvironmentDailyRow.date == day, EnvironmentDailyRow.location_name == location
            )
        ).first()
        location_id = row.location_id if row else ""
    return get_environment(session, day, location_id)


def set_locations(_session: Session, locations: list[str]) -> None:
    _LOCATIONS_OVERRIDE[:] = [x for x in locations if x and x.strip()]


def _unavailable(
    day: dt.date, *, location_id: str, location_name: str,
    lat: float | None = None, lon: float | None = None,
) -> EnvironmentDaily:
    return EnvironmentDaily(
        date=day, location_id=location_id, location_name=location_name,
        lat=lat, lon=lon, available=False, source="qweather", fetched_at=dt.datetime.now(),
    )


def fetch_environment(
    session: Session, day: dt.date, settings: Settings, *, location: str | None = None
) -> EnvironmentDaily:
    """拉取指定日期环境数据并落库（今天优先实时，否则逐日预报；失败不编造）。"""
    adapter = WeatherAdapter(settings)
    loc = adapter.resolve_training_location(location)
    if loc is None:
        env = _unavailable(
            day, location_id="", location_name=location or settings.qweather_location
        )
        upsert_environment(session, env)
        return env
    if day == local_today(settings):
        # 当日严禁调用或回退到 adapter.daily() 未来预报，仅按计划生成当刻实时实况判断
        result = adapter.current(loc.lat, loc.lon)
    else:
        result = _pick_daily(adapter.daily(loc.lat, loc.lon, days=10), day)
    env = (
        _normalize(day, loc, result.data, result.available)
        if result is not None and result.available
        else _unavailable(
            day, location_id=loc.location_id, location_name=loc.name, lat=loc.lat, lon=loc.lon
        )
    )
    upsert_environment(session, env)
    return env


def _pick_daily(daily_result: WeatherResult, day: dt.date) -> WeatherResult:
    if not daily_result.available:
        return daily_result
    for item in daily_result.data.get("days") or daily_result.data.get("daily") or []:
        if _daily_date(item) == day:
            return WeatherResult(available=True, data={"day": item})
    return WeatherResult(available=False, error=f"预报中无 {day.isoformat()} 数据")


def _daily_date(item: dict) -> dt.date | None:
    if not (raw := item.get("forecastStartTime") or item.get("fxDate")):
        return None
    text = str(raw)
    try:
        if "T" in text:
            parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
            return (parsed + dt.timedelta(hours=8)).date()
        return dt.date.fromisoformat(text[:10])
    except ValueError:
        return None


def _normalize(day: dt.date, loc, data: dict, available: bool) -> EnvironmentDaily:
    raw = data.get("day") or data.get("now") or data
    daytime = raw.get("daytime") or {}
    text = _first_text(
        daytime.get("condition"), raw.get("condition"), raw, keys=("text", "textDay")
    )
    temp = _first_num(
        raw.get("temperatureMax"), raw.get("temperature"),
        raw.get("temperatureAvg"), raw.get("temp"),
    )
    raw_prec = raw.get("precipitation")
    precip = _first_num(
        (daytime.get("precipitation") or {}).get("amount"),
        raw_prec.get("amount") if isinstance(raw_prec, dict) else None,
        raw.get("precip"),
    )
    prec_obj = daytime.get("precipitation") or raw_prec
    ptype = str(prec_obj.get("type") or "") if isinstance(prec_obj, dict) else ""
    wind = raw.get("wind") or daytime.get("wind") or {}
    wind_scale = wind.get("scale") if isinstance(wind, dict) else None
    if wind_scale is None:
        wind_scale = raw.get("windScale") or raw.get("windScaleDay")
    return EnvironmentDaily(
        date=day, location_id=loc.location_id, location_name=loc.name, lat=loc.lat, lon=loc.lon,
        available=available, temp_c=temp, humidity=_first_humidity(raw, daytime), precip_mm=precip,
        weather_text=text, is_rain=(ptype == "rain" or "雨" in text),
        is_snow=(ptype == "snow" or "雪" in text),
        wind_scale=str(wind_scale) if wind_scale not in (None, "") else None,
        source="qweather", fetched_at=dt.datetime.now(),
    )


def _first_text(*candidates, keys: tuple[str, ...] = ("text",)) -> str:
    for cand in candidates:
        if isinstance(cand, dict):
            for k in keys:
                if v := cand.get(k):
                    return str(v)
        elif isinstance(cand, str) and cand:
            return cand
    return ""


def _first_num(*candidates) -> float | None:
    for cand in candidates:
        if (num := _to_float(cand.get("value") if isinstance(cand, dict) else cand)) is not None:
            return num
    return None


def _first_humidity(raw: dict, daytime: dict) -> float | None:
    for obj in (raw, daytime):
        if isinstance(obj, dict) and (v := obj.get("humidity")) is not None:
            num = _to_float(v)
            return None if num is None else (round(num * 100, 1) if num <= 1.0 else num)
    return None


def _to_float(v) -> float | None:
    try:
        return float(v) if v is not None and v != "" else None
    except (TypeError, ValueError):
        return None


def list_locations(session: Session, settings: Settings | None = None) -> list[str]:
    if _LOCATIONS_OVERRIDE:
        return list(_LOCATIONS_OVERRIDE)
    names = [settings.qweather_location] if settings and settings.qweather_location else []
    for r in session.exec(select(EnvironmentDailyRow.location_name).distinct()).all():
        if r and r not in names:
            names.append(r)
    return names
