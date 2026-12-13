"""活动原始数据读取（raw/garmin/activities/*.json 与 fit_jsonl/*.jsonl.gz）。"""

from __future__ import annotations

import datetime as dt
import gzip
import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from typing import Any, Literal


@dataclass(frozen=True, slots=True)
class ActivityRef:
    """一条 Garmin 活动的只读视图。"""

    activity_id: str
    activity_type: str
    name: str
    start_local: dt.datetime | None
    start_utc: dt.datetime | None
    duration_sec: int
    payload: dict

    @property
    def local_date(self) -> dt.date | None:
        return self.start_local.date() if self.start_local else None

    @property
    def avg_hr(self) -> float | None:
        v = self.payload.get("averageHR")
        return float(v) if isinstance(v, (int, float)) and v > 0 else None


@dataclass(frozen=True, slots=True)
class FitMessages:
    """FIT jsonl 读取结果（``source`` 区分 ``present`` 与文件缺失 ``missing``）。"""

    by_type: dict[str, list[dict[str, Any]]]
    source: str  # present | missing


@dataclass(frozen=True, slots=True)
class ActivityEnvironment:
    """单次活动实测环境（来自 Garmin activity_weather / FIT / 活动摘要，绝不调用和风预报）。"""

    temp_c: float | None = None
    humidity_pct: float | None = None
    wind_mps: float | None = None
    altitude_m: float | None = None
    wbgt_c: float | None = None
    temp_source: str | None = None
    altitude_source: str | None = None


