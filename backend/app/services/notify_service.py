"""消息通知服务（策略变更通知、列表筛选、已读/已解决分离、清理）。"""

from __future__ import annotations

import datetime as dt
import uuid

from sqlmodel import Session, select

from app.db.models import MessageRow
from app.schemas.domain import Message
from app.schemas.enums import MessageCategory, MessageImportance, NotifyStatus

_CHANGE_TYPE_LABELS = {
    "aiOptimize": "AI 优化产生新版本",
    "autoRollback": "系统自动回退产生新版本",
    "manualRestore": "用户手动恢复产生新版本",
}


def _to_domain(row: MessageRow) -> Message:
    return Message(
        message_id=row.message_id, at=row.at, category=MessageCategory(row.category),
        importance=MessageImportance(row.importance), title=row.title, body=row.body,
        ref_type=row.ref_type, ref_id=row.ref_id, link=row.link,
        is_read=row.is_read, is_resolved=row.is_resolved, send_status=row.send_status,
    )


def _save(session: Session, row: MessageRow) -> Message:
    session.add(row)
    session.commit()
    session.refresh(row)
    return _to_domain(row)


def send_message(
    session: Session, *, category: MessageCategory, title: str, body: str = "",
    ref_type: str = "", ref_id: str = "", link: str = "",
    importance: MessageImportance = MessageImportance.NORMAL, at: dt.datetime | None = None,
) -> Message:
    """落库一条系统消息（先以 pending 写入，本地落库即标记 sent）。"""
    row = MessageRow(
        message_id=uuid.uuid4().hex, at=at or dt.datetime.now(), category=category.value,
        importance=importance.value, title=title, body=body, ref_type=ref_type, ref_id=ref_id,
        link=link, is_read=False, is_resolved=False, send_status=NotifyStatus.PENDING.value,
    )
    _save(session, row)
    row.send_status = NotifyStatus.SENT.value
    return _save(session, row)


def send_message_once(
    session: Session, *, category: MessageCategory, title: str, body: str = "",
    ref_type: str, ref_id: str, link: str = "",
    importance: MessageImportance = MessageImportance.NORMAL, at: dt.datetime | None = None,
) -> Message | None:
    """按 (ref_type, ref_id) 去重发消息；若 ref_id 非空且已存在则返回 None。"""
    if ref_id and session.exec(
        select(MessageRow).where(MessageRow.ref_type == ref_type, MessageRow.ref_id == ref_id)
    ).first() is not None:
        return None
    return send_message(
        session, category=category, title=title, body=body, ref_type=ref_type,
        ref_id=ref_id, link=link, importance=importance, at=at,
    )


def notify_strategy_change(
    session: Session, *, change_type: str, version_number: str, version_id: str,
    event_id: str | None = None, reason: str = "", key_changes: str = "",
    success: bool = True, has_failure: bool = False, risk_state: str = "",
    needs_user_confirm: bool = False,
) -> Message:
    """策略版本变化时立即写入系统消息。"""
    del event_id
    type_label = _CHANGE_TYPE_LABELS.get(change_type, f"策略变化（{change_type}）")
    importance = (
        MessageImportance.HIGH if (has_failure or needs_user_confirm) else MessageImportance.NORMAL
    )
    lines = [
        f"事件类型：{type_label}",
        f"相关策略版本：{version_number}",
        f"变更原因：{reason or '（未提供）'}",
        f"关键变化概况：{key_changes or '（无显著变化）'}",
        f"执行结果：{'成功' if success else '失败'}",
        *(["存在失败或风险：是"] if has_failure else []),
        *([f"当前状态：{risk_state}"] if risk_state else []),
        *(["必要限制：等待用户确认后方可继续季节性策略优化"] if needs_user_confirm else []),
    ]
    return send_message(
        session, category=MessageCategory.STRATEGY_VERSION, importance=importance,
        title=f"{type_label}：{version_number}", body="\n".join(lines),
        ref_type="strategy_version", ref_id=version_id, link=f"/strategy/versions/{version_id}",
    )


def list_messages(
    session: Session, *, unread_only: bool = False, category: str | None = None,
    q: str | None = None, limit: int = 200,
) -> tuple[list[Message], int]:
    stmt = select(MessageRow)
    if unread_only:
        stmt = stmt.where(MessageRow.is_read == False)  # noqa: E712
    if category:
        stmt = stmt.where(MessageRow.category == category)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(MessageRow.title.like(like) | MessageRow.body.like(like))  # type: ignore[attr-defined]
    rows = session.exec(stmt.order_by(MessageRow.at.desc()).limit(limit)).all()  # type: ignore[attr-defined]
    unread = session.exec(select(MessageRow).where(MessageRow.is_read == False)).all()  # noqa: E712
    return [_to_domain(r) for r in rows], len(unread)


def _require(session: Session, message_id: str) -> MessageRow:
    if (row := session.get(MessageRow, message_id)) is None:
        raise KeyError(f"消息不存在: {message_id}")
    return row


def mark_read(session: Session, message_id: str) -> Message:
    row = _require(session, message_id)
    row.is_read = True
    return _save(session, row)


def mark_all_read(session: Session) -> int:
    rows = session.exec(select(MessageRow).where(MessageRow.is_read == False)).all()  # noqa: E712
    for r in rows:
        r.is_read = True
        session.add(r)
    session.commit()
    return len(rows)


def mark_resolved(session: Session, message_id: str) -> Message:
    row = _require(session, message_id)
    row.is_resolved = True
    return _save(session, row)


def delete_messages(session: Session, ids: list[str]) -> int:
    n = 0
    for mid in ids:
        if (row := session.get(MessageRow, mid)) is not None:
            session.delete(row)
            n += 1
    session.commit()
    return n
