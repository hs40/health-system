"""同步状态快照（本地 raw 覆盖 + 同步账本 + 最近云端校验）与校验失败通知。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlmodel import Session, select

from app.config import Settings
from app.db.models import SyncLedgerRow
from app.domain.dates import local_now
from app.schemas.enums import MessageCategory, MessageImportance
from app.services.notify_service import send_message_once

REF_TYPE = "cloudVerify"
_FAIL_STATES = ("mismatch", "missing_local", "missing_remote")


def verification_message(
    session: Session, *, diff_total: int, report_path: str | None
) -> Any | None:
    """校验有差异时写入一条去重消息；无差异或同一报告已发过则返回 None。"""
    if diff_total <= 0:
        return None
    ref_id = (report_path or "").strip()
    body = (
        f"差异合计 {diff_total} 处。请打开运维台「数据同步状态」查看，"
        f"并运行 backend/scripts/verify_cloud.py 复核；报告：{ref_id or '未落盘'}"
    )
    return send_message_once(
        session,
        category=MessageCategory.NEED_ACTION,
        title="数据校验失败：本地与 Garmin 存在差异",
        body=body,
        ref_type=REF_TYPE,
        ref_id=ref_id,
        link="/ops",
        importance=MessageImportance.HIGH,
    )


def build_sync_status(raw_root: Path, settings: Settings | None = None) -> dict[str, Any]:
    """扫描本地 raw 目录覆盖情况（跳过以下划线开头的目录与无日期文件目录）。"""
    root = Path(raw_root)
    datasets: dict[str, dict[str, Any]] = {}
    if root.exists():
        for d in sorted(root.iterdir()):
            if not d.is_dir() or d.name.startswith("_"):
                continue
            files = [p for p in d.glob("*.json") if p.stem[:4].isdigit()]
            if files:
                datasets[d.name] = {"files": len(files), "latest": max(p.stem for p in files)}
    return {
        "generated_at": local_now(settings).replace(tzinfo=None).isoformat(timespec="seconds"),
        "datasets": datasets,
    }


def get_full_sync_status(session: Session, settings: Settings) -> dict[str, Any]:
    """汇总本地 raw 覆盖、同步账本统计与最近一次云端校验结果。"""
    status = build_sync_status(Path(settings.raw_data_dir) / "garmin", settings)
    ledger = session.exec(select(SyncLedgerRow)).all()
    status["sync_ledger"] = {
        "rows": len(ledger),
        "failed": sum(1 for r in ledger if r.state in _FAIL_STATES),
    }

    audit_dir = Path(settings.audit_dir)
    reports = sorted(audit_dir.glob("cloud-verify-*.json")) if audit_dir.exists() else []
    if not reports:
        status["last_verification"] = None
        return status

    latest = reports[-1]
    try:
        data = json.loads(latest.read_text(encoding="utf-8"))
        status["last_verification"] = {
            "report": latest.name,
            "generated_at": data.get("generated_at"),
            "diff": data.get("diff"),
        }
    except Exception:  # noqa: BLE001
        status["last_verification"] = {"report": latest.name, "error": "unreadable"}
    return status


__all__ = ["REF_TYPE", "build_sync_status", "get_full_sync_status", "verification_message"]
