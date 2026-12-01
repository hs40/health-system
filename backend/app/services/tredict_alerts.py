"""Tredict 同步心率核查与分级告警（消息中心 + 钉钉即时推送）。

从 ``tredict_sync_service.py`` 外提，保持服务层单文件在体量预算内，
并集中处理两类防回归能力：

1. **云端心率完整性核查**：本地 Garmin 活动有有效 ``averageHR``，但云端 Tredict
   ``summary.heartrate`` 缺失时立刻检出（消除 2026-11-26 ~ 11-29 静默剥离心率假绿）。
2. **分级告警**：消息中心写明行动指引（同日去重）；401 令牌休眠 / 403 隐私同意缺失 /
   云端心率丢失 / 健康上传错误等需人工介入的情形即时推钉钉（失败隔离，不阻断主流程）。
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Iterable, Mapping
from typing import Any

from sqlmodel import Session, select

from app.adapters.dingtalk import DingTalkClient
from app.config import Settings
from app.db.models import MessageRow
from app.schemas.enums import MessageCategory, MessageImportance
from app.services.notify_service import send_message

logger = logging.getLogger("hs.services.tredict_alerts")


def find_missing_hr_activities(
    activities: Mapping[str, Any],
    cloud_list: list[dict],
    outcomes: Iterable[Any],
) -> list[dict[str, Any]]:
    """检出「本地有有效平均心率、但云端 Tredict 缺失心率」的已匹配活动。

    只在云端条目确实带 ``summary`` 字典（即 ``extendedSummary=1``）时判定，
    避免非 extended 清单造成误报。
    """
    cloud_by_id: dict[str, dict] = {
        str(item["id"]): item
        for item in cloud_list
        if isinstance(item, dict) and item.get("id") is not None
    }
    missing: list[dict[str, Any]] = []
    for o in outcomes:
        gid = getattr(o, "garmin_id", None)
        tid = getattr(o, "tredict_id", None)
        if not gid or not tid:
            continue
        ref = activities.get(gid)
        local_hr = getattr(ref, "avg_hr", None) if ref is not None else None
        if not isinstance(local_hr, (int, float)) or local_hr <= 0:
            continue
        citem = cloud_by_id.get(str(tid))
        if not citem:
            continue
        summary = citem.get("summary")
        if not isinstance(summary, dict):
            continue
        cloud_hr = summary.get("heartrate")
        if isinstance(cloud_hr, (int, float)) and cloud_hr > 0:
            continue
        local_date = getattr(ref, "local_date", None)
        missing.append(
            {
                "activity_id": str(gid),
                "tredict_id": str(tid),
                "date": local_date.isoformat() if local_date else "",
                "name": str(getattr(ref, "name", "") or ""),
                "local_avg_hr": round(float(local_hr), 1),
            }
        )
    missing.sort(key=lambda x: (x["date"], x["activity_id"]))
    return missing


def classify_tredict_alert(result: dict[str, Any]) -> tuple[list[str], list[str]]:
    """把一次 ``run_tredict_sync`` 结果分类为 ``(消息中心原因, 钉钉推送原因)``。"""
    msg_reasons: list[str] = []
    dt_reasons: list[str] = []

    ha = result.get("health_access") or {}
    ha_kind = ha.get("kind")
    if ha_kind == "token_inactive":
        tip = "Tredict Token 已休眠（HTTP 401），请登录 Tredict 网页端重新激活"
        msg_reasons.append(tip)
        dt_reasons.append(tip)
    elif ha_kind == "consent_required":
        tip = (
            "Tredict 拒绝健康数据访问（HTTP 403，可能缺少健康数据隐私同意），"
            "已熔断活动上传以防心率丢失，请登录 Tredict 网页端确认权限"
        )
        msg_reasons.append(tip)
        dt_reasons.append(tip)

    a = result.get("activities") or {}
    if a.get("failed"):
        msg_reasons.append(f"活动上传失败 {len(a['failed'])} 条")
        if not a.get("uploaded"):
            dt_reasons.append(f"Tredict 活动整批上传失败 {len(a['failed'])} 条")
    if a.get("no_fit"):
        msg_reasons.append(f"缺 FIT {len(a['no_fit'])} 条")
    if a.get("meta_failed"):
        msg_reasons.append(f"补 notes 失败 {len(a['meta_failed'])} 条")

    v = result.get("verify") or {}
    if v.get("only_garmin"):
        msg_reasons.append(f"覆盖仍缺 {len(v['only_garmin'])} 条")
    if v.get("pending_cloud_index"):
        msg_reasons.append(
            f"已上传但云端尚未索引 {len(v['pending_cloud_index'])} 条（待复核）"
        )
    missing_hr = v.get("missing_hr") or []
    if missing_hr:
        sample = missing_hr[-1]
        tip = (
            f"云端活动缺失心率 {len(missing_hr)} 条"
            f"（最近：{sample.get('date')} {sample.get('name')}，"
            f"本地均心 {sample.get('local_avg_hr')}）"
        )
        msg_reasons.append(tip)
        dt_reasons.append(tip)

    h = result.get("health") or {}
    if h.get("errors"):
        tip = f"健康上传错误 {len(h['errors'])} 项"
        msg_reasons.append(tip)
        dt_reasons.append(tip)

    cv = result.get("cloud_verify") or {}
    h_diff = int(cv.get("health_diff") or 0)
    db_diff = int(cv.get("db_diff") or 0)
    if h_diff > 0:
        tip = f"健康数据三路校验存在 {h_diff} 处差异（报告：{cv.get('report_path') or '未落盘'}）"
        msg_reasons.append(tip)
        dt_reasons.append(tip)
    if db_diff > 0:
        tip = f"本地 raw 与数据库存在 {db_diff} 处不一致"
        msg_reasons.append(tip)
        dt_reasons.append(tip)

    hr = result.get("health_refresh") or {}
    if hr.get("errors"):
        msg_reasons.append(f"近 5 天健康刷新异常 {len(hr['errors'])} 项")

    errors = result.get("errors") or []
    if errors and ha_kind not in ("token_inactive", "consent_required"):
        msg_reasons.append(f"异常 {len(errors)} 项")
        joined = " ".join(str(e).lower() for e in errors)
        if any(k in joined for k in ("401", "403", "unauthorized", "forbidden", "consent")):
            dt_reasons.append(f"Tredict 鉴权/权限异常：{errors[0]}")

    return msg_reasons, dt_reasons


def _send_dingtalk(settings: Settings, reasons: list[str], today: dt.date) -> bool:
    """把严重原因推到钉钉；未配置 webhook 则跳过；失败只记日志、不抛。"""
    try:
        client = DingTalkClient(settings)
        if not client.enabled:
            return False
        body_lines = [f"### Tredict 同步告警 · {today.isoformat()}"]
        body_lines.extend(f"- {r}" for r in reasons)
        client.send_markdown("Tredict 同步告警", "\n".join(body_lines))
        return True
    except Exception as e:  # noqa: BLE001 — 钉钉告警失败绝不阻断主流程
        logger.warning("Tredict 钉钉告警推送失败：%s", e)
        return False


def emit_tredict_alerts(
    session: Session,
    settings: Settings,
    result: dict[str, Any],
    today: dt.date,
    *,
    entity_ref: str = "tredictSync",
) -> None:
    """失败或校验异常 → 消息中心（同日去重）+ 严重情形即时推钉钉。"""
    msg_reasons, dt_reasons = classify_tredict_alert(result)
    if not msg_reasons:
        return

    ref_id = f"{entity_ref}:{today.isoformat()}"
    already_notified = False
    try:
        exists = session.exec(
            select(MessageRow).where(
                MessageRow.ref_type == entity_ref, MessageRow.ref_id == ref_id
            )
        ).first()
        if exists is not None:
            already_notified = True
        else:
            send_message(
                session,
                category=MessageCategory.NEED_ACTION,
                title="Tredict 同步异常",
                body="；".join(msg_reasons) + "。请查看运维台 audit 与容器日志。",
                ref_type=entity_ref,
                ref_id=ref_id,
                link="/ops",
                importance=MessageImportance.HIGH,
            )
    except Exception as e:  # noqa: BLE001
        logger.error("写告警失败：%s", e)

    # 同日去重：已发过当日告警时不重复推钉钉，避免人工多次触发刷屏
    if dt_reasons and not already_notified:
        _send_dingtalk(settings, dt_reasons, today)
