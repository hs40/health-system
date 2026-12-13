"""阈值校准应用服务（编排历史样本读取与 domain/calibration 纯计算）。"""

from __future__ import annotations

from sqlmodel import Session

from app.domain import rule_registry as rr
from app.domain.calibration import (
    DEFAULT_SAMPLE_LIMIT,
    CalibrationReport,
    DayShift,
    build_candidate_rules,
    evaluate_with,
)
from app.services.strategy_replay import iter_risk_inputs


def calibrate(
    session: Session,
    overrides: dict[str, dict[str, float]],
    *,
    limit: int = DEFAULT_SAMPLE_LIMIT,
    baseline: dict[str, rr.RuleSpec] | None = None,
) -> CalibrationReport:
    """同一批历史数据，用当前阈值与候选阈值各求值一次并输出差异。"""
    candidate = build_candidate_rules(overrides, base=baseline)
    base_rules = baseline if baseline is not None else rr.effective_rules()
    changed_rules = tuple(sorted(overrides))
    shifts = [
        DayShift(
            date=day,
            baseline_priority=evaluate_with(base_rules, inp),
            candidate_priority=evaluate_with(candidate, inp),
            changed_rules=changed_rules,
        )
        for day, inp in iter_risk_inputs(session, limit=limit)
    ]
    return CalibrationReport(
        overrides=overrides,
        total=len(shifts),
        changed=sum(1 for s in shifts if s.changed),
        shifts=shifts,
    )
