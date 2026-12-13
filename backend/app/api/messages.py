"""系统消息接口：列表、已读、已解决与清理。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlmodel import Session

from app.db.session import get_session
from app.errors import AppError
from app.schemas.api import MessageDeleteRequest, MessageDeleteResponse, MessageListResponse
from app.schemas.domain import Message
from app.schemas.enums import ErrorCode
from app.services import notify_service

router = APIRouter(prefix="/messages", tags=["messages"])


@router.get("", response_model=MessageListResponse)
def list_messages(
    unreadOnly: bool = Query(default=False),  # noqa: N803
    category: str | None = Query(default=None),
    q: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    session: Session = Depends(get_session),
) -> MessageListResponse:
    items, unread = notify_service.list_messages(
        session, unread_only=unreadOnly, category=category, q=q, limit=limit
    )
    return MessageListResponse(items=items, unread_count=unread)


@router.post("/{message_id}/read", response_model=Message)
def mark_read(message_id: str, session: Session = Depends(get_session)) -> Message:
    """标记已读（不触发策略变化）。"""
    try:
        return notify_service.mark_read(session, message_id)
    except KeyError as exc:
        raise AppError(ErrorCode.NOT_FOUND, str(exc)) from exc


@router.post("/read-all")
def mark_all_read(session: Session = Depends(get_session)) -> dict:
    return {"updated": notify_service.mark_all_read(session)}


@router.post("/{message_id}/resolve", response_model=Message)
def mark_resolved(message_id: str, session: Session = Depends(get_session)) -> Message:
    """标记已解决（与已读分离）。"""
    try:
        return notify_service.mark_resolved(session, message_id)
    except KeyError as exc:
        raise AppError(ErrorCode.NOT_FOUND, str(exc)) from exc


@router.delete("", response_model=MessageDeleteResponse)
def delete_messages(
    payload: MessageDeleteRequest, session: Session = Depends(get_session)
) -> MessageDeleteResponse:
    """仅删除消息行（底层审计与故障记录不删）。"""
    return MessageDeleteResponse(deleted=notify_service.delete_messages(session, payload.ids))
