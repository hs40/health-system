"""Tredict 活动镜像全量对账与自生成指标容器化同步（2026-11-30）。

根治两项长期数据漂移：
1. **R-4（镜像表漂移）**：原 ``_upsert_cloud_mirror`` 只增不删、从不更新已有行、
   也从未回填 ``matched_garmin_id``，导致云端删除活动后库内残留僵尸行、新活动长期
   处于 ``unmatched`` 状态。``reconcile_cloud_mirror`` 以云端清单为事实做增/改/删
   全量对齐，并统一回填匹配结果。
2. **R-5（``tredict_generated`` 停更）**：``scripts/pull_tredict_generated.py`` 未进容器，
   自 2026-10-26 停更。``sync_tredict_generated`` 把 ``efforts`` / ``capacity`` /
   ``zones`` 的增量拉取迁入容器内服务，单接口容错不阻断主流程。
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Mapping
from typing import Any

from sqlmodel import Session, select

from app.adapters.tredict import parse_utc_iso
from app.db.models import TredictActivityRow, TredictGeneratedRow
from app.domain.hashing import canonical_sha256
from app.domain.matching import GarminRef, TredictRef, match_activities
from app.storage import tredict_store as gen

logger = logging.getLogger("hs.services.tredict_mirror")

MAX_EFFORT_LOOKBACK_DAYS = 90


def _build_match_map(
    activities: Mapping[str, Any], cloud_list: list[dict]
) -> dict[str, tuple[str | None, str]]:
    """计算 ``tredict_id -> (garmin_id, confidence)`` 映射。"""
    grefs = [
        GarminRef(
            activity_id=r.activity_id,
            start_utc=r.start_utc,
            activity_type=r.activity_type,
            duration_sec=float(r.duration_sec) if r.duration_sec else None,
        )
        for r in activities.values()
        if getattr(r, "start_utc", None) is not None
    ]
    trefs: list[TredictRef] = []
    for item in cloud_list:
        if not isinstance(item, dict) or item.get("id") is None:
            continue
        start = parse_utc_iso(item.get("date"))
        if start is None:
            continue
        summary = item.get("summary") or {}
        trefs.append(
            TredictRef(
                tredict_id=str(item["id"]),
                start_utc=start,
                sport_type=str(item.get("sportType") or ""),
                sub_sport_type=str(item.get("subSportType") or ""),
                duration_sec=summary.get("duration"),
                duration_total_sec=summary.get("durationTotal"),
            )
        )
    outcomes = match_activities(grefs, trefs)
    return {
        str(o.tredict_id): (str(o.garmin_id) if o.garmin_id else None, str(o.confidence))
        for o in outcomes
        if o.tredict_id
    }


def reconcile_cloud_mirror(
    session: Session,
    cloud_list: list[dict],
    activities: Mapping[str, Any] | None = None,
) -> dict[str, int]:
    """全量对账 ``tredict_activity`` 镜像：新增、删僵尸、补齐匹配（不覆盖已有快照字段）。

    保留既有契约：已存在行不重写 ``title`` / ``duration`` / ``payload_sha256`` 等快照字段
    （避免与详情 backfill 口径互相覆盖）；只负责清理云端已删僵尸行与回填
    ``matched_garmin_id`` / ``match_confidence``。
    """
    stats = {"inserted": 0, "updated": 0, "deleted": 0, "matched": 0, "unmatched": 0}
    match_map = _build_match_map(activities or {}, cloud_list)

    existing_rows = {
        str(r.tredict_id): r for r in session.exec(select(TredictActivityRow)).all()
    }
    cloud_ids: set[str] = set()

    for item in cloud_list:
        if not isinstance(item, dict) or item.get("id") is None:
            continue
        tid = str(item["id"])
        cloud_ids.add(tid)
        gid, conf = match_map.get(tid, (None, "none"))
        try:
            cur = existing_rows.get(tid)
            if cur is None:
                ref = gen.to_tredict_ref(tid, item)
                if ref is None:
                    continue
                fresh = gen.build_row(tid, item, canonical_sha256(item), ref)
                fresh.matched_garmin_id = gid
                fresh.match_confidence = conf
                session.add(fresh)
                existing_rows[tid] = fresh
                stats["inserted"] += 1
                continue

            if activities and (
                cur.matched_garmin_id != gid or cur.match_confidence != conf
            ):
                cur.matched_garmin_id = gid
                cur.match_confidence = conf
                session.add(cur)
                stats["updated"] += 1
        except Exception as e:  # noqa: BLE001 — 单条镜像写入异常不阻断其余
            logger.warning("镜像对账跳过 %s：%s", tid, e)

    # 清理云端已删除的僵尸旧行
    for tid, row in list(existing_rows.items()):
        if tid not in cloud_ids:
            try:
                session.delete(row)
                del existing_rows[tid]
                stats["deleted"] += 1
            except Exception as e:  # noqa: BLE001
                logger.warning("清理僵尸镜像失败 %s：%s", tid, e)

    for row in existing_rows.values():
        if row.matched_garmin_id:
            stats["matched"] += 1
        else:
            stats["unmatched"] += 1
    return stats


def _flatten_capacity(raw: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for sport, revisions in (raw or {}).items():
        for rev in revisions or []:
            if not isinstance(rev, dict) or not rev.get("timestamp"):
                continue
            out[f"{sport}|{rev['timestamp']}"] = {"sportType": sport, **rev}
    return out


def _flatten_zones(raw: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for sport, by_type in (raw or {}).items():
        for zone_type, by_ts in (by_type or {}).items():
            for ts, bands in (by_ts or {}).items():
                out[f"{sport}|{zone_type}|{ts}"] = {
                    "sportType": sport,
                    "zoneType": zone_type,
                    "timestamp": ts,
                    "bands": bands,
                }
    return out


def _effort_since(session: Session, today: dt.date, lookback_days: int) -> dt.date:
    """确定 ``efforts`` 增量起点：默认近 ``lookback_days`` 天，长期停更时自动接续上次。"""
    default_since = today - dt.timedelta(days=max(1, lookback_days))
    keys = session.exec(
        select(TredictGeneratedRow.entity_key).where(
            TredictGeneratedRow.entity == gen.ENTITY_EFFORT
        )
    ).all()
    parsed: list[dt.date] = []
    for k in keys:
        if isinstance(k, str) and len(k) == 8 and k.isdigit():
            try:
                parsed.append(dt.date(int(k[:4]), int(k[4:6]), int(k[6:8])))
            except ValueError:
                continue
    if not parsed:
        return default_since
    last_day = max(parsed)
    floor = today - dt.timedelta(days=MAX_EFFORT_LOOKBACK_DAYS)
    return max(floor, min(default_since, last_day))


def sync_tredict_generated(
    session: Session,
    tredict: Any,
    today: dt.date,
    *,
    lookback_days: int = 14,
) -> dict[str, Any]:
    """容器内增量拉取 Tredict 自生成数据（``effort`` / ``capacity`` / ``zones``）。

    若注入的是极简测试替身（未实现对应 ``fetch_*`` 方法），则静默跳过对应项。
    """
    stats: dict[str, Any] = {
        "effort": {"insert": 0, "update": 0, "same": 0},
        "capacity": {"insert": 0, "update": 0, "same": 0},
        "zones": {"insert": 0, "update": 0, "same": 0},
        "errors": [],
    }

    fetch_efforts = getattr(tredict, "fetch_efforts", None)
    if callable(fetch_efforts):
        try:
            since = _effort_since(session, today, lookback_days)
            efforts_raw = fetch_efforts(since=since, until=today) or {}
            for day_key, vals in efforts_raw.items():
                kind = gen.upsert_generated(
                    session,
                    gen.ENTITY_EFFORT,
                    str(day_key),
                    {"date": str(day_key), "efforts": vals},
                )
                stats["effort"][kind] += 1
        except Exception as e:  # noqa: BLE001
            stats["errors"].append(f"effort: {type(e).__name__}: {e}")
            logger.warning("拉取 Tredict efforts 失败：%s", e)

    fetch_capacity = getattr(tredict, "fetch_capacity", None)
    if callable(fetch_capacity):
        try:
            for k, v in _flatten_capacity(fetch_capacity() or {}).items():
                kind = gen.upsert_generated(session, gen.ENTITY_CAPACITY, k, v)
                stats["capacity"][kind] += 1
        except Exception as e:  # noqa: BLE001
            stats["errors"].append(f"capacity: {type(e).__name__}: {e}")
            logger.warning("拉取 Tredict capacity 失败：%s", e)

    fetch_zones = getattr(tredict, "fetch_zones", None)
    if callable(fetch_zones):
        try:
            for k, v in _flatten_zones(fetch_zones() or {}).items():
                kind = gen.upsert_generated(session, gen.ENTITY_ZONES, k, v)
                stats["zones"][kind] += 1
        except Exception as e:  # noqa: BLE001
            stats["errors"].append(f"zones: {type(e).__name__}: {e}")
            logger.warning("拉取 Tredict zones 失败：%s", e)

    return stats
