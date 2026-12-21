"""日内逐分钟压力与身体电量查询服务（派生层优先，ZIP 次之，3 分钟 JSON 兜底）。"""

from __future__ import annotations

import datetime as dt
import json
import logging
from pathlib import Path
from typing import Any

from app.domain.wellness_intraday import parse_stress_json_3min, parse_wellness_zip
from app.services._backfill_common import atomic_write_json

logger = logging.getLogger("hs.services.intraday_wellness")


def _read_json_safe(path: Path) -> Any | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return None


def _parse_zip_safe(zip_path: Path, ds: str) -> dict[str, Any] | None:
    if not zip_path.exists():
        return None
    try:
        return parse_wellness_zip(zip_path.read_bytes(), date_str=ds)
    except Exception:  # noqa: BLE001
        return None


def _load_3m(raw_root: Path, ds: str) -> dict[str, Any] | None:
    if (payload := _read_json_safe(raw_root / "stress" / f"{ds}.json")) is None:
        return None
    try:
        return parse_stress_json_3min(payload, date_str=ds)
    except Exception:  # noqa: BLE001
        return None


def extract_and_save_wellness_zip(
    zip_path: Path, derived_dir: Path, day: dt.date, *, force: bool = False
) -> dict[str, Any] | None:
    """将单日 health_snapshot/<day>.zip 解析落盘至 derived/intraday_wellness/<day>.json。"""
    if not zip_path.exists():
        return None
    out_path = derived_dir / f"{day.isoformat()}.json"
    if out_path.exists() and not force:
        try:
            return json.loads(out_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            logger.warning("日内压力派生缓存损坏，将从 ZIP 重建 (%s): %s", out_path, exc)
    parsed = parse_wellness_zip(zip_path.read_bytes(), date_str=day.isoformat())
    atomic_write_json(out_path, parsed)
    return parsed


def get_day_intraday_wellness(
    raw_root: Path, derived_root: Path, day: dt.date
) -> dict[str, Any]:
    """查询单日日内压力与身体电量；优先 1 分钟派生/ZIP，缺失回退 3 分钟 stress/*.json。"""
    ds = day.isoformat()
    derived = _read_json_safe(derived_root / "intraday_wellness" / f"{ds}.json")
    if isinstance(derived, dict) and derived.get("total_points", 0) > 0:
        return derived
    zip_cand = _parse_zip_safe(raw_root / "health_snapshot" / f"{ds}.zip", ds)
    for cand in (zip_cand, _load_3m(raw_root, ds)):
        if isinstance(cand, dict) and cand.get("total_points", 0) > 0:
            return cand
    return {
        "date": ds, "granularity": "none", "source": "none", "completeness": "empty",
        "total_points": 0, "valid_stress_points": 0, "valid_bb_points": 0,
        "stress_avg": None, "stress_max": None, "bb_max": None, "bb_min": None, "points": [],
    }


def coverage_summary(
    raw_root: Path, derived_root: Path, since: dt.date, until: dt.date
) -> dict[str, Any]:
    """汇总区间内每日 1 分钟与 3 分钟压力/身体电量覆盖情况。"""
    days_total = (until - since).days + 1
    m1: dict[str, list[str]] = {"complete": [], "partial": [], "empty": []}
    m3: dict[str, list[str]] = {"complete": [], "partial": [], "empty": []}
    effective_covered = 0

    for offset in range(days_total):
        ds = (since + dt.timedelta(days=offset)).isoformat()
        dp = derived_root / "intraday_wellness" / f"{ds}.json"
        d_1m = _read_json_safe(dp) if dp.exists() else _parse_zip_safe(
            raw_root / "health_snapshot" / f"{ds}.zip", ds
        )
        c_1m = d_1m.get("completeness") if isinstance(d_1m, dict) else "empty"
        m1[c_1m if c_1m in ("complete", "partial") else "empty"].append(ds)

        d_3m = _load_3m(raw_root, ds)
        c_3m = d_3m.get("completeness", "empty") if isinstance(d_3m, dict) else "empty"
        m3[c_3m if c_3m in ("complete", "partial") else "empty"].append(ds)
        effective_covered += int(c_1m != "empty" or c_3m != "empty")

    return {
        "since": since.isoformat(), "until": until.isoformat(),
        "total_days": days_total, "effective_covered_days": effective_covered,
        "one_min": {
            "complete_days": len(m1["complete"]), "partial_days": len(m1["partial"]),
            "missing_days": len(m1["empty"]), "partial_dates": m1["partial"],
            "missing_dates": m1["empty"],
        },
        "three_min": {
            "complete_days": len(m3["complete"]), "partial_days": len(m3["partial"]),
            "empty_days": len(m3["empty"]), "partial_dates": m3["partial"],
            "empty_ranges_count": len(m3["empty"]),
        },
    }
