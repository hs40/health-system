"""日流水线：Garmin 同步 → 标准化入库 → 日报生成。"""

from __future__ import annotations

import datetime as dt
import logging

from sqlmodel import Session

from app.adapters.garmin import GarminAdapter, GarminSyncResult
from app.config import Settings
from app.errors import AppError
from app.schemas.domain import DailyReport
from app.schemas.enums import AuditCategory
from app.services.health_backfill import backfill_recent_incomplete_health
from app.services.report_service import generate_daily, recompute_day_load, refresh_acwr
from app.storage.audit_store import record as audit
from app.storage.derived_store import load_range
from app.storage.standard_store import upsert_standard

logger = logging.getLogger("hs.daily")


def _ensure_previous_day_activities(
    session: Session, adapter: GarminAdapter, day: dt.date, settings: Settings
) -> bool:
    """幂等补齐前一日 activities raw 与 training_load，返回是否补算了负荷。"""
    y = day - dt.timedelta(days=1)
    try:
        raw = adapter.read_raw("activities", y)
    except AppError:
        return False

    if raw is None:
        result = adapter.sync_day(y, datasets=["activities"])
        if result.errors:
            logger.warning("回补前一日 activities %s 失败: %s", y, result.errors.get("activities"))
            return False
        logger.info(
            "回补前一日 activities %s: status=%s written=%d", y, result.status, len(result.written)
        )
        try:
            raw = adapter.read_raw("activities", y)
        except AppError:
            return False

    if not raw:
        return False
    existing = load_range(session, y, y)
    raw_count = len(raw) if isinstance(raw, list) else 1
    if existing:
        prev = existing[0]
        prev_sport_count = len(prev.by_sport or {})
        if raw_count <= prev_sport_count and float(prev.combined or 0.0) > 0.0:
            return False
    new_load = recompute_day_load(session, y, settings)
    if new_load is None:
        return False
    refresh_acwr(session, y)
    if existing:
        prev = existing[0]
        if (
            abs(float(new_load.combined or 0.0) - float(prev.combined or 0.0)) <= 1e-6
            and (new_load.by_sport or {}) == (prev.by_sport or {})
        ):
            return False
    return True


def sync_daily(
    session: Session, day: dt.date, settings: Settings, *, refresh: bool = False
) -> GarminSyncResult:
    """同步 + 标准化 + 入库（不生成日报）；refresh=True 时走滚动窗口覆盖占位记录。"""
    adapter = GarminAdapter(settings)
    sync = adapter.refresh_day(day)[0] if refresh else adapter.sync_day(day)
    _ensure_previous_day_activities(session, adapter, day, settings)
    if not refresh:
        backfill_recent_incomplete_health(session, adapter, day, settings)

    audit(
        session,
        AuditCategory.DATA_SOURCE,
        ref=day.isoformat(),
        detail={
            "source": "garmin",
            "status": sync.status,
            "written": sync.written,
            "skipped": sync.skipped,
            "missing": sync.missing,
            "errors": sync.errors,
        },
        audit_dir=settings.audit_dir,
    )
    upsert_standard(session, adapter.standardize(day))
    return sync


def generate_report(
    session: Session,
    day: dt.date,
    settings: Settings,
    *,
    sync_errors: dict[str, str] | None = None,
) -> DailyReport:
    """生成并落库日报。"""
    return generate_daily(session, day, settings, sync_errors=sync_errors)


def run_daily(
    session: Session, day: dt.date, settings: Settings, *, refresh: bool = False
) -> tuple[GarminSyncResult, DailyReport]:
    """执行单日端到端流水线（同步 + 始终生成日报）。"""
    sync = sync_daily(session, day, settings, refresh=refresh)
    return sync, generate_report(session, day, settings, sync_errors=sync.errors)
