"""任务状态机：幂等登记、状态流转、重试判定与重算僵尸任务收割。"""

from __future__ import annotations

import datetime as dt
import uuid
from pathlib import Path

from sqlmodel import Session, select

from app.db.models import TaskRunRow
from app.schemas.domain import TaskError
from app.schemas.enums import AuditCategory, ErrorCode, TaskStatus, TaskType
from app.storage._common import save_row
from app.storage.audit_store import record as audit

SAFE_RETRY_STATUSES = {TaskStatus.FAILED, TaskStatus.RETRY}
GUARDED_STATUSES = {TaskStatus.UNKNOWN}

RECOMPUTE_TYPE = TaskType.RECOMPUTE.value
RUNNING_STATUSES = {TaskStatus.RETRY.value}
STALE_TASK_AFTER = dt.timedelta(hours=6)


def new_id() -> str:
    return uuid.uuid4().hex


def find_by_key(session: Session, idempotency_key: str) -> TaskRunRow | None:
    return session.exec(
        select(TaskRunRow)
        .where(TaskRunRow.idempotency_key == idempotency_key)
        .order_by(TaskRunRow.started_at.desc())  # type: ignore[attr-defined]
    ).first()


def begin(
    session: Session, task_type: TaskType, idempotency_key: str, *, checkpoint: str | None = None
) -> TaskRunRow:
    """开始一次任务；同幂等键已存在则复用并累加尝试次数。"""
    existing = find_by_key(session, idempotency_key)
    if existing is not None:
        existing.attempts += 1
        existing.status = TaskStatus.RETRY.value
        existing.started_at = dt.datetime.now()
        existing.finished_at = None
        if checkpoint:
            existing.checkpoint = checkpoint
        return save_row(session, existing)

    return save_row(
        session,
        TaskRunRow(
            id=new_id(),
            task_type=task_type.value,
            idempotency_key=idempotency_key,
            status=TaskStatus.RETRY.value,
            started_at=dt.datetime.now(),
            attempts=1,
            checkpoint=checkpoint,
            error={},
        ),
    )


def finish(
    session: Session,
    task_id: str,
    status: TaskStatus,
    *,
    error: TaskError | None = None,
    checkpoint: str | None = None,
) -> TaskRunRow:
    row = session.get(TaskRunRow, task_id)
    if row is None:
        raise KeyError(f"任务不存在: {task_id}")
    row.status = status.value
    row.finished_at = dt.datetime.now()
    if error is not None:
        row.error = error.model_dump(mode="json")
    if checkpoint:
        row.checkpoint = checkpoint
    return save_row(session, row)


def may_retry(session: Session, idempotency_key: str) -> tuple[bool, str]:
    """判断幂等键是否可直接重试（``unknown`` 需先回读，返回 ``False``）。"""
    row = find_by_key(session, idempotency_key)
    if row is None:
        return True, "无历史任务"
    status = TaskStatus(row.status)
    if status == TaskStatus.SUCCESS:
        return False, "已完成，无需重试（幂等）"
    if status in GUARDED_STATUSES:
        return False, "上次执行结果未知，须先回读外部真实状态后再决定"
    if status in SAFE_RETRY_STATUSES or status == TaskStatus.PARTIAL:
        return True, "可安全重试"
    return False, f"状态 {status.value} 不可重试"


def running_recompute_task(session: Session) -> TaskRunRow | None:
    """查询执行中的重算任务（纯读，不收割僵尸）。"""
    return session.exec(
        select(TaskRunRow)
        .where(
            TaskRunRow.task_type == RECOMPUTE_TYPE,
            TaskRunRow.status.in_(sorted(RUNNING_STATUSES)),  # type: ignore[attr-defined]
        )
        .order_by(TaskRunRow.started_at.desc())  # type: ignore[attr-defined]
    ).first()


def blocking_recompute_task(
    session: Session,
    *,
    audit_dir: Path | None = None,
    stale_after: dt.timedelta = STALE_TASK_AFTER,
) -> TaskRunRow | None:
    """判定是否存在阻塞中的重算任务：超时僵尸任务自动标记 failed 并审计。"""
    resolved_audit_dir = audit_dir
    while True:
        running = running_recompute_task(session)
        if running is None:
            return None
        now = dt.datetime.now()
        if now - running.started_at < stale_after:
            return running

        age_h = (now - running.started_at).total_seconds() / 3600.0
        message = (
            f"重算任务启动 {age_h:.1f} 小时后仍无终态，判定进程已死，"
            f"按僵尸任务终止（checkpoint={running.checkpoint}）"
        )
        finish(
            session,
            running.id,
            TaskStatus.FAILED,
            error=TaskError(code=ErrorCode.EXTERNAL_TIMEOUT.value, message=message),
        )
        if resolved_audit_dir is None:
            from app.config import get_settings

            resolved_audit_dir = get_settings().audit_dir
        audit(
            session,
            AuditCategory.TASK,
            ref=running.id,
            detail={
                "reason": "stale_recompute",
                "age_hours": round(age_h, 2),
                "checkpoint": running.checkpoint,
            },
            audit_dir=resolved_audit_dir,
        )
