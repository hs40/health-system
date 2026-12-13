"""近 N 天健康数据延迟自愈回补与滚动窗口刷新服务。"""

from __future__ import annotations

import datetime as dt
import logging
from pathlib import Path
from typing import Any

from sqlmodel import Session

from app.adapters.garmin import RAW_REFRESH_WINDOW_DAYS, ROLLING_HEALTH_DATASETS, GarminAdapter
from app.config import Settings
from app.schemas.domain import StandardDaily
from app.services._backfill_common import safe_audit
from app.services.intraday_wellness_service import extract_and_save_wellness_zip
from app.services.report_service import generate_daily
from app.storage.standard_store import get_standard, upsert_standard

logger = logging.getLogger("hs.services.health_backfill")
_RECOVERY_FIELDS = ("sleep_duration_sec", "hrv_last_night_avg", "resting_heart_rate")


def _is_incomplete(sd: StandardDaily | None) -> bool:
    return sd is None or sd.sleep_duration_sec is None or sd.hrv_last_night_avg is None


def _improved(old: StandardDaily | None, new: StandardDaily) -> bool:
    if old is None:
        return any(getattr(new, f) is not None for f in _RECOVERY_FIELDS)
    return any(getattr(old, f) is None and getattr(new, f) is not None for f in _RECOVERY_FIELDS)


def _recovery_changed(old: StandardDaily | None, new: StandardDaily) -> bool:
    if old is None:
        return _improved(None, new)
    return any(getattr(old, f) != getattr(new, f) for f in _RECOVERY_FIELDS)


def backfill_recent_incomplete_health(
    session: Session,
    adapter: GarminAdapter,
    today: dt.date,
    settings: Settings,
    *,
    window_days: int = RAW_REFRESH_WINDOW_DAYS,
) -> list[dt.date]:
    """扫描最近 window_days - 1 个历史日，对缺睡眠/HRV 的日期执行延迟自愈回补。"""
    repaired: list[dt.date] = []
    for offset in range(1, max(1, window_days)):
        day = today - dt.timedelta(days=offset)
        old_sd = get_standard(session, day)
        if not _is_incomplete(old_sd):
            continue
        try:
            sync, _ = adapter.refresh_day(day, window_days=window_days)
            new_sd = adapter.standardize(day)
        except Exception as e:  # noqa: BLE001
            logger.warning("健康数据延迟回补 %s 失败: %s", day, e)
            continue
        if not _improved(old_sd, new_sd):
            continue
        upsert_standard(session, new_sd)
        try:
            generate_daily(session, day, settings, sync_errors=sync.errors)
        except Exception as e:  # noqa: BLE001
            logger.warning("健康数据延迟回补 %s 重生成日报失败: %s", day, e)
        safe_audit(
            session, settings, ref=f"healthBackfill:{day.isoformat()}",
            detail={"date": day.isoformat(), **{f: getattr(new_sd, f) for f in _RECOVERY_FIELDS}},
            logger=logger, label=f"写健康回补审计 {day}",
        )
        logger.info(
            "健康数据延迟回补成功 %s: sleep=%s hrv=%s rhr=%s",
            day, new_sd.sleep_duration_sec, new_sd.hrv_last_night_avg, new_sd.resting_heart_rate,
        )
        repaired.append(day)
    return repaired


def refresh_rolling_health(
    session: Session,
    adapter: GarminAdapter,
    today: dt.date,
    settings: Settings,
    *,
    window_days: int = RAW_REFRESH_WINDOW_DAYS,
    datasets: tuple[str, ...] | list[str] = ROLLING_HEALTH_DATASETS,
    since: dt.date | None = None,
    until: dt.date | None = None,
    force: bool = False,
    include_wellness: bool = True,
) -> dict[str, Any]:
    """滚动刷新最近 window_days 天（或 since..until）的 Garmin 核心健康集并入库。"""
    end = until or today
    start = since or (end - dt.timedelta(days=max(window_days, 1) - 1))
    if start > end:
        raise ValueError(f"起始日期 {start} 晚于结束日期 {end}")

    days = [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]
    eff_win = (
        max(window_days, (dt.date.today() - start).days + 2, len(days) + 1)
        if force else window_days
    )
    out: dict[str, Any] = {
        "since": start.isoformat(), "until": end.isoformat(), "window_days": eff_win,
        "days_checked": len(days), "refreshed_days": [], "weight_updated": [],
        "wellness_updated": [], "reports_regenerated": [], "errors": [],
    }
    raw_garmin = Path(settings.raw_data_dir) / "garmin"
    derived_dir = Path(settings.raw_data_dir).parent / "derived" / "intraday_wellness"

    for day in days:
        ds, old_sd = day.isoformat(), get_standard(session, day)
        try:
            sync, _ = adapter.refresh_day(day, window_days=eff_win, datasets=datasets)
        except Exception as e:  # noqa: BLE001
            msg = f"{ds}: {type(e).__name__}: {e}"
            out["errors"].append(msg)
            logger.warning("滚动健康刷新异常 %s", msg)
            continue

        if include_wellness and hasattr(adapter, "refresh_health_snapshot"):
            try:
                w_state = adapter.refresh_health_snapshot(
                    day, window_days=eff_win, force=force, today=today
                )
                if w_state in ("written", "superseded"):
                    out["wellness_updated"].append(ds)
                    zp = raw_garmin / "health_snapshot" / f"{ds}.zip"
                    extract_and_save_wellness_zip(zp, derived_dir, day, force=True)
            except Exception as e:  # noqa: BLE001
                msg = f"{ds}/health_snapshot: {type(e).__name__}: {e}"
                out["errors"].append(msg)
                logger.warning("滚动刷新 health_snapshot 异常 %s", msg)

        out["errors"].extend(f"{ds}/{k}: {v}" for k, v in (sync.errors or {}).items())
        changed_sets = set(sync.written) | set(sync.superseded)
        if not changed_sets and old_sd is not None:
            continue
        try:
            new_sd = adapter.standardize(day)
        except Exception as e:  # noqa: BLE001
            msg = f"{ds}/standardize: {type(e).__name__}: {e}"
            out["errors"].append(msg)
            logger.warning("滚动健康标准化失败 %s", msg)
            continue

        upsert_standard(session, new_sd)
        out["refreshed_days"].append(ds)
        if "weight" in changed_sets:
            out["weight_updated"].append(ds)
        if day < today and _recovery_changed(old_sd, new_sd):
            try:
                generate_daily(session, day, settings, sync_errors=sync.errors)
                out["reports_regenerated"].append(ds)
            except Exception as e:  # noqa: BLE001
                logger.warning("滚动刷新重生成日报失败 %s: %s", day, e)

    if out["refreshed_days"] or out["errors"]:
        safe_audit(
            session, settings, ref=f"rollingHealth:{today.isoformat()}",
            detail={
                "since": out["since"], "until": out["until"],
                "refreshed_days": out["refreshed_days"], "weight_updated": out["weight_updated"],
                "reports_regenerated": out["reports_regenerated"], "errors": out["errors"][:20],
            },
            logger=logger, label="写滚动健康刷新审计",
        )
    logger.info(
        "滚动健康刷新 %s~%s: checked=%d refreshed=%d weight=%d regen=%d errors=%d",
        out["since"], out["until"], out["days_checked"], len(out["refreshed_days"]),
        len(out["weight_updated"]), len(out["reports_regenerated"]), len(out["errors"]),
    )
    return out
