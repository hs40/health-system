"""FIT 解析引擎：官方 ``garmin-fit-sdk`` 主解析 + ``fitdecode`` 交叉校验 + jsonl.gz 归档。

换算公式按 FIT 规范：``actual = raw / scale - offset``（仅用于 overlay 定义的私有字段）。
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import fitdecode
from garmin_fit_sdk import Decoder, Stream

REL_TOL = 1e-6
OVERLAY_PATH = Path(__file__).with_name("_profile_overlay.json")


def _load_overlay() -> tuple[dict[int, dict[str, dict]], dict[str, int]]:
    raw: dict[str, Any] = json.loads(OVERLAY_PATH.read_text(encoding="utf-8"))
    by_num: dict[int, dict[str, dict]] = {}
    name_to_num: dict[str, int] = {}
    for num_str, mesg in raw.items():
        num = int(num_str)
        by_num[num] = mesg["fields"]
        if mesg.get("name"):
            name_to_num[mesg["name"]] = num
    return by_num, name_to_num


_FIELDS_BY_MESG, _NUM_BY_NAME = _load_overlay()


class FitParseError(RuntimeError):
    """FIT 文件无法解析（头不合法、解码异常、空文件）。"""


class FitCrossCheckError(RuntimeError):
    """双解码器结果不一致，阻断入库。"""

    def __init__(self, message: str, detail: dict[str, Any]) -> None:
        super().__init__(message)
        self.detail = detail


@dataclass(slots=True)
class RecordPoint:
    """逐秒表的一行（7 通道）。"""

    seq: int
    t: int  # UTC epoch 秒
    hr: int | None = None
    speed: float | None = None
    power: float | None = None
    cadence: float | None = None
    altitude: float | None = None
    distance: float | None = None


@dataclass(slots=True)
class ParsedFit:
    activity_id: str
    file_sha256: str
    file_bytes: int
    records: list[RecordPoint] = field(default_factory=list)
    laps: list[dict[str, Any]] = field(default_factory=list)
    sets: list[dict[str, Any]] = field(default_factory=list)
    zones: list[dict[str, Any]] = field(default_factory=list)
    splits: list[dict[str, Any]] = field(default_factory=list)
    messages: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def record_count(self) -> int:
        return len(self.records)


def _mesg_name(key: str) -> tuple[str, int | None]:
    if key.isdigit():
        return f"private_{key}", int(key)
    name = key.removesuffix("_mesgs")
    return name, _NUM_BY_NAME.get(name)


def _resolve_field(mesg_num: int | None, field_key: str) -> tuple[str, dict[str, Any] | None]:
    if not field_key.isdigit():
        return field_key, None
    defn = _FIELDS_BY_MESG.get(mesg_num, {}).get(field_key) if mesg_num is not None else None
    if defn and defn.get("field"):
        return str(defn["field"]), defn
    return f"private_{field_key}", None


def _apply_scale(value: Any, defn: dict[str, Any] | None) -> Any:
    if defn is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    scale = defn.get("scale")
    if not scale:
        return value
    return value / float(scale) - float(defn.get("offset") or 0)


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=UTC)).astimezone(UTC).isoformat()
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (bytes, bytearray)):
        return value.hex()
    return value


def _epoch(value: Any) -> int | None:
    if not isinstance(value, datetime):
        return None
    return int((value if value.tzinfo else value.replace(tzinfo=UTC)).timestamp())


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _decode(data: bytes, name: str) -> tuple[dict[str, Any], int]:
    if len(data) < 14:
        raise FitParseError(f"{name}: 文件过短（{len(data)} 字节）")
    if data[8:12] != b".FIT":
        raise FitParseError(f"{name}: FIT 头不合法（{data[8:12]!r}）")
    msgs, errs = Decoder(Stream.from_byte_array(bytearray(data))).read()
    if not msgs:
        raise FitParseError(f"{name}: 解析出 0 条消息")
    return msgs, len(errs)


def _build_records(rows: list[dict[str, Any]]) -> list[RecordPoint]:
    """record 消息 → 7 通道逐秒行（合并 ``cadence`` 与 ``fractional_cadence``）。"""
    out: list[RecordPoint] = []
    for i, row in enumerate(rows):
        if (t := _epoch(row.get("timestamp"))) is None:
            continue
        cad = _num(row.get("cadence"))
        if cad is not None and (frac := _num(row.get("fractional_cadence"))):
            cad += frac
        speed = _num(row.get("enhanced_speed"))
        if speed is None:
            speed = _num(row.get("speed"))
        altitude = _num(row.get("enhanced_altitude"))
        if altitude is None:
            altitude = _num(row.get("altitude"))
        hr = row.get("heart_rate")
        out.append(
            RecordPoint(
                seq=i,
                t=t,
                hr=int(hr) if isinstance(hr, int) and not isinstance(hr, bool) else None,
                speed=speed,
                power=_num(row.get("power")),
                cadence=cad,
                altitude=altitude,
                distance=_num(row.get("distance")),
            )
        )
    return out


def _normalize(
    msgs: dict[str, Any],
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, int]]:
    out: dict[str, list[dict[str, Any]]] = {}
    counts: dict[str, int] = {}
    for raw_key, rows in msgs.items():
        name, mesg_num = _mesg_name(str(raw_key))
        bucket = [
            {
                (resolved := _resolve_field(mesg_num, str(fkey)))[0]: _apply_scale(
                    value, resolved[1]
                )
                for fkey, value in row.items()
                if value is not None
            }
            for row in rows
        ]
        out[name] = bucket
        counts[name] = len(bucket)
    return out, counts


def _cross_check(data: bytes, normalized: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """fitdecode 交叉校验：比对消息类型集合、条数、逐条 record (ts, hr) 与 session 总量。"""
    fd_counts: dict[str, int] = {}
    fd_records: list[tuple[int | None, int | None]] = []
    fd_session: dict[str, Any] = {}

    with fitdecode.FitReader(io.BytesIO(data), check_crc=fitdecode.CrcCheck.DISABLED) as fit:
        for frame in fit:
            if not isinstance(frame, fitdecode.FitDataMessage):
                continue
            name = frame.name
            fd_counts[name] = fd_counts.get(name, 0) + 1
            if name == "record":
                fd_records.append((
                    _epoch(frame.get_value("timestamp", fallback=None)),
                    frame.get_value("heart_rate", fallback=None),
                ))
            elif name == "session" and not fd_session:
                fd_session = {
                    k: frame.get_value(k, fallback=None)
                    for k in ("total_distance", "total_elapsed_time", "avg_heart_rate")
                }

    mm: list[str] = []
    sdk_names = {k for k in normalized if not k.startswith("private_")}
    fd_known = {k for k in fd_counts if not k.startswith("unknown_")}
    if sdk_names != fd_known:
        mm.append(
            f"消息类型不一致 sdk_only={sorted(sdk_names - fd_known)} "
            f"fitdecode_only={sorted(fd_known - sdk_names)}"
        )

    for name in sorted(sdk_names & fd_known):
        if (a := len(normalized[name])) != (b := fd_counts[name]):
            mm.append(f"{name} 条数不一致 sdk={a} fitdecode={b}")

    sdk_records = normalized.get("record", [])
    if len(sdk_records) != len(fd_records):
        mm.append(f"record 条数不一致 sdk={len(sdk_records)} fitdecode={len(fd_records)}")
    else:
        bad = 0
        first_bad = None
        for i, (row, (fd_ts, fd_hr)) in enumerate(zip(sdk_records, fd_records, strict=True)):
            sdk_ts, sdk_hr = _epoch(row.get("timestamp")), row.get("heart_rate")
            if sdk_ts != fd_ts or sdk_hr != fd_hr:
                bad += 1
                if first_bad is None:
                    first_bad = {"seq": i, "sdk": (sdk_ts, sdk_hr), "fitdecode": (fd_ts, fd_hr)}
        if bad:
            mm.append(f"record 值不一致 {bad}/{len(sdk_records)} 条，首例={first_bad}")

    sdk_session = (normalized.get("session") or [{}])[0]
    for key, fd_val in fd_session.items():
        sdk_val = sdk_session.get(key)
        if fd_val is None and sdk_val is None:
            continue
        if fd_val is None or sdk_val is None:
            mm.append(f"session.{key} 一边缺失 sdk={sdk_val} fitdecode={fd_val}")
            continue
        if not isinstance(sdk_val, (int, float)) or not isinstance(fd_val, (int, float)):
            continue
        denom = max(abs(float(fd_val)), 1.0)
        rel = abs(float(sdk_val) - float(fd_val)) / denom
        if rel > REL_TOL:
            mm.append(f"session.{key} 超差 sdk={sdk_val} fitdecode={fd_val} rel={rel:.3e}")

    return {
        "mismatches": mm,
        "ok": not mm,
        "sdk_counts": {k: len(v) for k, v in sorted(normalized.items())},
        "fitdecode_counts": dict(sorted(fd_counts.items())),
    }


def parse_fit(path: Path, *, cross_check: bool = True) -> ParsedFit:
    """解析单个 FIT 文件（可选 ``fitdecode`` 交叉校验）。"""
    data = path.read_bytes()
    msgs, errs = _decode(data, path.name)
    if errs:
        raise FitParseError(f"{path.name}: SDK 解码报错 {errs} 处")

    normalized, counts = _normalize(msgs)
    if cross_check:
        detail = _cross_check(data, normalized)
        if not detail["ok"]:
            raise FitCrossCheckError(
                f"{path.name}: 交叉校验失败 —— " + "；".join(detail["mismatches"][:3]),
                detail,
            )

    return ParsedFit(
        activity_id=path.stem.split("_")[0],
        file_sha256=hashlib.sha256(data).hexdigest(),
        file_bytes=len(data),
        records=_build_records(msgs.get("record_mesgs", [])),
        laps=normalized.get("lap", []),
        sets=normalized.get("set", []),
        zones=normalized.get("time_in_zone", []),
        splits=normalized.get("split", []),
        messages=normalized,
        counts=counts,
    )


def write_jsonl_gz(parsed: ParsedFit, out_path: Path) -> int:
    """全量归档：一条消息一行，gzip 压缩，返回写出行数。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines = 0
    with gzip.open(out_path, "wt", encoding="utf-8", compresslevel=6) as fh:
        for name in sorted(parsed.messages):
            for row in parsed.messages[name]:
                fh.write(
                    json.dumps(
                        {"m": name, "d": _jsonable(row)},
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                    + "\n"
                )
                lines += 1
    return lines
