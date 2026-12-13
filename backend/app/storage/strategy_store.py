"""策略版本与事件存储（不可变版本元数据 + 原子切换 active）。"""

from __future__ import annotations

import datetime as dt
import uuid

from sqlmodel import Session, select

from app.db.models import StrategyEventRow, StrategyVersionRow
from app.domain.strategy_versioning import next_version_number
from app.schemas.enums import StrategyChangeType, StrategyStatus, StrategyType
from app.storage._common import save_row


class ImmutableVersionError(RuntimeError):
    """试图修改正式版本的不可变字段。"""


class StrategyVersionStore:
    """策略版本 + 事件存储（DB 实现）。"""

    def __init__(self, session: Session):
        self._session = session

    def list_versions(
        self, *, strategy_type: str = StrategyType.SEASON.value, status: str | None = None
    ) -> list[StrategyVersionRow]:
        stmt = select(StrategyVersionRow).where(StrategyVersionRow.strategy_type == strategy_type)
        if status:
            stmt = stmt.where(StrategyVersionRow.status == status)
        stmt = stmt.order_by(StrategyVersionRow.created_at.asc())  # type: ignore[attr-defined]
        return list(self._session.exec(stmt).all())

    def get_version(self, version_id: str) -> StrategyVersionRow | None:
        return self._session.get(StrategyVersionRow, version_id)

    def get_active(
        self, *, strategy_type: str = StrategyType.SEASON.value
    ) -> StrategyVersionRow | None:
        stmt = (
            select(StrategyVersionRow)
            .where(StrategyVersionRow.strategy_type == strategy_type)
            .where(StrategyVersionRow.status == StrategyStatus.ACTIVE.value)
        )
        return self._session.exec(stmt).first()

    def existing_numbers(self, *, strategy_type: str = StrategyType.SEASON.value) -> list[str]:
        return [v.version_number for v in self.list_versions(strategy_type=strategy_type)]

    def create_version(
        self,
        *,
        payload: dict,
        change_type: StrategyChangeType,
        change_reason: str,
        created_by: str,
        parent_version_id: str | None = None,
        evidence_summary: str = "",
        expected_effect: str = "",
        applicability_conditions: dict | None = None,
        safety_constraints: dict | None = None,
        limitations: list[str] | None = None,
        status: StrategyStatus = StrategyStatus.CANDIDATE,
        strategy_type: str = StrategyType.SEASON.value,
        prefix: str = "season",
        created_at: dt.datetime | None = None,
    ) -> StrategyVersionRow:
        row = StrategyVersionRow(
            strategy_version_id=uuid.uuid4().hex,
            strategy_type=strategy_type,
            version_number=next_version_number(
                prefix, self.existing_numbers(strategy_type=strategy_type)
            ),
            status=status.value,
            change_type=change_type.value,
            parent_version_id=parent_version_id,
            created_at=created_at or dt.datetime.now(),
            created_by=created_by,
            change_reason=change_reason,
            evidence_summary=evidence_summary,
            expected_effect=expected_effect,
            payload=payload,
            applicability_conditions=applicability_conditions or {},
            safety_constraints=safety_constraints or {},
            validation_status="pending",
            validation_result={},
            limitations=list(limitations or []),
            immutable=True,
        )
        return save_row(self._session, row)

    def set_validation(self, version_id: str, *, status: str, result: dict) -> StrategyVersionRow:
        """写入校验结果：``passed`` 且原为 candidate → verified；``failed`` → invalid。"""
        row = self._require(version_id)
        row.validation_status = status
        row.validation_result = result
        if status == "passed" and row.status == StrategyStatus.CANDIDATE.value:
            row.status = StrategyStatus.VERIFIED.value
        elif status == "failed":
            row.status = StrategyStatus.INVALID.value
        return save_row(self._session, row)

    def activate(self, version_id: str, *, at: dt.datetime | None = None) -> StrategyVersionRow:
        """原子激活：同事务内先将旧 active 降级为 superseded，再激活目标版本。"""
        target = self._require(version_id)
        current = self.get_active(strategy_type=target.strategy_type)
        if current is not None and current.strategy_version_id != version_id:
            current.status = StrategyStatus.SUPERSEDED.value
            self._session.add(current)
        target.status = StrategyStatus.ACTIVE.value
        target.effective_at = at or dt.datetime.now()
        return save_row(self._session, target)

    def mark_status(self, version_id: str, status: StrategyStatus) -> StrategyVersionRow:
        row = self._require(version_id)
        row.status = status.value
        return save_row(self._session, row)

    def _require(self, version_id: str) -> StrategyVersionRow:
        row = self._session.get(StrategyVersionRow, version_id)
        if row is None:
            raise KeyError(f"策略版本不存在: {version_id}")
        return row

    def append_event(
        self,
        *,
        event_type: str,
        current_version_id: str | None = None,
        target_version_id: str | None = None,
        task_id: str | None = None,
        trigger_reason: str = "",
        steps: list[dict] | None = None,
        validation_result: dict | None = None,
        failure_reason: str | None = None,
        risk_state: str = "",
        notify_status: str = "pending",
        related_report_ref: str | None = None,
        follow_up_status: str = "open",
        at: dt.datetime | None = None,
    ) -> StrategyEventRow:
        row = StrategyEventRow(
            event_id=uuid.uuid4().hex,
            event_type=event_type,
            triggered_at=at or dt.datetime.now(),
            current_version_id=current_version_id,
            target_version_id=target_version_id,
            task_id=task_id,
            trigger_reason=trigger_reason,
            steps=list(steps or []),
            validation_result=validation_result or {},
            failure_reason=failure_reason,
            risk_state=risk_state,
            notify_status=notify_status,
            related_report_ref=related_report_ref,
            follow_up_status=follow_up_status,
        )
        return save_row(self._session, row)

    def list_events(self, *, event_type: str | None = None) -> list[StrategyEventRow]:
        stmt = select(StrategyEventRow)
        if event_type:
            stmt = stmt.where(StrategyEventRow.event_type == event_type)
        stmt = stmt.order_by(StrategyEventRow.triggered_at.asc())  # type: ignore[attr-defined]
        return list(self._session.exec(stmt).all())

    def update_event_notify(self, event_id: str, notify_status: str) -> None:
        row = self._session.get(StrategyEventRow, event_id)
        if row is None:
            raise KeyError(f"策略事件不存在: {event_id}")
        row.notify_status = notify_status
        save_row(self._session, row, refresh=False)
