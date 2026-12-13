"""同步校验引擎：三层数据（Garmin 云端 / 本地 raw / 本地 DB）只读比对与汇总。"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any

from app.domain.hashing import _jsonable, canonical_sha256
from app.domain.standard_fields import DB_FIELDS

STATE_OK = "ok"
STATE_MISMATCH = "mismatch"
STATE_MISSING_LOCAL = "missing_local"
STATE_MISSING_REMOTE = "missing_remote"
STATE_AMBIGUOUS = "ambiguous"
FAIL_STATES = frozenset({STATE_MISMATCH, STATE_MISSING_LOCAL, STATE_MISSING_REMOTE})

REL_TOL = 1e-9
ABS_TOL = 1e-9
STANDARD_DAILY_FIELDS: tuple[str, ...] = DB_FIELDS
NON_DATA_FIELDS: frozenset[str] = frozenset({"userRoles"})

__all__ = [
    "ABS_TOL",
    "CheckResult",
    "FAIL_STATES",
    "NON_DATA_FIELDS",
    "REL_TOL",
    "STANDARD_DAILY_FIELDS",
    "STATE_AMBIGUOUS",
    "STATE_MISMATCH",
    "STATE_MISSING_LOCAL",
    "STATE_MISSING_REMOTE",
    "STATE_OK",
    "activity_local_date",
    "canonical_sha256",
    "check_standard_daily",
    "compare_online_garmin",
    "deep_diff",
    "diff_fields",
    "exit_code",
    "ids_of_day",
    "rehydrate_record_row",
    "same_value",
    "summarize",
]


@dataclass(slots=True)
class CheckResult:
    entity: str
    entity_id: str
    state: str
    local_hash: str = ""
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.state == STATE_OK


def same_value(a: Any, b: Any, *, rel: float = REL_TOL, abs_: float = ABS_TOL) -> bool:
    """值相等判定（bool 先于 int/float，避免 True == 1）。"""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        fa, fb = float(a), float(b)
        return abs(fa - fb) <= max(abs_, rel * max(abs(fa), abs(fb)))
    return a == b


def diff_fields(
    local: dict[str, Any],
    reference: dict[str, Any],
    fields: tuple[str, ...] = STANDARD_DAILY_FIELDS,
    *,
    rel: float = REL_TOL,
    abs_: float = ABS_TOL,
) -> list[dict[str, Any]]:
    """三态逐字段比对：双空跳过，单空报 db_missing/db_only，不等报 value。"""
    out: list[dict[str, Any]] = []
    for name in fields:
        have, want = local.get(name), reference.get(name)
        if have is None and want is None:
            continue
        if have is None:
            out.append({"field": name, "reason": "db_missing", "recomputed": _jsonable(want)})
        elif want is None:
            out.append({"field": name, "reason": "db_only", "db": _jsonable(have)})
        elif not same_value(have, want, rel=rel, abs_=abs_):
            out.append({
                "field": name, "reason": "value",
                "db": _jsonable(have), "recomputed": _jsonable(want),
            })
    return out


def rehydrate_record_row(row: dict[str, Any]) -> dict[str, Any]:
    """将 jsonl.gz 归档里的 ISO 字符串 timestamp 还原为 datetime。"""
    ts = row.get("timestamp")
    if isinstance(ts, str):
        try:
            return {**row, "timestamp": dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))}
        except ValueError:
            return row
    return row


def check_standard_daily(
    day: dt.date, db_values: dict[str, Any], recomputed_values: dict[str, Any]
) -> CheckResult:
    diffs = diff_fields(db_values, recomputed_values)
    local_hash = canonical_sha256({k: db_values.get(k) for k in STANDARD_DAILY_FIELDS})
    problems = {"fields": diffs} if diffs else {}
    return CheckResult(
        entity="standard_daily",
        entity_id=day.isoformat(),
        state=STATE_MISMATCH if problems else STATE_OK,
        local_hash=local_hash,
        detail={"problems": problems} if problems else {},
    )


def deep_diff(
    local: Any, remote: Any, *, path: str = ""
) -> tuple[dict[str, dict[str, Any]], list[str], list[str]]:
    """递归叶子比对：(值不符, 云端独有 schema 漂移, 本地独有)。"""
    mismatches: dict[str, dict[str, Any]] = {}
    cloud_only: list[str] = []
    local_only: list[str] = []

    def walk(a: Any, b: Any, p: str) -> None:
        if isinstance(a, dict) and isinstance(b, dict):
            for k in sorted(set(a) | set(b)):
                sub = f"{p}.{k}" if p else str(k)
                if k not in a:
                    cloud_only.append(sub)
                elif k not in b:
                    local_only.append(sub)
                else:
                    walk(a[k], b[k], sub)
        elif isinstance(a, list) and isinstance(b, list):
            if len(a) != len(b):
                mismatches[p] = {"local": len(a), "remote": len(b)}
            else:
                for i, (x, y) in enumerate(zip(a, b, strict=False)):
                    walk(x, y, f"{p}[{i}]")
        elif not same_value(a, b):
            mismatches[p] = {"local": a, "remote": b}

    walk(local, remote, path)
    return mismatches, cloud_only, local_only


def activity_local_date(item: dict[str, Any]) -> dt.date | None:
    for key in ("startTimeLocal", "startTimeGMT"):
        raw = item.get(key)
        if isinstance(raw, str) and raw:
            try:
                return dt.datetime.fromisoformat(raw).date()
            except ValueError:
                continue
    return None


def ids_of_day(
    garmin_cloud: list[dict[str, Any]], local: dict[str, dict[str, Any]], day: dt.date
) -> set[str]:
    out = {
        str(item["activityId"])
        for item in garmin_cloud
        if item.get("activityId") is not None and activity_local_date(item) == day
    }
    return out | {aid for aid, item in local.items() if activity_local_date(item) == day}


def compare_online_garmin(
    remote: list[dict[str, Any]], local: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """Garmin 在线：id 集合 + 共同字段逐叶子值比对（剔除非数据字段）。"""
    by_id = {str(a["activityId"]): a for a in remote if a.get("activityId") is not None}
    remote_ids, local_ids = set(by_id), set(local)
    field_mismatch: list[dict[str, Any]] = []
    schema_drift: list[dict[str, Any]] = []
    for aid in sorted(remote_ids & local_ids):
        r_cmp = {k: v for k, v in by_id[aid].items() if k not in NON_DATA_FIELDS}
        l_cmp = {k: v for k, v in local[aid].items() if k not in NON_DATA_FIELDS}
        diffs, cloud_only, _ = deep_diff(l_cmp, r_cmp)
        if diffs:
            field_mismatch.append({"activity_id": aid, "fields": sorted(diffs)[:20]})
        if cloud_only:
            schema_drift.append({"activity_id": aid, "fields": cloud_only[:20]})

    return {
        "remote": len(remote_ids),
        "local": len(local_ids),
        "only_remote": sorted(remote_ids - local_ids),
        "only_local": sorted(local_ids - remote_ids),
        "field_mismatch": field_mismatch,
        "schema_drift": schema_drift,
        "unverifiable_fields": sorted(
            {k for p in local.values() for k in p} - {k for p in by_id.values() for k in p}
        ),
    }


def summarize(results: list[CheckResult]) -> dict[str, int]:
    out = dict.fromkeys(
        (STATE_OK, STATE_MISMATCH, STATE_MISSING_LOCAL, STATE_MISSING_REMOTE, STATE_AMBIGUOUS), 0
    )
    for r in results:
        out[r.state] = out.get(r.state, 0) + 1
    return out


def exit_code(
    results: list[CheckResult],
    *,
    online_failed: bool = False,
    online_diff: int = 0,
    needs_repair: bool = False,
) -> int:
    if online_failed:
        return 1
    if online_diff:
        return 3 if needs_repair else 1
    return 1 if any(r.state in FAIL_STATES for r in results) else 0
