"""阈值校准纯计算核心（ARCHITECTURE_REVIEW A.5.2）。

本模块严格保持纯计算、无 IO：
- 规则阈值覆盖构造（``build_candidate_rules``）
- 单日规则集求值（``evaluate_with``）
- 校准报告数据结构（``DayShift`` / ``CalibrationReport``）

DB 读取与历史回放编排见 ``app.services.calibration_service.calibrate``。
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from app.domain import rule_registry as rr
from app.domain.priority import judge_data_state, judge_priority
from app.domain.risk import RiskInput

DEFAULT_SAMPLE_LIMIT = rr.__dict__.get("DEFAULT_REPLAY_LIMIT", 470)


@dataclass(slots=True)
class OverrideError(ValueError):
    """候选阈值覆盖写错了（未知 rule_id 或未知 threshold 键）。"""

    message: str

    def __str__(self) -> str:
        return self.message


@dataclass(slots=True)
class DayShift:
    """一天在候选阈值下的判定变化。"""

    date: Any
    baseline_priority: str
    candidate_priority: str
    changed_rules: tuple[str, ...]

    @property
    def changed(self) -> bool:
        return self.baseline_priority != self.candidate_priority


@dataclass(slots=True)
class CalibrationReport:
    """对照回放结果。"""

    overrides: dict[str, dict[str, float]]
    total: int
    changed: int
    shifts: list[DayShift] = field(default_factory=list)

    @property
    def change_rate(self) -> float:
        return self.changed / self.total if self.total else 0.0

    def migration_matrix(self) -> dict[str, int]:
        """优先级迁移统计，如 ``{"P2 -> P1": 3, "P1 -> P2": 1}``。"""
        out: dict[str, int] = {}
        for shift in self.shifts:
            if not shift.changed:
                continue
            key = f"{shift.baseline_priority} -> {shift.candidate_priority}"
            out[key] = out.get(key, 0) + 1
        return out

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
    overrides: dict[str, dict[str, float]],
    *,
    base: dict[str, rr.RuleSpec] | None = None,
) -> dict[str, rr.RuleSpec]:
    """按 ``overrides`` 覆盖阈值，返回**新的**规则集（不改动全局 ``RULES``）。"""
    source = base if base is not None else rr.effective_rules()
    unknown_rules = sorted(set(overrides) - set(source))
    if unknown_rules:
        raise OverrideError(f"未知规则：{unknown_rules}；可用：{sorted(source)}")

    out: dict[str, rr.RuleSpec] = {}
    for rule_id, spec in source.items():
        patch = overrides.get(rule_id)
        if not patch:
            out[rule_id] = spec
            continue
        unknown_keys = sorted(set(patch) - set(spec.thresholds))
        if unknown_keys:
            raise OverrideError(
                f"规则 {rule_id} 没有这些阈值键：{unknown_keys}；"
                f"可用：{sorted(spec.thresholds)}"
            )
        merged = {**spec.thresholds, **patch}
        out[rule_id] = replace(spec, thresholds=merged)
    return out


def evaluate_with(rules: dict[str, rr.RuleSpec], inp: RiskInput) -> str:
    """用指定规则集求值，返回优先级字符串。"""
    state_inp = inp.to_state_input()
    state, _ = judge_data_state(state_inp)
    result = judge_priority(state_inp, state, specs=tuple(rules.values()))
    return result.priority.value
