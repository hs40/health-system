"""活动原始数据读取（raw/garmin/activities/*.json 与 fit_jsonl/*.jsonl.gz）。"""

from __future__ import annotations

import datetime as dt
import gzip
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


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


__all__ = [
    "ActivityRef",
    "FitMessages",
    "load_activities",
    "load_fit_messages",
    "load_laps",
    "load_sets",
]
