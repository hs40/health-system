"""阈值校准纯计算核心（无 IO）：规则阈值覆盖构造、单日求值与校准报告。"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Any

from app.domain import rule_registry as rr
from app.domain.priority import judge_data_state, judge_priority
from app.domain.risk import RiskInput

DEFAULT_SAMPLE_LIMIT = rr.__dict__.get("DEFAULT_REPLAY_LIMIT", 470)


@dataclass(slots=True)
class OverrideError(ValueError):
    message: str

    def __str__(self) -> str:
        return self.message


@dataclass(slots=True)
class DayShift:
    date: Any
    baseline_priority: str
    candidate_priority: str
    changed_rules: tuple[str, ...]

    @property
    def changed(self) -> bool:
        return self.baseline_priority != self.candidate_priority


@dataclass(slots=True)
class CalibrationReport:
    overrides: dict[str, dict[str, float]]
    total: int
    changed: int
    shifts: list[DayShift] = field(default_factory=list)

    @property
    def change_rate(self) -> float:
        return self.changed / self.total if self.total else 0.0

    def migration_matrix(self) -> dict[str, int]:
        pairs = (
            f"{s.baseline_priority} -> {s.candidate_priority}"
            for s in self.shifts
            if s.changed
        )
        return dict(Counter(pairs))

    def to_dict(self) -> dict[str, Any]:
        return {
            "overrides": self.overrides,
            "total": self.total,
            "changed": self.changed,
            "changeRate": round(self.change_rate, 4),
            "migration": self.migration_matrix(),
            "shifts": [
                {
                    "date": str(s.date),
                    "from": s.baseline_priority,
                    "to": s.candidate_priority,
                    "rules": list(s.changed_rules),
                }
                for s in self.shifts
                if s.changed
            ],
        }


def build_candidate_rules(
    overrides: dict[str, dict[str, float]], *, base: dict[str, rr.RuleSpec] | None = None
) -> dict[str, rr.RuleSpec]:
    """按 ``overrides`` 覆盖阈值，返回新规则集（不修改全局 ``RULES``）。"""
    source = base if base is not None else rr.effective_rules()
    if unknown_rules := sorted(set(overrides) - set(source)):
        raise OverrideError(f"未知规则：{unknown_rules}；可用：{sorted(source)}")

    out: dict[str, rr.RuleSpec] = {}
    for rule_id, spec in source.items():
        if not (patch := overrides.get(rule_id)):
            out[rule_id] = spec
            continue
        if unknown_keys := sorted(set(patch) - set(spec.thresholds)):
            raise OverrideError(
                f"规则 {rule_id} 没有这些阈值键：{unknown_keys}；可用：{sorted(spec.thresholds)}"
            )
        out[rule_id] = replace(spec, thresholds={**spec.thresholds, **patch})
    return out


def evaluate_with(rules: dict[str, rr.RuleSpec], inp: RiskInput) -> str:
    state_inp = inp.to_state_input()
    state, _ = judge_data_state(state_inp)
    return judge_priority(state_inp, state, specs=tuple(rules.values())).priority.value
