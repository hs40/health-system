"""风险引擎核心：数据质量三态关卡 + 四级优先级判定（纯函数、无 IO）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from app.domain import rule_registry as rr
from app.domain.rule_registry import hrv_available
from app.schemas.enums import DataState, PriorityLevel

_CORE_RECOVERY = ("hrv_status", "sleep_score", "body_battery_morning")
_PRIORITY_RANK = {"P1": 0, "P2": 1, "P3": 2, "P4": 3}
_PROGRESS_KEYS = ("progress_duration_pct", "progress_strength_pct", "progress_strength_reps")


@dataclass(slots=True)
class DataStateInput:
    """判定所需的全部维度（扁平、无嵌套）。"""

    on_date: date
    acwr_ratio: float | None = None
    acwr_stale: bool = False
    acwr_source_date: date | None = None
    hrv_status: str | None = None
    hrv_last_night_avg: float | None = None
    hrv_baseline: float | None = None
    rhr_today: int | None = None
    rhr_baseline: float | None = None
    sleep_score: int | None = None
    body_battery_morning: int | None = None
    hrv_balanced_streak: int = 0
    sleep_hours: float | None = None
    tsb: float | None = None
    monotony_7d: float | None = None
    training_streak_days: int = 0
    hrv_low_upper: float | None = None
    hrv_baseline_std: float | None = None
    hrv_baseline_mature: bool = True
    rhr_baseline_mature: bool = True
    is_night_shift_today: bool = False
    is_night_shift_yesterday: bool = False
    alcohol_prev: bool = False
    spo2_lowest: int | None = None
    pain_warning_flag: bool = False


def judge_data_state(inp: DataStateInput) -> tuple[DataState, list[str]]:
    """返回 ``(数据状态, 缺失项清单)``。"""
    missing = [
        k for k, absent in (
            ("acwr_ratio", inp.acwr_ratio is None),
            ("hrv_status", not hrv_available(inp.hrv_status)),
            ("sleep_score", inp.sleep_score is None),
            ("body_battery_morning", inp.body_battery_morning is None),
            ("rhr", inp.rhr_today is None),
        ) if absent
    ]
    if inp.acwr_ratio is None:
        return DataState.FALLBACK, missing
    return (
        DataState.LOAD_ONLY if any(m in missing for m in _CORE_RECOVERY) else DataState.FULL
    ), missing


@dataclass(slots=True)
class PriorityResult:
    """四级优先级判定输出。"""

    priority: PriorityLevel
    triggered_rules: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    blocks_generate: bool = False
    blocks_upload: bool = False
    volume_halved: bool = False
    intensity_reduced: bool = False
    floored_at_recovery_template: bool = False
    progress_duration_pct: tuple[int, int] | None = None
    progress_strength_pct: tuple[float, float] | None = None
    progress_strength_reps: tuple[int, int] | None = None
    acwr_stale: bool = False
    acwr_source_date: date | None = None


def judge_priority(
    inp: DataStateInput, state: DataState, *, specs: tuple[rr.RuleSpec, ...] | None = None,
) -> PriorityResult:
    """按注册表收集命中规则 → 取最高优先级组 → 导出动作标志并集；无人命中则 P4 兜底。"""
    fired = [
        s for s in (specs if specs is not None else rr.ordered_specs())
        if s.condition is not None and s.condition(inp, state, s.thresholds)
    ]
    if not fired:
        return PriorityResult(
            priority=PriorityLevel.MAINTAIN,
            acwr_stale=inp.acwr_stale, acwr_source_date=inp.acwr_source_date,
        )
    top_rank = min(_PRIORITY_RANK[s.priority] for s in fired)
    group = [s for s in fired if _PRIORITY_RANK[s.priority] == top_rank]
    head = group[0]
    vol, inten = any(s.adjust_volume for s in group), any(s.adjust_intensity for s in group)
    res = PriorityResult(
        priority=PriorityLevel(head.priority), triggered_rules=[s.rule_id for s in group],
        reasons=[s.reason(inp, s.thresholds) for s in group if s.reason is not None],
        blocks_generate=any(s.hard_block_generate for s in group),
        blocks_upload=any(s.hard_block_upload for s in group),
        volume_halved=vol, intensity_reduced=inten, floored_at_recovery_template=vol and inten,
        acwr_stale=inp.acwr_stale, acwr_source_date=inp.acwr_source_date,
    )
    for k in _PROGRESS_KEYS:
        if k in head.params:
            setattr(res, k, head.params[k])
    return res
