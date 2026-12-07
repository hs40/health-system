"""近 N 天健康数据滚动刷新与延迟自愈回补（2026-11-30）。

背景
----
1. **11-13 / 11-20 故障**：当天 07:30 ~ 12:00 手表未同步到 Garmin Connect 时，睡眠与
   HRV 落盘为空占位；12:00 兜底后系统永不再补拉。
2. **10-28 ~ 11-30 全面失真（根源 R-1）**：迁入 NAS 单容器后，旧 PC 端
   ``scripts/pull_garmin_health.py`` 的「5 天滚动刷新」从未进容器。07:30 ``daily``
   只拉一次当天早晨残缺快照即冻结，导致 07:30 后称的体重漏拉、全天步数停在个位数、
   ``daily_summary.maxHeartRate`` 远低于同日运动峰值，并连锁把残缺数据传给 Tredict。

两层保障
--------
- ``backfill_recent_incomplete_health``：07:30 首跑快速扫描近 4 日缺睡眠/HRV 的日期自愈
  （常态 0 次额外 Garmin 请求）；
- ``refresh_rolling_health``：23:00 ``tredict_sync`` 前对最近 5 天（含当天）的 6 个
  核心健康集（``ROLLING_HEALTH_DATASETS``）做滚动窗口刷新 → 标准化入库；同时支持
  受控历史区间回补（``force=True``，旧版仍全量留痕 ``_superseded/``）。
"""

from __future__ import annotations

import datetime as dt
import logging
from pathlib import Path
from typing import Any

from sqlmodel import Session

from app.adapters.garmin import (
    RAW_REFRESH_WINDOW_DAYS,
    ROLLING_HEALTH_DATASETS,
    GarminAdapter,
)
from app.config import Settings
from app.schemas.domain import StandardDaily
from app.schemas.enums import AuditCategory
from app.services.intraday_wellness_service import extract_and_save_wellness_zip
from app.services.report_service import generate_daily
from app.storage.audit_store import record as audit
from app.storage.standard_store import get_standard, upsert_standard

logger = logging.getLogger("hs.services.health_backfill")


def _is_incomplete(sd: StandardDaily | None) -> bool:
    """缺少睡眠时长或夜间 HRV 任一项即视为不完整。"""
    if sd is None:
        return True
    return sd.sleep_duration_sec is None or sd.hrv_last_night_avg is None


def _improved(old: StandardDaily | None, new: StandardDaily) -> bool:
    """确认刷新后确实补到了原本缺失的关键健康字段（避免空刷新重写日报）。"""
    if old is None:
        return any(
            v is not None
            for v in (
                new.sleep_duration_sec,
                new.hrv_last_night_avg,
                new.resting_heart_rate,
            )
        )
    return (
        (old.sleep_duration_sec is None and new.sleep_duration_sec is not None)
        or (old.hrv_last_night_avg is None and new.hrv_last_night_avg is not None)
        or (old.resting_heart_rate is None and new.resting_heart_rate is not None)
    )


def _recovery_changed(old: StandardDaily | None, new: StandardDaily) -> bool:
    """判断关键恢复/安全字段（睡眠、HRV、静息心率）是否补齐或发生变化。

    步数/体重/最高心率等日内累积指标刷新时只需更新 ``standard_daily``，
    不应无故重写历史日报版本与历史 AI 点评；仅当关键恢复指标变化时才重算日报。
    """
    if old is None:
        return _improved(None, new)
    return (
        old.sleep_duration_sec != new.sleep_duration_sec
        or old.hrv_last_night_avg != new.hrv_last_night_avg
        or old.resting_heart_rate != new.resting_heart_rate
    )


