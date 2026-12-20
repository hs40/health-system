"""晚间本地 Garmin 数据刷新服务（刷新当日活动 + 近 5 日健康 + 重算负荷/ACWR）。"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Callable
from typing import Any

from sqlmodel import Session

from app.adapters.garmin import GarminAdapter
from app.config import Settings
from app.domain.dates import local_today
from app.services._backfill_common import safe_audit
from app.services.health_backfill import refresh_rolling_health
from app.services.reports.daily_load import recompute_day_load, refresh_acwr

logger = logging.getLogger("hs.services.local_evening_sync")


def refresh_today_activities(
    garmin: Any,
    settings: Settings | None,
    today: dt.date,
    *,
    attempts: int = 3,
    sleeper: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """刷新当天 activities 快照（轻度重试以应对 Garmin 索引延迟）。"""
    del settings
    out: dict[str, Any] = {
        "date": today.isoformat(), "refreshed": False, "empty": False, "attempts": 0, "errors": []
    }
    for i in range(attempts):
        out["attempts"] = i + 1
        try:
            res = garmin.sync_day(today, datasets=["activities"])
        except Exception as e:  # noqa: BLE001
            out["errors"].append(f"{type(e).__name__}: {e}")
            logger.warning("刷新当天 activities 第 %d 次异常：%s", i + 1, e)
            if sleeper is not None:
                sleeper()
            continue
        if err := dict(getattr(res, "errors", None) or {}).get("activities"):
            out["errors"].append(f"activities: {err}")
        if "activities" in (getattr(res, "written", None) or ()) or (
            "activities" in (getattr(res, "skipped", None) or ())
        ):
            out["refreshed"] = True
            return out
        if sleeper is not None:
            sleeper()
    out["empty"] = True
    return out


def run_local_evening_sync(
    session: Session,
    settings: Settings,
    *,
    garmin: Any = None,
    today: dt.date | None = None,
) -> dict[str, Any]:
    """刷新当天本地 Garmin 运动与近 5 天健康数据并更新当日负荷/ACWR。"""
    target, adapter, errors = today or local_today(settings), garmin or GarminAdapter(settings), []
    today_refresh: dict[str, Any] = {}
    try:
        today_refresh = refresh_today_activities(adapter, settings, target)
        errors.extend(f"activities: {e}" for e in (today_refresh.get("errors") or []))
    except Exception as exc:  # noqa: BLE001
        errors.append(f"activities: {type(exc).__name__}: {exc}")
        logger.warning("晚间刷新当天活动异常 %s: %s", target, exc)

    health_refresh: dict[str, Any] = {}
    try:
        health_refresh = refresh_rolling_health(session, adapter, target, settings)
        errors.extend(f"health: {e}" for e in (health_refresh.get("errors") or []))
    except Exception as exc:  # noqa: BLE001
        errors.append(f"health: {type(exc).__name__}: {exc}")
        logger.warning("晚间刷新近 5 天健康异常 %s: %s", target, exc)

    load_updated = False
    try:
        recompute_day_load(session, target, settings)
        refresh_acwr(session, target)
        load_updated = True
    except Exception as exc:  # noqa: BLE001
        errors.append(f"load_acwr: {type(exc).__name__}: {exc}")
        logger.warning("晚间更新负荷/ACWR 异常 %s: %s", target, exc)

    out = {
        "ok": not errors, "date": target.isoformat(), "today_refresh": today_refresh,
        "health_refresh": health_refresh, "load_updated": load_updated, "errors": errors,
    }
    safe_audit(
        session, settings, ref=f"local_evening:{target.isoformat()}",
        detail=out, logger=logger, label="写晚间本地同步审计",
    )
    return out
