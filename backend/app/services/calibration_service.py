"""阈值校准应用服务（编排 DB 读取 + 纯计算 ``domain/calibration.py``）。"""

from __future__ import annotations

from sqlmodel import Session, select

from app.db.models import AcwrRow, DailyReportRow, StandardDailyRow
from app.domain import rule_registry as rr
from app.domain.calibration import (
    DEFAULT_SAMPLE_LIMIT,
    CalibrationReport,
    DayShift,
    build_candidate_rules,
    evaluate_with,
)
from app.services.strategy_replay import _latest_baselines, _to_risk_input


def calibrate(
    session: Session,
    overrides: dict[str, dict[str, float]],
    *,
    limit: int = DEFAULT_SAMPLE_LIMIT,
    baseline: dict[str, rr.RuleSpec] | None = None,
) -> CalibrationReport:
    """同一批历史数据，用「当前阈值」与「候选阈值」各求值一次，输出差异。"""
    candidate = build_candidate_rules(overrides, base=baseline)
    base_rules = baseline if baseline is not None else rr.effective_rules()

    baselines = _latest_baselines(session)
    records = session.exec(
        select(DailyReportRow).order_by(DailyReportRow.date.asc())  # type: ignore[attr-defined]
    ).all()
    standards = {r.date: r for r in session.exec(select(StandardDailyRow)).all()}
    acwr = {r.date: r.acwr_42d for r in session.exec(select(AcwrRow)).all()}

    shifts: list[DayShift] = []
    for rep in records[-limit:]:
        sd = standards.get(rep.date)
        if sd is None:
            continue
        inp = _to_risk_input(sd, baselines, acwr.get(rep.date))
        before = evaluate_with(base_rules, inp)
        after = evaluate_with(candidate, inp)
        shifts.append(
            DayShift(
                date=rep.date,
                baseline_priority=before,
                candidate_priority=after,
                changed_rules=tuple(sorted(overrides)),
            )
        )

    return CalibrationReport(
        overrides=overrides,
        total=len(shifts),
        changed=sum(1 for s in shifts if s.changed),
        shifts=shifts,
    )
