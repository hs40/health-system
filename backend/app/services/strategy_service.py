"""季节策略版本管理服务（初始化 / 候选优化 / 运行校验 / 激活 / 手动恢复）。"""

from __future__ import annotations

import datetime as dt
from dataclasses import asdict, dataclass

from sqlmodel import Session

from app.config import Settings
from app.domain.dates import local_today
from app.domain.season_policy import Season, build_season_policy, infer_season
from app.domain.strategy_restore import check_restorable
from app.errors import AppError
from app.schemas.enums import ErrorCode, StrategyChangeType, StrategyStatus
from app.services.notify_service import notify_strategy_change
from app.services.strategy_replay import (
    load_metrics_available,
    replay_history,
    run_strategy_validation,
)
from app.storage.strategy_store import StrategyVersionStore

_SEASON_PREFIX = "season"
_DEFAULT_WEATHER_RULES = {
    "temp_high_stop_outdoor": 30.0, "rain_snow_indoor": True, "temp_low_indoor": 5.0,
}


@dataclass(slots=True)
class OptimizeResult:
    version_id: str
    version_number: str
    validation_passed: bool
    status: str
    failures: list[str]


def default_season_payload(on_date: dt.date | None = None) -> dict:
    """基于 season_policy 纯计算构造默认季节策略内容。"""
    data = asdict(build_season_policy(on_date or local_today()))
    return {
        "season": data["season"], "focus": data["focus"],
        "endurance_ratio": data["endurance_ratio"], "strength_ratio": data["strength_ratio"],
        "recovery_ratio": data["recovery_ratio"], "weather_rules": dict(_DEFAULT_WEATHER_RULES),
        "long_term_priority": list(data["long_term_priority"]),
        "limitations": list(data["limitations"]),
    }


def _require_version(store: StrategyVersionStore, version_id: str):  # noqa: ANN202
    if (row := store.get_version(version_id)) is None:
        raise AppError(ErrorCode.NOT_FOUND, f"策略版本不存在: {version_id}")
    return row


def _validate_and_record(
    session: Session, settings: Settings, store: StrategyVersionStore,
    version_id: str, payload: dict, *, record_failure_reason: bool = False,
):  # noqa: ANN202
    report = run_strategy_validation(session, settings, payload)
    store.set_validation(
        version_id, status="passed" if report.passed else "failed", result=report.to_dict()
    )
    extra = (
        {"failure_reason": None if report.passed else "；".join(report.failures[:3])}
        if record_failure_reason else {}
    )
    store.append_event(
        event_type="validate", target_version_id=version_id,
        validation_result=report.to_dict(), **extra,
    )
    return report


def ensure_initial_version(
    session: Session, settings: Settings, *, on_date: dt.date | None = None
) -> str:
    """首启幂等：若尚无 active 版本，以默认季节策略创建并激活一个。"""
    store = StrategyVersionStore(session)
    if (active := store.get_active(strategy_type=settings.strategy_type)) is not None:
        return active.strategy_version_id
    payload = default_season_payload(on_date)
    v = store.create_version(
        payload=payload, change_type=StrategyChangeType.AI_OPTIMIZE,
        change_reason="初始化：基于当前季节生成首个策略版本", created_by="system",
        evidence_summary="首启初始化（season_policy 纯计算）",
        expected_effect="按季节提供训练重点与限制",
        safety_constraints={"hard_env_constraints": True}, limitations=payload["limitations"],
        status=StrategyStatus.CANDIDATE, strategy_type=settings.strategy_type,
        prefix=_SEASON_PREFIX,
    )
    store.set_validation(v.strategy_version_id, status="passed", result={"init": True})
    store.activate(v.strategy_version_id)
    store.append_event(
        event_type="activate", target_version_id=v.strategy_version_id,
        trigger_reason="首启初始化", risk_state="normal",
    )
    return v.strategy_version_id


