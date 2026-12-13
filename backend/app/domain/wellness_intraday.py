"""全天逐分钟/3分钟压力与身体电量纯解析（无网络/写盘 IO）。"""

from __future__ import annotations

import datetime as dt
import io
import zipfile
from typing import Any

from garmin_fit_sdk import Decoder, Stream

MIN_COMPLETE_1MIN_POINTS = 1200
MIN_COMPLETE_3MIN_POINTS = 400


def _ts_utc_iso(ts_ms: int) -> str:
    return dt.datetime.fromtimestamp(ts_ms / 1000.0, tz=dt.UTC).isoformat()


def _is_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _normalize_stress(val: Any) -> int | None:
    return int(val) if _is_num(val) else None


def _normalize_bb(val: Any) -> int | None:
    if not _is_num(val):
        return None
    iv = int(val)
    return iv if 0 <= iv <= 100 else None


def _summarize_points(
    points: list[dict[str, Any]], *, date_str: str | None, granularity: str, source: str
) -> dict[str, Any]:
    valid_stress = [p["s"] for p in points if isinstance(p.get("s"), int) and p["s"] >= 0]
    valid_bb = [p["bb"] for p in points if isinstance(p.get("bb"), int)]
    summary: dict[str, Any] = {
        "date": date_str,
        "granularity": granularity,
        "source": source,
        "total_points": len(points),
        "valid_stress_points": len(valid_stress),
        "valid_bb_points": len(valid_bb),
        "stress_avg": round(sum(valid_stress) / len(valid_stress), 1) if valid_stress else None,
        "stress_max": max(valid_stress) if valid_stress else None,
        "bb_max": max(valid_bb) if valid_bb else None,
        "bb_min": min(valid_bb) if valid_bb else None,
        "points": points,
    }
    summary["completeness"] = assess_day_completeness(summary)
    return summary


def assess_day_completeness(day_data: dict[str, Any]) -> str:
    """判定单日日内序列完整度：``complete`` / ``partial`` / ``empty``。"""
    total = int(day_data.get("total_points") or len(day_data.get("points") or []))
    if total <= 0:
        return "empty"
    is_1m = day_data.get("granularity") == "1min"
    threshold = MIN_COMPLETE_1MIN_POINTS if is_1m else MIN_COMPLETE_3MIN_POINTS
    return "complete" if total >= threshold else "partial"


def parse_wellness_zip(zip_bytes: bytes, *, date_str: str | None = None) -> dict[str, Any]:
    """从 Garmin ``health_snapshot/<date>.zip`` 提取 1 分钟粒度压力与身体电量。"""
    merged: dict[int, dict[str, Any]] = {}
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        for name in sorted(zf.namelist()):
            upper = name.upper()
            if not upper.endswith(".FIT") or "WELLNESS" not in upper:
                continue
            if not (fit_bytes := zf.read(name)):
                continue
            msgs, _ = Decoder(Stream.from_byte_array(fit_bytes)).read()
            for row in msgs.get("stress_level_mesgs") or []:
                ts_val = row.get("stress_level_time")
                if not isinstance(ts_val, dt.datetime):
                    continue
                ts_utc = ts_val if ts_val.tzinfo else ts_val.replace(tzinfo=dt.UTC)
                ts_ms = int(round(ts_utc.timestamp() * 1000))
                stress = _normalize_stress(row.get("stress_level_value"))
                bb = _normalize_bb(row.get(3))
                if (prev := merged.get(ts_ms)) is None:
                    merged[ts_ms] = {
                        "t": ts_ms, "ts_utc": _ts_utc_iso(ts_ms), "s": stress, "bb": bb
                    }
                else:
                    if stress is not None and (prev["s"] is None or (prev["s"] < 0 <= stress)):
                        prev["s"] = stress
                    if prev["bb"] is None and bb is not None:
                        prev["bb"] = bb
    points = [merged[k] for k in sorted(merged)]
    return _summarize_points(
        points, date_str=date_str, granularity="1min", source="health_snapshot_wellness_fit"
    )


def parse_stress_json_3min(
    payload: dict[str, Any] | None, *, date_str: str | None = None
) -> dict[str, Any]:
    """从 Garmin ``stress/<date>.json`` 解析 3 分钟粒度压力与身体电量（兜底）。"""
    if not isinstance(payload, dict):
        return _summarize_points(
            [], date_str=date_str, granularity="3min", source="garmin_stress_json"
        )

    merged: dict[int, dict[str, Any]] = {}
    for item in payload.get("stressValuesArray") or []:
        if isinstance(item, list) and len(item) >= 2 and _is_num(item[0]):
            ts_ms = int(item[0])
            merged[ts_ms] = {
                "t": ts_ms,
                "ts_utc": _ts_utc_iso(ts_ms),
                "s": _normalize_stress(item[1]),
                "bb": None,
            }
    for item in payload.get("bodyBatteryValuesArray") or []:
        if isinstance(item, list) and len(item) >= 3 and _is_num(item[0]):
            ts_ms = int(item[0])
            entry = merged.setdefault(
                ts_ms, {"t": ts_ms, "ts_utc": _ts_utc_iso(ts_ms), "s": None, "bb": None}
            )
            if (bb := _normalize_bb(item[2])) is not None:
                entry["bb"] = bb
    points = [merged[k] for k in sorted(merged)]
    return _summarize_points(
        points,
        date_str=date_str or payload.get("calendarDate"),
        granularity="3min",
        source="garmin_stress_json",
    )
