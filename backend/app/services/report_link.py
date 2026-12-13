"""报告与策略版本关联查询与组装（只读，不触发重算或策略变更）。"""

from __future__ import annotations

import datetime as dt

from sqlmodel import Session

from app.schemas.enums import StrategyStatus, StrategyType
from app.storage.strategy_store import StrategyVersionStore

_REQUIRED_LINK_KEYS = (
    "report_generated_at", "data_range", "rule_version", "model_version", "is_recalculation",
)


def build_strategy_link(
    session: Session, *, report_generated_at: dt.datetime, data_range: tuple[dt.date, dt.date],
    rule_version: str, model_version: str, risk_state: str = "",
    strategy_type: str = StrategyType.SEASON.value, is_recalculation: bool = False,
    recalc_of_generated_at: dt.datetime | None = None,
) -> dict:
    """组装报告与有效策略版本的追溯关联块。"""
    active = StrategyVersionStore(session).get_active(strategy_type=strategy_type)
    start, end = data_range
    return {
        "report_generated_at": report_generated_at.isoformat(),
        "data_range": {"start": start.isoformat(), "end": end.isoformat()},
        "rule_version": rule_version, "model_version": model_version,
        "strategy_version_id": active.strategy_version_id if active else None,
        "strategy_version_number": active.version_number if active else None,
        "strategy_status": active.status if active else None,
        "strategy_effective_at": (
            active.effective_at.isoformat() if active and active.effective_at else None
        ),
        "risk_state": risk_state, "is_recalculation": bool(is_recalculation),
        "recalc_of_generated_at": (
            recalc_of_generated_at.isoformat() if recalc_of_generated_at else None
        ),
    }


def linkage_complete(link: dict) -> bool:
    if not all(k in link for k in _REQUIRED_LINK_KEYS):
        return False
    if link.get("strategy_status"):
        return bool(link.get("strategy_version_id") and link.get("strategy_version_number"))
    return True


def strategy_changes_in_window(
    session: Session, *, start: dt.date, end: dt.date,
    strategy_type: str = StrategyType.SEASON.value,
) -> list[dict]:
    """只读返回窗口内发生的策略版本事件（供周/月报注明）。"""
    del strategy_type
    store = StrategyVersionStore(session)
    out: list[dict] = []
    for e in store.list_events():
        when = e.triggered_at.date() if isinstance(e.triggered_at, dt.datetime) else None
        if when is None or not (start <= when <= end):
            continue
        target = store.get_version(e.target_version_id) if e.target_version_id else None
        out.append({
            "event_id": e.event_id, "event_type": e.event_type,
            "changed_at": e.triggered_at.isoformat(),
            "version_number": target.version_number if target else None,
            "change_type": target.change_type if target else None,
            "reason": e.trigger_reason or (target.change_reason if target else ""),
            "effective_at": (
                target.effective_at.isoformat() if target and target.effective_at else None
            ),
        })
    return out


def active_strategy_summary(
    session: Session, *, strategy_type: str = StrategyType.SEASON.value
) -> dict:
    active = StrategyVersionStore(session).get_active(strategy_type=strategy_type)
    if active is None:
        return {"strategy_version_number": None, "season": None, "status": None}
    return {
        "strategy_version_number": active.version_number,
        "season": (active.payload or {}).get("season"),
        "status": active.status,
        "effective_at": active.effective_at.isoformat() if active.effective_at else None,
    }


__all__ = [
    "StrategyStatus", "active_strategy_summary", "build_strategy_link",
    "linkage_complete", "strategy_changes_in_window",
]
