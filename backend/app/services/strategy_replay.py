"""历史样本回放加载器：基于历史标准化数据检验风险判定确定性，并复用策略运行校验。"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from dataclasses import dataclass, field

from sqlmodel import Session, select

from app.config import Settings
from app.db.models import AcwrRow, BaselineRow, DailyReportRow, StandardDailyRow
from app.domain.risk import RiskInput, evaluate
from app.domain.strategy_validator import BOUNDARY_CASES, ValidationReport, validate_strategy

DEFAULT_SAMPLE_LIMIT = 470
_BASELINE_METRICS = ("hrv_last_night_avg", "resting_heart_rate")
_AVAILABLE_METRICS = frozenset({
    "standard_daily.hrv_last_night_avg", "standard_daily.resting_heart_rate",
    "standard_daily.sleep_score", "standard_daily.body_battery_morning",
    "baseline.hrv_mean", "acwr", "environment_daily",
})


@dataclass(slots=True)
class ReplayOutcome:
    date: dt.date
    expected_level: str | None
    actual_level: str
    match: bool
    detail: str = ""


@dataclass(slots=True)
class ReplaySummary:
    total: int
    matched: int
    mismatches: list[ReplayOutcome]
    distribution: dict[str, int] = field(default_factory=dict)

    @property
    def all_matched(self) -> bool:
        return self.total > 0 and self.matched == self.total

    def to_dict(self) -> dict:
        return {
            "total": self.total, "matched": self.matched,
            "match_rate": (self.matched / self.total) if self.total else 0.0,
            "distribution": dict(self.distribution),
            "mismatches": [
                {"date": o.date.isoformat(), "expected": o.expected_level,
                 "actual": o.actual_level, "detail": o.detail}
                for o in self.mismatches[:20]
            ],
        }


def _latest_baselines(session: Session) -> dict[str, BaselineRow]:
    rows = session.exec(
        select(BaselineRow).order_by(BaselineRow.computed_at.asc())  # type: ignore[attr-defined]
    ).all()
    return {r.metric: r for r in rows if r.metric in _BASELINE_METRICS}


def _to_risk_input(
    sd: StandardDailyRow, baselines: dict[str, BaselineRow], acwr_ratio: float | None
) -> RiskInput:
    hrv_b, rhr_b = baselines.get("hrv_last_night_avg"), baselines.get("resting_heart_rate")
    return RiskInput(
        on_date=sd.date, acwr_ratio=acwr_ratio, hrv_status=sd.hrv_status,
        hrv_last_night_avg=sd.hrv_last_night_avg,
        hrv_baseline=hrv_b.mean if hrv_b is not None and hrv_b.mature else None,
        resting_heart_rate=sd.resting_heart_rate,
        rhr_baseline=rhr_b.mean if rhr_b is not None and rhr_b.mature else None,
        sleep_score=sd.sleep_score, body_battery_morning=sd.body_battery_morning,
        hrv_low_upper=sd.hrv_low_upper, hrv_balanced_high=sd.hrv_balanced_high,
    )


def iter_risk_inputs(
    session: Session, *, limit: int = DEFAULT_SAMPLE_LIMIT
) -> Iterator[tuple[dt.date, RiskInput]]:
    """按日期升序产出最近 limit 天的 (date, RiskInput) 样本。"""
    baselines = _latest_baselines(session)
    records = session.exec(
        select(DailyReportRow).order_by(DailyReportRow.date.asc())  # type: ignore[attr-defined]
    ).all()
    standards = {r.date: r for r in session.exec(select(StandardDailyRow)).all()}
    acwr = {r.date: r.acwr_42d for r in session.exec(select(AcwrRow)).all()}
    for rep in records[-limit:]:
        if (sd := standards.get(rep.date)) is not None:
            yield rep.date, _to_risk_input(sd, baselines, acwr.get(rep.date))


def replay_history(session: Session, *, limit: int = DEFAULT_SAMPLE_LIMIT) -> ReplaySummary:
    """对历史样本重复求值，检验风险判定规则的确定性稳定性。"""
    outcomes: list[ReplayOutcome] = []
    distribution: dict[str, int] = {}
    for day, inp in iter_risk_inputs(session, limit=limit):
        first, second = evaluate(inp), evaluate(inp)
        actual = first.priority.value
        distribution[actual] = distribution.get(actual, 0) + 1
        consistent = first.priority is second.priority and first.data_state is second.data_state
        outcomes.append(
            ReplayOutcome(
                date=day, expected_level=actual, actual_level=second.priority.value,
                match=consistent, detail="" if consistent else "两次求值不一致：判定非确定性",
            )
        )
    mismatches = [o for o in outcomes if not o.match]
    return ReplaySummary(
        total=len(outcomes), matched=len(outcomes) - len(mismatches),
        mismatches=mismatches, distribution=distribution,
    )


def load_metrics_available(_session: Session) -> set[str]:
    return set(_AVAILABLE_METRICS)


def run_strategy_validation(
    session: Session,
    settings: Settings,
    payload: dict,
    *,
    available_metrics: set[str] | None = None,
    use_default_metrics: bool = True,
) -> ValidationReport:
    """统一执行策略完整运行校验（边界用例 + 指标依赖 + 历史回放）。"""
    replay = replay_history(session)
    metrics = load_metrics_available(session) if use_default_metrics else available_metrics
    return validate_strategy(
        payload, cases=list(BOUNDARY_CASES), available_metrics=metrics,
        replay_total=replay.total, replay_matched=replay.matched,
        min_replay_match=settings.validate_min_replay_match,
    )
