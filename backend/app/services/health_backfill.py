"""近 N 天不完整健康数据延迟自愈回补（2026-11-30）。

背景（2026-11-13 / 2026-11-20 真实故障）
----------------------------------------
当天 07:30 ~ 12:00 期间若手表尚未与手机同步到 Garmin Connect，睡眠与 HRV 会落盘为
全 null 空占位（或缺失）；12:00 到达兜底线后系统生成 ``quality=insufficient`` 日报，
此后永远不再重拉前几日的健康数据 —— 即使下午或次日手表已同步到 Garmin，本地与
Tredict 也会永久缺失该日睡眠与 HRV。

修复策略
--------
在每日 07:30 同步时，扫描 ``[today - (RAW_REFRESH_WINDOW_DAYS - 1), today - 1]``：
- 已有完整睡眠（``sleep_duration_sec``）且有 HRV（``hrv_last_night_avg``）的日期
  直接跳过（常态 **0 次额外 Garmin 请求**）；
- 缺失任一项的日期调用 ``adapter.refresh_day(d)``（严格受 5 天滚动窗口保护，旧版
  自动留痕 ``_superseded/``）；
- 若确实补到有效数据，重新标准化入库并刷新该日日报；单日失败局部容错，绝不阻断主流程。
"""

from __future__ import annotations

import datetime as dt
import logging

from sqlmodel import Session

from app.adapters.garmin import RAW_REFRESH_WINDOW_DAYS, GarminAdapter
from app.config import Settings
from app.schemas.domain import StandardDaily
from app.schemas.enums import AuditCategory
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
