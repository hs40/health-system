"""风险引擎入口：三态数据关卡 + 四级优先级（纯程序逻辑，无 IO）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

from app.domain import rule_registry as rr
from app.domain.priority import DataStateInput, judge_data_state, judge_priority
from app.domain.readiness import compute_readiness_score
from app.schemas.domain import RiskAssessment
from app.schemas.enums import PriorityLevel

__all__ = [
    "RECOVERY_ADVISORY", "RiskInput", "allows_recovery_day",
    "blocks_generate", "blocks_plan", "blocks_upload", "evaluate",
]

RECOVERY_ADVISORY = rr.RECOVERY_TEMPLATE_NOTE
_STATE_SHARED_FIELDS = (
    "on_date", "acwr_ratio", "acwr_stale", "acwr_source_date", "hrv_status",
    "hrv_last_night_avg", "hrv_baseline", "rhr_baseline", "sleep_score",
    "body_battery_morning", "hrv_balanced_streak", "sleep_hours", "tsb", "monotony_7d",
    "training_streak_days", "hrv_low_upper", "hrv_baseline_std", "hrv_baseline_mature",
    "rhr_baseline_mature", "is_night_shift_today", "is_night_shift_yesterday",
    "alcohol_prev", "spo2_lowest",
)
_EVIDENCE_FIELDS = (
    "acwr_ratio", "acwr_stale", "monotony_7d", "hrv_status", "hrv_last_night_avg",
    "hrv_baseline", "hrv_balanced_streak", "resting_heart_rate", "rhr_baseline",
    "sleep_score", "body_battery_morning", "hrv_low_upper", "hrv_balanced_high", "conflicts",
)


@dataclass(slots=True)
class RiskInput:
    """风险判定输入（来自标准化层与基线层，不含原始数据）。"""

    on_date: date
    acwr_ratio: float | None = None
    acwr_stale: bool = False
    acwr_source_date: date | None = None
    hrv_status: str | None = None
    hrv_last_night_avg: float | None = None
    hrv_baseline: float | None = None
    hrv_balanced_streak: int = 0
    resting_heart_rate: int | None = None
    rhr_baseline: float | None = None
    sleep_score: int | None = None
    body_battery_morning: int | None = None
    hrv_low_upper: float | None = None
    hrv_balanced_high: float | None = None
    conflicts: list[str] = field(default_factory=list)
    sleep_hours: float | None = None
    tsb: float | None = None
    monotony_7d: float | None = None
    training_streak_days: int = 0
    hrv_baseline_std: float | None = None
    hrv_baseline_mature: bool = True
    rhr_baseline_mature: bool = True
    is_night_shift_today: bool = False
    is_night_shift_yesterday: bool = False
    alcohol_prev: bool = False
    spo2_lowest: int | None = None

    def to_state_input(self) -> DataStateInput:
        vals = {k: getattr(self, k) for k in _STATE_SHARED_FIELDS}
        if isinstance(vals.get("hrv_status"), str):
            vals["hrv_status"] = vals["hrv_status"].strip().upper()
        return DataStateInput(rhr_today=self.resting_heart_rate, **vals)


def evaluate(inp: RiskInput) -> RiskAssessment:
    """执行三态关卡与四级优先级判定，返回可复现的评估结果。"""
    state_inp = inp.to_state_input()
    state, missing = judge_data_state(state_inp)
    result = judge_priority(state_inp, state)
    r_score, r_grade, _ = compute_readiness_score(state_inp)
    spo2_low = inp.spo2_lowest is not None and inp.spo2_lowest < rr.SPO2_LOW_THRESHOLD
    reasons = list(result.reasons)
    evidence = {
        **{k: getattr(inp, k) for k in _EVIDENCE_FIELDS},
        "acwr_source_date": inp.acwr_source_date.isoformat() if inp.acwr_source_date else None,
        "tsb_42d": inp.tsb, "reasons": reasons, "readiness_score": r_score,
        "readiness_grade": r_grade,
        "gentle_alert_flags": [
            f for f, on in (("alcohol_prev", inp.alcohol_prev), ("spo2_below_80", spo2_low)) if on
        ],
    }
    return RiskAssessment(
        date=inp.on_date, priority=result.priority, data_state=state,
        triggered_rules=list(result.triggered_rules), reasons=reasons, evidence=evidence,
        missing_inputs=missing, volume_halved=result.volume_halved,
        intensity_reduced=result.intensity_reduced,
        floored_at_recovery_template=result.floored_at_recovery_template,
        progress_duration_pct=list(result.progress_duration_pct or []),
        progress_strength_pct=list(result.progress_strength_pct or []),
        progress_strength_reps=list(result.progress_strength_reps or []),
        rule_version=rr.RULE_VERSION, decided_at=datetime.now(),
    )


def blocks_generate(assessment: RiskAssessment) -> bool:
    return assessment.priority is PriorityLevel.REST


def blocks_upload(assessment: RiskAssessment) -> bool:
    return assessment.priority in (PriorityLevel.REST, PriorityLevel.REDUCE)


blocks_plan = blocks_generate
allows_recovery_day = blocks_generate
