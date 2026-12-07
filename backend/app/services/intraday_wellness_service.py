"""日内逐分钟压力与身体电量查询服务（派生层优先，3 分钟 JSON 兜底）。"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from app.domain.wellness_intraday import (
    parse_stress_json_3min,
    parse_wellness_zip,
)


def extract_and_save_wellness_zip(
    zip_path: Path,
    derived_dir: Path,
    day: dt.date,
    *,
    force: bool = False,
) -> dict[str, Any] | None:
    """将单日 ``health_snapshot/<day>.zip`` 解析落盘至 ``derived/intraday_wellness/<day>.json``。"""
    if not zip_path.exists():
        return None
    out_path = derived_dir / f"{day.isoformat()}.json"
    if out_path.exists() and not force:
        return json.loads(out_path.read_text(encoding="utf-8"))

    parsed = parse_wellness_zip(zip_path.read_bytes(), date_str=day.isoformat())
    derived_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(parsed, ensure_ascii=False), encoding="utf-8")
    tmp_path.replace(out_path)
    return parsed


def get_day_intraday_wellness(
    raw_root: Path,
    derived_root: Path,
    day: dt.date,
) -> dict[str, Any]:
    """查询单日日内压力与身体电量；优先 1 分钟派生/ZIP，缺失回退 3 分钟 ``stress/*.json``。"""
    date_str = day.isoformat()
    derived_path = derived_root / "intraday_wellness" / f"{date_str}.json"
    if derived_path.exists():
        try:
            data = json.loads(derived_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("total_points", 0) > 0:
                return data
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            pass

    zip_path = raw_root / "health_snapshot" / f"{date_str}.zip"
    if zip_path.exists():
        try:
            parsed = parse_wellness_zip(zip_path.read_bytes(), date_str=date_str)
            if parsed.get("total_points", 0) > 0:
                return parsed
        except Exception:  # noqa: BLE001 — 坏 zip 回退 3 分钟
            pass

    stress_path = raw_root / "stress" / f"{date_str}.json"
    if stress_path.exists():
        try:
            payload = json.loads(stress_path.read_text(encoding="utf-8"))
            parsed_3m = parse_stress_json_3min(payload, date_str=date_str)
            if parsed_3m.get("total_points", 0) > 0:
                return parsed_3m
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            pass

    return {
        "date": date_str,
        "granularity": "none",
        "source": "none",
        "completeness": "empty",
        "total_points": 0,
        "valid_stress_points": 0,
        "valid_bb_points": 0,
        "stress_avg": None,
        "stress_max": None,
        "bb_max": None,
        "bb_min": None,
        "points": [],
    }


def coverage_summary(
    raw_root: Path,
    derived_root: Path,
    since: dt.date,
    until: dt.date,
) -> dict[str, Any]:
    """汇总区间内每日 1 分钟与 3 分钟压力/身体电量覆盖情况。"""
    days_total = (until - since).days + 1
    one_min_complete: list[str] = []
    one_min_partial: list[str] = []
    one_min_missing: list[str] = []
    three_min_complete: list[str] = []
    three_min_partial: list[str] = []
    three_min_empty: list[str] = []
    effective_covered = 0

    for offset in range(days_total):
        day = since + dt.timedelta(days=offset)
        ds = day.isoformat()

        # 1 分钟层（派生优先，回退 zip）
        d_1m: dict[str, Any] | None = None
        dp = derived_root / "intraday_wellness" / f"{ds}.json"
        if dp.exists():
            try:
                d_1m = json.loads(dp.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError, OSError):
                d_1m = None
        elif (raw_root / "health_snapshot" / f"{ds}.zip").exists():
            try:
                zp = raw_root / "health_snapshot" / f"{ds}.zip"
                d_1m = parse_wellness_zip(zp.read_bytes(), date_str=ds)
            except Exception:  # noqa: BLE001
                d_1m = None

        c_1m = d_1m.get("completeness") if isinstance(d_1m, dict) else "empty"
        if c_1m == "complete":
            one_min_complete.append(ds)
        elif c_1m == "partial":
            one_min_partial.append(ds)
        else:
            one_min_missing.append(ds)

        # 3 分钟层
        sp = raw_root / "stress" / f"{ds}.json"
        c_3m = "empty"
        if sp.exists():
            try:
                p3 = parse_stress_json_3min(json.loads(sp.read_text(encoding="utf-8")), date_str=ds)
                c_3m = p3.get("completeness", "empty")
            except Exception:  # noqa: BLE001
                c_3m = "empty"
        if c_3m == "complete":
            three_min_complete.append(ds)
        elif c_3m == "partial":
            three_min_partial.append(ds)
        else:
            three_min_empty.append(ds)

        if c_1m != "empty" or c_3m != "empty":
            effective_covered += 1

    return {
        "since": since.isoformat(),
        "until": until.isoformat(),
        "total_days": days_total,
        "effective_covered_days": effective_covered,
        "one_min": {
            "complete_days": len(one_min_complete),
            "partial_days": len(one_min_partial),
            "missing_days": len(one_min_missing),
            "partial_dates": one_min_partial,
            "missing_dates": one_min_missing,
        },
        "three_min": {
            "complete_days": len(three_min_complete),
            "partial_days": len(three_min_partial),
            "empty_days": len(three_min_empty),
            "partial_dates": three_min_partial,
            "empty_ranges_count": len(three_min_empty),
        },
    }
