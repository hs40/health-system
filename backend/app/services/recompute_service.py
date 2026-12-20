"""训练负荷、ACWR 与周期报告重算编排服务。

规则：数据变更后从最早受影响日重算至今天（负荷 → ACWR → 区间内全部日报 → 覆盖周报/月报）；
重叠变更合并取最早起点；执行中到达的变更写入 pending；重算期间外部 generate_daily 被拦截。
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable, Iterable

from sqlmodel import Session, select

from app.db.models import TaskRunRow
from app.domain.dates import local_today
from app.schemas.domain import TaskError
from app.schemas.enums import AuditCategory, ErrorCode, TaskStatus, TaskType
from app.services import report_service
from app.storage import task_state
from app.storage.audit_store import record as audit

RECOMPUTE_TYPE = task_state.RECOMPUTE_TYPE
RUNNING_STATUSES = task_state.RUNNING_STATUSES
STALE_TASK_AFTER = task_state.STALE_TASK_AFTER


def _settings():  # noqa: ANN202
    from app.config import get_settings

    return get_settings()


def running_task(session: Session) -> TaskRunRow | None:
    return task_state.running_recompute_task(session)


def blocking_task(session: Session) -> TaskRunRow | None:
    return task_state.blocking_recompute_task(
        session, audit_dir=_settings().audit_dir, stale_after=STALE_TASK_AFTER
    )


def is_running(session: Session) -> bool:
    return running_task(session) is not None


def _latest_task(session: Session) -> TaskRunRow | None:
    return session.exec(
        select(TaskRunRow)
        .where(TaskRunRow.task_type == RECOMPUTE_TYPE)
        .order_by(TaskRunRow.started_at.desc())  # type: ignore[attr-defined]
    ).first()


def _parse_checkpoint(raw: str | None) -> dict[str, str]:
    if not raw:
        return {}
    text = raw.strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return {}
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    return dict(tok.split("=", 1) for tok in text.split() if "=" in tok)


def _format_checkpoint(data: dict[str, str]) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def _pending_start(row: TaskRunRow | None) -> dt.date | None:
    value = _parse_checkpoint(row.checkpoint if row is not None else None).get("pending")
    if not value:
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return None


def _set_pending(session: Session, row: TaskRunRow, day: dt.date) -> None:
    data = _parse_checkpoint(row.checkpoint)
    pending = _pending_start(row)
    data["pending"] = (day if pending is None else min(pending, day)).isoformat()
    row.checkpoint = _format_checkpoint(data)
    session.add(row)
    session.commit()


def request(session: Session, earliest_affected: dt.date) -> dict:
    """登记数据变更并触发重算；若有执行中任务则记录 pending 起点并合并。"""
    today = local_today(_settings())
    if (running := blocking_task(session)) is not None:
        queued_from = min(earliest_affected, _pending_start(running) or earliest_affected)
        _set_pending(session, running, queued_from)
        return {
            "accepted": True, "merged": True, "task_id": running.id, "from": None,
            "to": today.isoformat(), "status": running.status,
            "queued_from": queued_from.isoformat(),
        }
    pending = _pending_start(_latest_task(session))
    start = min(earliest_affected, pending) if pending else earliest_affected
    result = run(session, start, today)
    result["merged"] = False
    return result


def week_starts_in_range(start: dt.date, end: dt.date) -> list[dt.date]:
    first = start - dt.timedelta(days=start.weekday())
    return [first + dt.timedelta(days=7 * i) for i in range((end - first).days // 7 + 1)]


def months_in_range(start: dt.date, end: dt.date) -> list[str]:
    s_i, e_i = start.year * 12 + (start.month - 1), end.year * 12 + (end.month - 1)
    return [f"{i // 12:04d}-{i % 12 + 1:02d}" for i in range(s_i, e_i + 1)]


def _run_isolated[T](session: Session, items: Iterable[T], fn: Callable[[T], object]) -> int:
    ok = 0
    for item in items:
        try:
            fn(item)
            ok += 1
        except Exception:  # noqa: BLE001
            session.rollback()
    return ok


def regenerate_aggregates(
    session: Session, start: dt.date, end: dt.date, settings
) -> dict[str, int]:
    """重生成区间覆盖的周报与月报（单期失败 rollback 后继续）。"""
    return {
        "weekly": _run_isolated(
            session, week_starts_in_range(start, end),
            lambda ws: report_service.generate_weekly(session, ws, settings),
        ),
        "monthly": _run_isolated(
            session, months_in_range(start, end),
            lambda ym: report_service.generate_monthly(session, ym, settings),
        ),
    }


def run(session: Session, start: dt.date, end: dt.date, *, _drain_depth: int = 0) -> dict:
    """逐日重算 start..end 负荷/ACWR/日报，并重生成覆盖周报与月报。"""
    s_iso, e_iso = start.isoformat(), end.isoformat()
    key = f"recompute:{s_iso}~{e_iso}"
    row = task_state.begin(
        session, TaskType.RECOMPUTE, key,
        checkpoint=_format_checkpoint({"from": s_iso, "to": e_iso}),
    )
    errors: list[str] = []
    reports_ok = 0
    days = (end - start).days + 1 if end >= start else 0
    try:
        for offset in range(days):
            d = start + dt.timedelta(days=offset)
            try:
                settings = _settings()
                report_service.recompute_day_load(session, d, settings)
                report_service.refresh_acwr(session, d)
                report_service.generate_daily(session, d, settings, during_recompute=True)
                reports_ok += 1
            except Exception as exc:  # noqa: BLE001
                session.rollback()
                errors.append(f"day {d.isoformat()}: {exc}")

        try:
            aggregates = regenerate_aggregates(session, start, end, _settings())
        except Exception as exc:  # noqa: BLE001
            aggregates = {"weekly": 0, "monthly": 0}
            errors.append(f"aggregates: {exc}")

        status = (
            TaskStatus.SUCCESS if not errors
            else (TaskStatus.PARTIAL if reports_ok > 0 else TaskStatus.FAILED)
        )
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        task_state.finish(
            session, row.id, TaskStatus.FAILED,
            error=TaskError(code=ErrorCode.DATA_CORRUPT.value, message=str(exc)),
        )
        raise

    final_ckpt = _parse_checkpoint(session.get(TaskRunRow, row.id).checkpoint)  # type: ignore[union-attr]
    pending_str = final_ckpt.pop("pending", None)
    final_ckpt.update({"from": s_iso, "to": e_iso, "days": str(days)})
    task_state.finish(
        session, row.id, status,
        error=TaskError(code=ErrorCode.DATA_CORRUPT.value, message="；".join(errors[:5]))
        if errors else None,
        checkpoint=_format_checkpoint(final_ckpt),
    )
    audit(
        session, AuditCategory.CALCULATION, ref=key,
        detail={
            "task_id": row.id, "from": s_iso, "to": e_iso, "days": days,
            "aggregates": aggregates, "status": status.value,
            "errors": errors, "daily_report": reports_ok == days,
        },
        audit_dir=_settings().audit_dir,
    )
    if pending_str and _drain_depth < 5:
        try:
            pending_start = dt.date.fromisoformat(pending_str)
        except ValueError:
            pending_start = None
        if pending_start is not None:
            return run(
                session, pending_start, local_today(_settings()), _drain_depth=_drain_depth + 1
            )
    return {
        "accepted": True, "task_id": row.id, "from": s_iso, "to": e_iso, "days": days,
        "status": status.value, "errors": errors, "daily_report_generated": reports_ok == days,
    }
