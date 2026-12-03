"""晚间本地 Garmin 数据刷新服务（完全独立于 Tredict 旁路）。

职责（22:50 定时触发，也可手动调用）：
1. 刷新当天 Garmin activities（含轻度重试，应对 Garmin 索引延迟）；
2. 滚动刷新最近 5 天核心健康集（体重、步数、高低心率、睡眠/HRV）并入库 ``standard_daily``；
3. 重算当天 ``training_load`` 与 ``acwr``，确保群晖本地数据库始终是最新唯一事实源；
4. 写入 ``AuditCategory.DATA_SOURCE`` 审计事件。
"""

from __future__ import annotations

import datetime as dt
import logging
from typing import Any

from sqlmodel import Session

from app.adapters.garmin import GarminAdapter
from app.config import Settings
from app.schemas.enums import AuditCategory
from app.services.health_backfill import refresh_rolling_health
from app.services.reports.daily_load import recompute_day_load, refresh_acwr
from app.services.tredict_sync_service import refresh_today_activities
from app.storage.audit_store import record as audit

logger = logging.getLogger("hs.services.local_evening_sync")


def run_local_evening_sync(
    session: Session,
    settings: Settings,
    *,
    garmin: Any = None,
    today: dt.date | None = None,
) -> dict[str, Any]:
    """刷新当天本地 Garmin 运动与近 5 天健康数据并更新当日负荷/ACWR。"""
    target = today or dt.date.today()
    adapter = garmin or GarminAdapter(settings)
    errors: list[str] = []

    today_refresh: dict[str, Any] = {}
    try:
        today_refresh = refresh_today_activities(adapter, settings, target)
        for err in today_refresh.get("errors") or []:
            errors.append(f"activities: {err}")
    except Exception as exc:  # noqa: BLE001 — 局部容错，不阻断健康刷新
        errors.append(f"activities: {type(exc).__name__}: {exc}")
        logger.warning("晚间刷新当天活动异常 %s: %s", target, exc)

    health_refresh: dict[str, Any] = {}
    try:
        health_refresh = refresh_rolling_health(session, adapter, target, settings)
        for err in health_refresh.get("errors") or []:
            errors.append(f"health: {err}")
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
        "ok": len(errors) == 0,
        "date": target.isoformat(),
        "today_refresh": today_refresh,
        "health_refresh": health_refresh,
        "load_updated": load_updated,
        "errors": errors,
    }
    try:
        audit(
            session,
            AuditCategory.DATA_SOURCE,
            ref=f"local_evening:{target.isoformat()}",
            detail=out,
            audit_dir=settings.audit_dir,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("写晚间本地同步审计失败: %s", exc)
    return out
