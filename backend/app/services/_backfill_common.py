"""回填与同步服务共用的文件写入与容错审计工具。"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from sqlmodel import Session

from app.config import Settings
from app.schemas.enums import AuditCategory
from app.storage.audit_store import record as audit


def atomic_write_json(path: Path, payload: Any, *, indent: int | None = None) -> None:
    """原子写 JSON 文件（先写 .tmp 再 replace）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=indent), encoding="utf-8")
    tmp.replace(path)


def safe_audit(
    session: Session,
    settings: Settings,
    *,
    ref: str,
    detail: dict[str, Any],
    logger: logging.Logger,
    label: str,
    category: AuditCategory = AuditCategory.DATA_SOURCE,
) -> None:
    """best-effort 写审计记录，异常只记告警日志不阻断主链路。"""
    try:
        audit(session, category, ref=ref, detail=detail, audit_dir=settings.audit_dir)
    except Exception as exc:  # noqa: BLE001
        logger.warning("%s失败: %s", label, exc)