def _parse_dt(value: object) -> dt.datetime | None:
    if not value:
        return None
    try:
        return dt.datetime.strptime(str(value).strip().replace("T", " ")[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _duration_sec(payload: dict) -> int:
    for key in ("durationSeconds", "duration", "movingDuration", "elapsedDuration"):
        v = payload.get(key)
        if isinstance(v, (int, float)) and v > 0:
            return int(v)
    return 0


def load_activities(raw_root: Path) -> dict[str, ActivityRef]:
    """铺平 ``activities/*.json`` → ``{activity_id: ActivityRef}``（容忍脏数据）。"""
    root = Path(raw_root) / "activities"
    out: dict[str, ActivityRef] = {}
    if not root.exists():
        return out
    for path in sorted(root.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            continue
        for item in data if isinstance(data, list) else [data]:
            if not isinstance(item, dict) or item.get("activityId") is None:
                continue
            aid = str(item["activityId"])
            out[aid] = ActivityRef(
                activity_id=aid,
                activity_type=str((item.get("activityType") or {}).get("typeKey") or ""),
                name=str(item.get("activityName") or ""),
                start_local=_parse_dt(item.get("startTimeLocal")),
                start_utc=_parse_dt(item.get("startTimeGMT")),
                duration_sec=_duration_sec(item),
                payload=item,
            )
    return out


def load_fit_messages(
    raw_root: Path, activity_id: str, types: set[str] | None = None
) -> FitMessages:
    """一次解压 FIT jsonl 并按消息类型分组（容忍坏行；缺文件返回 ``source="missing"``）。"""
    path = Path(raw_root) / "fit_jsonl" / f"{activity_id}.jsonl.gz"
    out: dict[str, list[dict[str, Any]]] = {}
    if not path.exists():
        return FitMessages(by_type=out, source="missing")
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            for line in f:
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                m = obj.get("m")
                if not isinstance(m, str) or (types is not None and m not in types):
                    continue
                d = obj.get("d")
                if isinstance(d, dict):
                    out.setdefault(m, []).append(d)
    except (OSError, EOFError):
        pass
    return FitMessages(by_type=out, source="present")


def load_sets(raw_root: Path, activity_id: str) -> list[dict[str, Any]]:
    """FIT jsonl 中的 ``set`` 消息（力量动作明细）。"""
    return load_fit_messages(raw_root, activity_id, {"set"}).by_type.get("set", [])


def load_laps(raw_root: Path, activity_id: str) -> list[dict[str, Any]]:
    """FIT jsonl 中的 ``lap`` 消息（分段计时长与平均心率）。"""
    return load_fit_messages(raw_root, activity_id, {"lap"}).by_type.get("lap", [])


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    val = float(v)
    return val if -1000.0 < val < 100000.0 else None


def _parse_temp_c(
    payload: dict[str, Any], unit_hint: Literal["auto", "F", "C"] = "auto"
) -> float | None:
    raw = _num(payload.get("temp"))
    if raw is None:
        raw = _num(payload.get("temperature"))
    if raw is None:
        return None
    if unit_hint == "C":
        return round(raw, 2)
    if unit_hint == "F":
        return round((raw - 32.0) * 5.0 / 9.0, 2)
    unit_val = str(
        payload.get("tempUnit") or payload.get("temperatureUnit") or payload.get("unit") or ""
    ).strip().upper()
    if unit_val in {"C", "CELSIUS", "METRIC"}:
        return round(raw, 2)
    if unit_val in {"F", "FAHRENHEIT", "STATUTE", "IMPERIAL"}:
        return round((raw - 32.0) * 5.0 / 9.0, 2)
    # Garmin Connect /activity-service/activity/{id}/weather 默认返回华氏度
    return round((raw - 32.0) * 5.0 / 9.0, 2)


def _parse_wind_mps(payload: dict[str, Any]) -> float | None:
    raw = _num(payload.get("windSpeed"))
    if raw is None or raw < 0:
        return None
    unit_val = str(payload.get("windSpeedUnit") or payload.get("windUnit") or "").strip().lower()
    if unit_val in {"m/s", "mps"}:
        return round(raw, 2)
    if unit_val in {"km/h", "kmh", "kph"}:
        return round(raw / 3.6, 2)
    # Garmin Connect /weather 默认 mph
    return round(raw * 0.44704, 2)


def _estimate_wbgt_c(temp_c: float | None, humidity_pct: float | None) -> float | None:
    """Stull (2011) 湿球温度近似阴影/标准 WBGT（0.7 * Tw + 0.3 * Ta）。"""
    if temp_c is None or humidity_pct is None:
        return None
    rh = max(5.0, min(100.0, float(humidity_pct)))
    ta = float(temp_c)
    import math

    tw = (
        ta * math.atan(0.151977 * math.sqrt(rh + 8.313659))
        + math.atan(ta + rh)
        - math.atan(rh - 1.676331)
        + 0.00391838 * (rh**1.5) * math.atan(0.023101 * rh)
        - 4.686035
    )
    return round(0.7 * tw + 0.3 * ta, 2)


def _load_activity_weather_json(raw_root: Path, activity_id: str) -> dict[str, Any] | None:
    path = Path(raw_root) / "activity_weather" / f"{activity_id}.json"
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return None
    return data if isinstance(data, dict) else None


def load_activity_environment(
    raw_root: Path,
    activity_id: str,
    *,
    activity_payload: dict[str, Any] | None = None,
    record_altitudes: Sequence[float | None] | None = None,
    weather_temp_unit: Literal["auto", "F", "C"] = "auto",
) -> ActivityEnvironment:
    """从 Garmin 活动天气归档 / FIT jsonl / 活动摘要提取训练中实测环境。

    温度优先级：``activity_weather/{id}.json`` > ``fit_jsonl weather_conditions``
    > ``activities/*.json`` 摘要 > ``fit_jsonl session/record``（标记 ``watch_thermistor``）。
    海拔优先级：``garmin_activity_record.altitude`` 中位数 > ``fit_jsonl record`` 中位数
    > ``session.enhanced_avg_altitude`` > ``session.avg_altitude`` > ``activities.avgElevation``。
    """
    fit_needed = {"weather_conditions", "session", "record"}
    fit = load_fit_messages(raw_root, activity_id, fit_needed)
    by_type = fit.by_type
    sessions = by_type.get("session", [])
    sess = sessions[0] if sessions else {}
    records = by_type.get("record", [])

    # 1) 海拔提取
    alt_m: float | None = None
    alt_src: str | None = None
    rec_alts = [float(a) for a in (record_altitudes or ()) if _num(a) is not None]
    if rec_alts:
        alt_m, alt_src = round(float(median(rec_alts)), 1), "garmin_activity_record"
    else:
        fit_alts = [
            v
            for r in records
            if (v := _num(r.get("enhanced_altitude"))) is not None
            or (v := _num(r.get("altitude"))) is not None
        ]
        if fit_alts:
            alt_m, alt_src = round(float(median(fit_alts)), 1), "fit_record"
        elif (
            (v := _num(sess.get("enhanced_avg_altitude"))) is not None
            or (v := _num(sess.get("avg_altitude"))) is not None
        ):
            alt_m, alt_src = round(v, 1), "fit_session"
        elif activity_payload and (v := _num(activity_payload.get("avgElevation"))) is not None:
            alt_m, alt_src = round(v, 1), "activity_summary"

    # 2) 温度 / 湿度 / 风速提取
    temp_c: float | None = None
    hum_pct: float | None = None
    wind_mps: float | None = None
    temp_src: str | None = None

    wx_json = _load_activity_weather_json(raw_root, activity_id)
    if wx_json:
        t_val = _parse_temp_c(wx_json, unit_hint=weather_temp_unit)
        h_val = _num(wx_json.get("relativeHumidity"))
        w_val = _parse_wind_mps(wx_json)
        if t_val is not None or h_val is not None or w_val is not None:
            temp_c, hum_pct, wind_mps = t_val, h_val, w_val
            if t_val is not None:
                temp_src = "garmin_activity_weather"

    if temp_c is None and (fit_wx := by_type.get("weather_conditions")):
        w0 = fit_wx[0]
        t_val = _num(w0.get("temperature"))
        h_val = _num(w0.get("relative_humidity"))
        w_val = _num(w0.get("wind_speed"))
        if t_val is not None:
            temp_c = round(t_val, 2)
            temp_src = "fit_weather_conditions"
        if hum_pct is None and h_val is not None:
            hum_pct = round(h_val, 1)
        if wind_mps is None and w_val is not None:
            wind_mps = round(w_val, 2)

    if temp_c is None and activity_payload:
        for k in ("avgTemperature", "averageTemperature", "temperature", "minTemperature"):
            if (t_val := _num(activity_payload.get(k))) is not None:
                temp_c = round(t_val, 2)
                temp_src = "activity_summary"
                break

    if temp_c is None:
        if (t_val := _num(sess.get("avg_temperature"))) is not None:
            temp_c = round(t_val, 2)
            temp_src = "watch_thermistor"
        else:
            rec_temps = [v for r in records if (v := _num(r.get("temperature"))) is not None]
            if rec_temps:
                temp_c = round(float(median(rec_temps)), 2)
                temp_src = "watch_thermistor"

    return ActivityEnvironment(
        temp_c=temp_c,
        humidity_pct=round(hum_pct, 1) if hum_pct is not None else None,
        wind_mps=wind_mps,
        altitude_m=alt_m,
        wbgt_c=_estimate_wbgt_c(temp_c, hum_pct),
        temp_source=temp_src,
        altitude_source=alt_src,
    )


__all__ = [
    "ActivityEnvironment",
    "ActivityRef",
    "FitMessages",
    "load_activities",
    "load_activity_environment",
    "load_fit_messages",
    "load_laps",
    "load_sets",
]
