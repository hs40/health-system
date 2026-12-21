"""计划服务 · Garmin 课程上传/排期/回读（安全约束：高风险或禁传时绝不上传）。"""

from __future__ import annotations

import datetime as dt
import logging

from sqlmodel import Session

from app.adapters.garmin import GarminAdapter
from app.config import Settings
from app.db.models import TrainingSessionRow
from app.domain.prescription import to_garmin_workout
from app.errors import AppError
from app.schemas.api import UploadResult
from app.schemas.domain import TaskError, TrainingSession
from app.schemas.enums import AuditCategory, ErrorCode, SessionStatus, TaskStatus, TaskType
from app.storage import task_state
from app.storage.audit_store import record as audit

logger = logging.getLogger("hs.services.plan")


def _idem(session_id: str) -> str:
    return f"garmin:plan:{session_id}"


def _require_session(
    session: Session, session_id: str
) -> tuple[TrainingSessionRow, TrainingSession]:
    if (row := session.get(TrainingSessionRow, session_id)) is None:
        raise AppError(ErrorCode.NOT_FOUND, f"训练处方不存在: {session_id}")
    return row, TrainingSession(**row.payload)


def _garmin_workout_name(ts: TrainingSession) -> str:
    mmdd, name = ts.date.strftime("%m%d"), ts.name.strip()
    if name.startswith(mmdd) or name.startswith(f"调整{mmdd}"):
        return name
    return f"调整{mmdd}-{name[2:].lstrip('-')}" if name.startswith("调整") else f"{mmdd}-{name}"


def upload_session(
    session: Session, session_id: str, settings: Settings,
    *, schedule: bool = False, force_update: bool = False,
) -> UploadResult:
    """上传（或更新）课程；默认只进课程库、不排期、绝不删除旧课程。"""
    row, ts = _require_session(session, session_id)
    if ts.status == SessionStatus.SKIPPED:
        return UploadResult(session_id=session_id, status="skipped", message="该处方已被跳过")
    if not ts.upload_allowed:
        return UploadResult(
            session_id=session_id, status="blocked", message="恢复日计划仅本地可见，不上传 Garmin"
        )
    may, reason = task_state.may_retry(session, _idem(session_id))
    if not may and not (force_update and row.garmin_workout_id):
        return UploadResult(
            session_id=session_id, status="uploaded" if row.garmin_workout_id else "unknown",
            garmin_workout_id=row.garmin_workout_id,
            garmin_scheduled_id=row.garmin_scheduled_id, message=reason,
        )

    run = task_state.begin(session, TaskType.PLAN_UPLOAD, _idem(session_id))
    adapter = GarminAdapter(settings)
    payload = to_garmin_workout(ts.model_copy(update={"name": _garmin_workout_name(ts)}))
    try:
        workout_id = (
            adapter.update_workout(row.garmin_workout_id, payload)
            if row.garmin_workout_id else adapter.upload_workout(payload)
        )
    except AppError as e:
        guarded = e.code in (ErrorCode.EXTERNAL_TIMEOUT, ErrorCode.EXTERNAL_UNKNOWN)
        status = TaskStatus.UNKNOWN if guarded else TaskStatus.FAILED
        task_state.finish(
            session, run.id, status, error=TaskError(code=e.code.value, message=e.message)
        )
        audit(
            session, AuditCategory.UPLOAD, ref=session_id,
            detail={"system": "garmin", "op": "upload_workout", "result": status.value},
            audit_dir=settings.audit_dir,
        )
        return UploadResult(
            session_id=session_id, status=status.value,
            message=f"{e.message}（{'需回读核对' if guarded else '可重试'}）",
        )

    row.garmin_workout_id, row.status = workout_id, SessionStatus.UPLOADED.value
    scheduled_id = row.garmin_scheduled_id
    if schedule:
        try:
            scheduled_id = row.garmin_scheduled_id = adapter.schedule_workout(workout_id, ts.date)
        except AppError as e:
            session.add(row)
            session.commit()
            task_state.finish(
                session, run.id, TaskStatus.PARTIAL,
                error=TaskError(code=e.code.value, message=e.message),
            )
            return UploadResult(
                session_id=session_id,
                status="unknown" if e.code == ErrorCode.EXTERNAL_TIMEOUT else "failed",
                garmin_workout_id=workout_id, message=f"课程已上传但排期失败：{e.message}",
            )

    session.add(row)
    session.commit()
    task_state.finish(session, run.id, TaskStatus.SUCCESS)
    audit(
        session, AuditCategory.PLAN_VERSION, ref=session_id,
        detail={
            "system": "garmin", "workout_id": workout_id,
            "scheduled_id": scheduled_id, "date": ts.date.isoformat(),
        },
        audit_dir=settings.audit_dir,
    )
    return UploadResult(
        session_id=session_id, status="scheduled" if schedule else "uploaded",
        garmin_workout_id=workout_id, garmin_scheduled_id=scheduled_id,
    )


