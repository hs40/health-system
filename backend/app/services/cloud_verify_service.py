"""容器内自动化三路一致性巡检服务（2026-11-30，根治 R-6）。

背景
----
此前 ``scripts/verify_cloud.py`` 留在 ``scripts/`` 目录中，随 ``Dockerfile.single``
只 ``COPY backend/app`` 后彻底停摆；运维台 ``GET /api/ops/sync-status`` 依赖的
``audit/cloud-verify-*.json`` 连续 35 天未更新，导致三端漂移长期无感知。

本模块在每日 23:00 ``tredict_sync`` 上传完成后，自动在容器内执行轻量闭环核验：
1. **本地 raw ↔ Tredict 云端健康**（``hrv`` / ``sleep`` / ``bodyvalues``，含体重与
   ``hrRestDynamic`` / ``hrMaxDynamic`` 逐字段值核对）；
2. **本地 raw ↔ SQLite ``standard_daily``**（近 14 天体重/HRV/睡眠/静息心率/步数）；
3. **活动覆盖 + 云端心率完整性 + 镜像零僵尸**；
4. 落盘 ``audit/cloud-verify-<YYYY-MM-DD>.json`` 供运维台直接读取展示。
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from pathlib import Path
from typing import Any

from sqlmodel import Session

from app.adapters.tredict import (
    build_bodyvalue_records,
    build_hrv_records,
    build_sleep_records,
    norm_ts,
    ymd,
)
from app.config import Settings
from app.domain.verify import compare_health_fields
from app.storage.raw_store import load_raw_dataset, load_raw_weight_list
from app.storage.standard_store import get_standard

logger = logging.getLogger("hs.services.cloud_verify")

DB_VERIFY_LOOKBACK_DAYS = 14


def _verify_local_raw_vs_db(
    session: Session,
    raw_root: Path,
    today: dt.date,
    *,
    lookback_days: int = DB_VERIFY_LOOKBACK_DAYS,
) -> list[dict[str, Any]]:
    """核对近 ``lookback_days`` 天本地 raw 与 SQLite ``standard_daily`` 关键字段一致。"""
    daily_raw = load_raw_dataset(raw_root, "daily_summary")
    weight_raw = load_raw_dataset(raw_root, "weight")
    hrv_raw = load_raw_dataset(raw_root, "hrv")
    sleep_raw = load_raw_dataset(raw_root, "sleep")

    diffs: list[dict[str, Any]] = []
    for offset in range(1, max(1, lookback_days) + 1):
        day = today - dt.timedelta(days=offset)
        dk = day.isoformat()
        ds = daily_raw.get(dk)
        if not isinstance(ds, dict):
            continue
        sd = get_standard(session, day)
        if sd is None:
            diffs.append({"date": dk, "field": "row", "raw": "present", "db": None})
            continue

        wt = weight_raw.get(dk)
        if isinstance(wt, dict) and wt.get("weight") is not None:
            want_kg = round(float(wt["weight"]) / 1000.0, 1)
            if sd.weight_kg is None or abs(sd.weight_kg - want_kg) > 0.05:
                diffs.append({"date": dk, "field": "weight_kg", "raw": want_kg, "db": sd.weight_kg})

        hrv_v = ((hrv_raw.get(dk) or {}).get("hrvSummary") or {}).get("lastNightAvg")
        if hrv_v is not None and (
            sd.hrv_last_night_avg is None or abs(sd.hrv_last_night_avg - float(hrv_v)) > 0.1
        ):
            diffs.append(
                {
                    "date": dk,
                    "field": "hrv_last_night_avg",
                    "raw": float(hrv_v),
                    "db": sd.hrv_last_night_avg,
                }
            )

        slp_v = ((sleep_raw.get(dk) or {}).get("dailySleepDTO") or {}).get("sleepTimeSeconds")
        if slp_v is not None and (
            sd.sleep_duration_sec is None or abs(sd.sleep_duration_sec - int(slp_v)) > 1
        ):
            diffs.append(
                {
                    "date": dk,
                    "field": "sleep_duration_sec",
                    "raw": int(slp_v),
                    "db": sd.sleep_duration_sec,
                }
            )

        rhr_v = ds.get("restingHeartRate")
        if rhr_v is not None and sd.resting_heart_rate != int(rhr_v):
            diffs.append(
                {
                    "date": dk,
                    "field": "resting_heart_rate",
                    "raw": int(rhr_v),
                    "db": sd.resting_heart_rate,
                }
            )

        steps_v = ds.get("totalSteps")
        if steps_v is not None and sd.steps != int(steps_v):
            diffs.append({"date": dk, "field": "steps", "raw": int(steps_v), "db": sd.steps})

    return diffs


def verify_post_sync(
    session: Session,
    settings: Settings,
    *,
    cloud_health: dict[str, Any],
    activity_verify: dict[str, Any],
    mirror_stats: dict[str, int] | None,
    today: dt.date,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """执行上传后三路一致性校验并落盘 ``audit/cloud-verify-<date>.json``。"""
    raw_root = Path(settings.raw_data_dir) / "garmin"
    hrv_raw = load_raw_dataset(raw_root, "hrv")
    sleep_raw = load_raw_dataset(raw_root, "sleep")
    daily_raw = load_raw_dataset(raw_root, "daily_summary")
    weight_list = load_raw_weight_list(raw_root)

    hrv_records, _, _ = build_hrv_records(hrv_raw)
    sleep_records, _, _ = build_sleep_records(sleep_raw, now_ms=now_ms)
    bv_records, _ = build_bodyvalue_records(daily_raw, weight_list, now_ms=now_ms)

    local_health = {
        "hrv": {
            ymd(r["timestamp"]): {"rmssd": r["rmssd"]}
            for r in hrv_records
            if ymd(r["timestamp"])
        },
        "sleep": {
            ymd(r["endTimestamp"]): {"sleepDurationInSeconds": r["sleepDurationInSeconds"]}
            for r in sleep_records
            if ymd(r["endTimestamp"])
        },
        "bodyvalues": {norm_ts(r["timestamp"]): r for r in bv_records},
    }
    health_cmp = compare_health_fields(local_health, cloud_health or {})

    # 统计健康上传遗漏（仅本地）与值不符（云端多余不阻断，保持与 verify_cloud 一致）
    health_diff = 0
    health_summary: dict[str, Any] = {}
    for kind, info in (health_cmp.get("kinds") or {}).items():
        only_local = list(info.get("only_local") or [])
        mismatches = list(info.get("mismatch") or [])
        health_diff += len(only_local) + len(mismatches)
        health_summary[kind] = {
            "local": info.get("local", 0),
            "remote": info.get("remote", 0),
            "only_local": only_local[:20],
            "only_local_count": len(only_local),
            "mismatch": mismatches[:20],
            "mismatch_count": len(mismatches),
        }

    db_diffs = _verify_local_raw_vs_db(session, raw_root, today)
    only_garmin = list(activity_verify.get("only_garmin") or [])
    missing_hr = list(activity_verify.get("missing_hr") or [])
    total_diff = health_diff + len(db_diffs) + len(only_garmin) + len(missing_hr)

    report = {
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "date": today.isoformat(),
        "diff": total_diff,
        "health_diff": health_diff,
        "db_diff": len(db_diffs),
        "activity_diff": len(only_garmin) + len(missing_hr),
        "health": health_summary,
        "local_db_diffs": db_diffs[:30],
        "activities": {
            "only_garmin": only_garmin[:20],
            "missing_hr": missing_hr[:20],
        },
        "mirror": mirror_stats or {},
    }

    report_path = Path(settings.audit_dir) / f"cloud-verify-{today.isoformat()}.json"
    try:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        report["report_path"] = report_path.name
    except Exception as e:  # noqa: BLE001 — 报告落盘失败不阻断同步
        logger.warning("写云端校验报告失败：%s", e)

    return report
