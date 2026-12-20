"""审计层：审计事件双写（DB + JSONL）。"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from pathlib import Path

from sqlmodel import Session

from app.db.models import AuditEventRow
from app.domain.dates import local_today
from app.schemas.enums import AuditCategory
from app.storage._common import save_row


def _jsonl_path(audit_dir: Path, day: dt.date) -> Path:
    return audit_dir / f"{day.isoformat()}.jsonl"


def record(
    session: Session,
    category: AuditCategory,
    ref: str = "",
    detail: dict | None = None,
    *,
    audit_dir: Path | None = None,
    at: dt.datetime | None = None,
) -> str:
    """记录一条审计事件，返回事件 id。"""
    now = at or dt.datetime.now()
    event_id = uuid.uuid4().hex
    payload = detail or {}
    save_row(
        session,
        AuditEventRow(id=event_id, at=now, category=category.value, ref=ref, detail=payload),
        refresh=False,
    )
    if audit_dir is not None:
        p = _jsonl_path(audit_dir, now.date())
        p.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(
            {
                "id": event_id,
                "at": now.isoformat(),
                "category": category.value,
                "ref": ref,
                "detail": payload,
            },
            ensure_ascii=False,
        )
        with p.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    return event_id


def prune_audit_jsonl(
    audit_dir: Path, *, keep_days: int = 90, today: dt.date | None = None
) -> int:
    """清理超过 ``keep_days`` 天的审计 ``YYYY-MM-DD.jsonl`` 文件，返回删除数量。"""
    if not audit_dir.exists() or keep_days <= 0:
        return 0
    cutoff = (today or local_today()) - dt.timedelta(days=keep_days)
    removed = 0
    for p in audit_dir.glob("*.jsonl"):
        try:
            day = dt.date.fromisoformat(p.stem)
        except ValueError:
            continue
        if day < cutoff:
            p.unlink(missing_ok=True)
            removed += 1
    return removed