def _sched_id(it: dict) -> int | None:
    raw = it.get("id") or it.get("scheduledWorkoutId")
    try:
        return int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def scheduled_on(settings: Settings, day: dt.date) -> list[dict]:
    """回读 Garmin 端某日已排期课程（合并日历端点与 upcoming 端点并去重）。"""
    adapter, target = GarminAdapter(settings), day.isoformat()
    candidates = [
        *adapter.get_scheduled_workouts(day.year, day.month), *adapter.upcoming_schedules()
    ]
    seen: set[int] = set()
    out: list[dict] = []
    for it in candidates:
        if (item_type := it.get("itemType")) is not None and str(item_type) != "workout":
            continue
        sdate = str(it.get("date") or it.get("scheduleDate") or it.get("calendarDate") or "")
        if not sdate.startswith(target):
            continue
        if (sid := _sched_id(it)) is not None:
            if sid in seen:
                continue
            seen.add(sid)
        out.append(it)
    return out


def _match_scheduled_item(
    items: list[dict], row: TrainingSessionRow, ts: TrainingSession
) -> dict | None:
    """按 garmin_workout_id 精确匹配，其次按规范化课表名匹配；不盲取无关课程。"""
    if row.garmin_workout_id is not None:
        target_wid = str(row.garmin_workout_id)
        for it in items:
            if it.get("workoutId") is not None and str(it.get("workoutId")) == target_wid:
                return it
    target_names = {
        n for n in (_garmin_workout_name(ts).strip().lower(), ts.name.strip().lower()) if n
    }
    for it in items:
        raw_name = str(it.get("title") or it.get("workoutName") or it.get("name") or "").strip()
        if raw_name and raw_name.lower() in target_names:
            return it
    return None


def reconcile_unknown(session: Session, session_id: str, settings: Settings) -> UploadResult:
    """对 unknown 任务回读 Garmin 真实状态并落库，同时解锁 TaskRunRow。"""
    row, ts = _require_session(session, session_id)
    run = task_state.find_by_key(session, _idem(session_id))
    items = scheduled_on(settings, ts.date)
    if (matched := _match_scheduled_item(items, row, ts)) is not None:
        row.garmin_workout_id = matched.get("workoutId") or row.garmin_workout_id
        row.garmin_scheduled_id = matched.get("id") or matched.get("scheduledWorkoutId")
        row.status = SessionStatus.UPLOADED.value
        session.add(row)
        session.commit()
        if run is not None:
            task_state.finish(session, run.id, TaskStatus.SUCCESS)
        audit(
            session, AuditCategory.UPLOAD, ref=session_id,
            detail={"op": "reconcile", "result": "found", "item": matched},
            audit_dir=settings.audit_dir,
        )
        return UploadResult(
            session_id=session_id, status="scheduled",
            garmin_workout_id=row.garmin_workout_id,
            garmin_scheduled_id=row.garmin_scheduled_id,
            message="回读确认：Garmin 端已存在该日课程",
        )
    if run is not None:
        task_state.finish(
            session,
            run.id,
            TaskStatus.FAILED,
            error=TaskError(
                code=ErrorCode.EXTERNAL_UNKNOWN.value,
                message="回读确认 Garmin 端无该日课程",
            ),
        )
    audit(
        session, AuditCategory.UPLOAD, ref=session_id,
        detail={"op": "reconcile", "result": "not_found", "candidates_count": len(items)},
        audit_dir=settings.audit_dir,
    )
    return UploadResult(
        session_id=session_id, status="failed", message="回读确认：Garmin 端无该日课程，可安全重传"
    )