def optimize(
    session: Session,
    settings: Settings,
    *,
    payload: dict | None = None,
    change_reason: str = "AI 优化生成候选",
    created_by: str = "ai",
    evidence_summary: str = "",
    expected_effect: str = "",
) -> OptimizeResult:
    """创建候选版本并执行完整运行校验（通过置 verified，未通过置 invalid）。"""
    store = StrategyVersionStore(session)
    active = store.get_active(strategy_type=settings.strategy_type)
    content = payload or default_season_payload()
    active_id = active.strategy_version_id if active else None
    version = store.create_version(
        payload=content, change_type=StrategyChangeType.AI_OPTIMIZE,
        change_reason=change_reason, created_by=created_by, parent_version_id=active_id,
        evidence_summary=evidence_summary, expected_effect=expected_effect,
        safety_constraints={"hard_env_constraints": True},
        limitations=list(content.get("limitations", [])),
        status=StrategyStatus.CANDIDATE, strategy_type=settings.strategy_type,
        prefix=_SEASON_PREFIX,
    )
    store.append_event(
        event_type="optimize", current_version_id=active_id,
        target_version_id=version.strategy_version_id, trigger_reason=change_reason,
    )
    report = _validate_and_record(
        session, settings, store, version.strategy_version_id, content, record_failure_reason=True
    )
    refreshed = store.get_version(version.strategy_version_id)
    assert refreshed is not None
    return OptimizeResult(
        version_id=refreshed.strategy_version_id, version_number=refreshed.version_number,
        validation_passed=report.passed, status=refreshed.status, failures=report.failures,
    )


def activate(session: Session, settings: Settings, version_id: str) -> str:
    """激活指定已校验版本（原子切换）。"""
    del settings
    store = StrategyVersionStore(session)
    row = _require_version(store, version_id)
    if row.status not in (StrategyStatus.VERIFIED.value, StrategyStatus.ACTIVE.value):
        raise AppError(
            ErrorCode.STRATEGY_NOT_VERIFIED,
            f"版本 {row.version_number} 未通过校验（status={row.status}），不得激活",
        )
    old = store.get_active(strategy_type=row.strategy_type)
    store.activate(version_id)
    store.append_event(
        event_type="activate", current_version_id=old.strategy_version_id if old else None,
        target_version_id=version_id, trigger_reason="显式激活",
    )
    return version_id


def current(session: Session, settings: Settings, *, strategy_type: str | None = None):  # noqa: ANN201
    stype = strategy_type or settings.strategy_type
    store = StrategyVersionStore(session)
    active = store.get_active(strategy_type=stype)
    if active is None and stype == settings.strategy_type:
        ensure_initial_version(session, settings)
        active = store.get_active(strategy_type=stype)
    return active


def season_for(on_date: dt.date, *, override: str | None = None) -> str:
    return infer_season(on_date, override=Season(override) if override else None).value


def validate_version(session: Session, settings: Settings, version_id: str):  # noqa: ANN201
    store = StrategyVersionStore(session)
    row = _require_version(store, version_id)
    _validate_and_record(session, settings, store, version_id, row.payload or {})
    return store.get_version(version_id)


def restore_version(
    session: Session, settings: Settings, version_id: str, *, reason: str
):  # noqa: ANN201
    """手动恢复历史策略：恢复前检查 → 新建版本 → 原子激活 → 通知。"""
    store = StrategyVersionStore(session)
    row = _require_version(store, version_id)
    replay = replay_history(session)
    gate = check_restorable(
        target=dict(row.payload or {}), available_metrics=load_metrics_available(session),
        safety_boundary_ok=True, replay_total=replay.total, replay_matched=replay.matched,
        min_replay_match=settings.validate_min_replay_match,
    )
    if not gate["allowed"]:
        raise AppError(
            ErrorCode.STRATEGY_NOT_VERIFIED, "目标版本不满足恢复前检查，不得恢复",
            {"conflicts": gate["conflicts"], "checks": gate["checks"]},
        )
    active = store.get_active(strategy_type=settings.strategy_type)
    new = store.create_version(
        payload=dict(row.payload or {}), change_type=StrategyChangeType.MANUAL_RESTORE,
        change_reason=reason, created_by="user",
        parent_version_id=active.strategy_version_id if active else None,
        evidence_summary=f"手动恢复自 {row.version_number}",
        safety_constraints=dict(row.safety_constraints or {}),
        limitations=list(row.limitations or []), strategy_type=settings.strategy_type,
    )
    store.set_validation(new.strategy_version_id, status="passed", result={"manualRestore": True})
    store.activate(new.strategy_version_id)
    store.append_event(
        event_type="restore", target_version_id=new.strategy_version_id, trigger_reason=reason
    )
    notify_strategy_change(
        session, change_type=StrategyChangeType.MANUAL_RESTORE.value,
        version_number=new.version_number, version_id=new.strategy_version_id, reason=reason,
    )
    return store.get_version(new.strategy_version_id)