def backfill_recent_incomplete_health(
    session: Session,
    adapter: GarminAdapter,
    today: dt.date,
    settings: Settings,
    *,
    window_days: int = RAW_REFRESH_WINDOW_DAYS,
) -> list[dt.date]:
    """扫描最近 ``window_days - 1`` 个历史日，对不完整健康数据执行延迟自愈回补。

    返回确实补齐并重算日报的日期列表；单日异常局部吸收。
    """
    repaired: list[dt.date] = []
    for offset in range(1, max(1, window_days)):
        day = today - dt.timedelta(days=offset)
        old_sd = get_standard(session, day)
        if not _is_incomplete(old_sd):
            continue
        try:
            sync, _changed = adapter.refresh_day(day, window_days=window_days)
        except Exception as e:  # noqa: BLE001 — 单日失败不阻断其余天或主流程
            logger.warning("健康数据延迟回补 %s 刷新失败: %s", day, e)
            continue
        try:
            new_sd = adapter.standardize(day)
        except Exception as e:  # noqa: BLE001
            logger.warning("健康数据延迟回补 %s 标准化失败: %s", day, e)
            continue
        if not _improved(old_sd, new_sd):
            continue

        upsert_standard(session, new_sd)
        try:
            generate_daily(session, day, settings, sync_errors=sync.errors)
        except Exception as e:  # noqa: BLE001 — 日报刷新失败不丢已入库的标准数据
            logger.warning("健康数据延迟回补 %s 重生成日报失败: %s", day, e)

        try:
            audit(
                session,
                AuditCategory.DATA_SOURCE,
                ref=f"healthBackfill:{day.isoformat()}",
                detail={
                    "date": day.isoformat(),
                    "sleep_duration_sec": new_sd.sleep_duration_sec,
                    "hrv_last_night_avg": new_sd.hrv_last_night_avg,
                    "resting_heart_rate": new_sd.resting_heart_rate,
                },
                audit_dir=settings.audit_dir,
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("写健康回补审计失败 %s: %s", day, e)

        logger.info(
            "健康数据延迟回补成功 %s: sleep=%s hrv=%s rhr=%s",
            day,
            new_sd.sleep_duration_sec,
            new_sd.hrv_last_night_avg,
            new_sd.resting_heart_rate,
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
    """滚动刷新最近 ``window_days`` 天（或指定 ``since..until``）的 Garmin 核心健康集。

    供 23:00 ``tredict_sync`` 前刷新全天定稿（体重/全天步数/全天最高心率等），
    也供运维端点 ``POST /api/ops/backfill-health`` 一次性修复历史残缺快照。
    所有覆盖均通过 ``adapter.refresh_day`` 落盘并自动留痕 ``_superseded/``。
    """
    end = until or today
    start = since or (end - dt.timedelta(days=max(window_days, 1) - 1))
    if start > end:
        raise ValueError(f"起始日期 {start} 晚于结束日期 {end}")

    days = [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]
    if force:
        effective_window = max(window_days, (dt.date.today() - start).days + 2, len(days) + 1)
    else:
        effective_window = window_days

    out: dict[str, Any] = {
        "since": start.isoformat(),
        "until": end.isoformat(),
        "window_days": effective_window,
        "days_checked": len(days),
        "refreshed_days": [],
        "weight_updated": [],
        "wellness_updated": [],
        "reports_regenerated": [],
        "errors": [],
    }
    derived_wellness_dir = Path(settings.raw_data_dir).parent / "derived" / "intraday_wellness"

    for day in days:
        old_sd = get_standard(session, day)
        try:
            sync, _changed = adapter.refresh_day(
                day, window_days=effective_window, datasets=datasets
            )
        except Exception as e:  # noqa: BLE001 — 单日异常局部吸收
            msg = f"{day.isoformat()}: {type(e).__name__}: {e}"
            out["errors"].append(msg)
            logger.warning("滚动健康刷新异常 %s", msg)
            continue

        if include_wellness and hasattr(adapter, "refresh_health_snapshot"):
            try:
                w_state = adapter.refresh_health_snapshot(
                    day, window_days=effective_window, force=force, today=today
                )
                if w_state in ("written", "superseded"):
                    out["wellness_updated"].append(day.isoformat())
                    zp = (
                        Path(settings.raw_data_dir)
                        / "garmin"
                        / "health_snapshot"
                        / f"{day.isoformat()}.zip"
                    )
                    extract_and_save_wellness_zip(zp, derived_wellness_dir, day, force=True)
            except Exception as e:  # noqa: BLE001 — 逐分钟快照失败不阻断核心健康刷新
                msg = f"{day.isoformat()}/health_snapshot: {type(e).__name__}: {e}"
                out["errors"].append(msg)
                logger.warning("滚动刷新 health_snapshot 异常 %s", msg)

        for ds_name, err in (sync.errors or {}).items():
            out["errors"].append(f"{day.isoformat()}/{ds_name}: {err}")

        changed_sets = set(sync.written) | set(sync.superseded)
        if not changed_sets and old_sd is not None:
            continue

        try:
            new_sd = adapter.standardize(day)
        except Exception as e:  # noqa: BLE001
            msg = f"{day.isoformat()}/standardize: {type(e).__name__}: {e}"
            out["errors"].append(msg)
            logger.warning("滚动健康标准化失败 %s", msg)
            continue

        upsert_standard(session, new_sd)
        out["refreshed_days"].append(day.isoformat())
        if "weight" in changed_sets:
            out["weight_updated"].append(day.isoformat())

        if day < today and _recovery_changed(old_sd, new_sd):
            try:
                generate_daily(session, day, settings, sync_errors=sync.errors)
                out["reports_regenerated"].append(day.isoformat())
            except Exception as e:  # noqa: BLE001
                logger.warning("滚动刷新重生成日报失败 %s: %s", day, e)

    if out["refreshed_days"] or out["errors"]:
        try:
            audit(
                session,
                AuditCategory.DATA_SOURCE,
                ref=f"rollingHealth:{today.isoformat()}",
                detail={
                    "since": out["since"],
                    "until": out["until"],
                    "refreshed_days": out["refreshed_days"],
                    "weight_updated": out["weight_updated"],
                    "reports_regenerated": out["reports_regenerated"],
                    "errors": out["errors"][:20],
                },
                audit_dir=settings.audit_dir,
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("写滚动健康刷新审计失败: %s", e)

    logger.info(
        "滚动健康刷新 %s~%s: checked=%d refreshed=%d weight=%d regen=%d errors=%d",
        out["since"],
        out["until"],
        out["days_checked"],
        len(out["refreshed_days"]),
        len(out["weight_updated"]),
        len(out["reports_regenerated"]),
        len(out["errors"]),
    )
    return out
