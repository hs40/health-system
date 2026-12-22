"""日报调整层级与单日完成度判定（纯逻辑、无 IO）。"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from app.domain.load import hr as hr_mod

ADJUSTMENT_PREFIX = "调整"
DURATION_TOLERANCE_MIN = 2.0
_INTENSITY_LIMIT_NOTE = "强度按全程平均心率所在区间判定（含热身冷身；设备无分段心率）"
_NO_TARGET_NOTE = "无强度目标，未做强度判定（仅按时长判定）"
_NO_HR_NOTE = "实际活动无平均心率，无法判定强度（仅按时长判定）"
_SCALAR_FIELDS = (
    "status", "planned_sport", "planned_min", "actual_min", "actual_volume_min",
    "adjusted", "target_zone", "actual_zone", "duration_met", "intensity_met",
)


class ExecutionStatus:
    COMPLETED = "completed"
    PARTIAL = "partial"
    MISSED = "missed"
    SUBSTITUTED = "substituted"
    ADJUSTED_COMPLETED = "adjustedCompleted"
    OTHER = "other"


@dataclass(slots=True)
class DailyAdjustment:
    """一条日报调整（叠加在周计划当天安排之上）。"""

    date: dt.date
    original_name: str
    adjusted_name: str
    reason: str = ""
    report_ref: str | None = None
    actual: str | None = None

    @property
    def is_adjusted(self) -> bool:
        return self.adjusted_name.startswith(ADJUSTMENT_PREFIX)


def apply_adjustment_name(original_name: str, adjusted_name_body: str) -> str:
    """生成日报调整后训练名：幂等前置 ``调整``。"""
    _ = original_name
    body = adjusted_name_body.strip()
    return body if body.startswith(ADJUSTMENT_PREFIX) else f"{ADJUSTMENT_PREFIX}{body}"


def card_view(
    original_name: str | None, adjustments: list[DailyAdjustment], *, date: dt.date,
) -> dict:
    """周计划卡片视图：原安排 / 调整后 / 原因 / 日报 / 实际。"""
    adj = next((a for a in adjustments if a.date == date), None)
    is_adj = bool(adj and adj.is_adjusted)
    return {
        "date": date.isoformat(), "original": original_name,
        "adjusted": adj.adjusted_name if adj else None, "is_adjusted": is_adj,
        "badge": "日报已调整" if is_adj else None, "reason": adj.reason if adj else None,
        "report_ref": adj.report_ref if adj else None, "actual": adj.actual if adj else None,
    }


@dataclass(slots=True)
class DayJudgment:
    """单日完成度判定结果（六态 + 时长/强度双达标 + 披露）。"""

    date: dt.date
    status: str | None = None
    planned_sport: str | None = None
    planned_min: float | None = None
    actual_min: float = 0.0
    actual_volume_min: float = 0.0
    actual_sports: tuple[str, ...] = ()
    adjusted: bool = False
    target_zone: str | None = None
    actual_zone: str | None = None
    duration_met: bool | None = None
    intensity_met: bool | None = None
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {
            "date": self.date.isoformat(), **{k: getattr(self, k) for k in _SCALAR_FIELDS},
            "actual_sports": list(self.actual_sports), "notes": list(self.notes),
        }

    @classmethod
    def from_dict(cls, data: dict) -> DayJudgment:
        return cls(
            date=dt.date.fromisoformat(str(data["date"])),
            **{k: data.get(k) for k in _SCALAR_FIELDS
               if k not in ("actual_min", "actual_volume_min", "adjusted")},
            actual_min=float(data.get("actual_min") or 0.0),
            actual_volume_min=float(data.get("actual_volume_min") or 0.0),
            actual_sports=tuple(data.get("actual_sports") or ()),
            adjusted=bool(data.get("adjusted")), notes=tuple(data.get("notes") or ()),
        )


def day_reason(j: DayJudgment) -> str | None:
    """单日差异原因；与计划一致返回 None。"""
    if j.status == ExecutionStatus.PARTIAL:
        parts = [
            *([f"时长不足（实际 {j.actual_min:g} / 计划 {j.planned_min:g} min）"]
              if j.duration_met is False else []),
            *([f"强度不符（实际 {j.actual_zone or '无心率'} / 计划 {j.target_zone}）"]
              if j.intensity_met is False else []),
        ]
        return "；".join(parts) or "部分完成"
    if j.status == ExecutionStatus.MISSED:
        return "未执行"
    if j.status == ExecutionStatus.SUBSTITUTED:
        actual = "、".join(j.actual_sports) or "无记录"
        return f"替代训练（实际 {actual} / 计划 {j.planned_sport or '无'}）"
    if j.status == ExecutionStatus.OTHER:
        return "；".join(j.notes) or "其他有记录的执行状态"
    return None


def build_week_execution(judgments: list[DayJudgment]) -> dict:
    """将一周的 :class:`DayJudgment` 聚成周报执行块（计划量与实际量分开统计）。"""
    judged = [j for j in judgments if j.status is not None]
    counts: dict[str, int] = {}
    for j in judged:
        assert j.status is not None
        counts[j.status] = counts.get(j.status, 0) + 1
    return {
        "status_counts": counts,
        "planned_volume_min": int(round(sum(j.planned_min or 0.0 for j in judged))),
        "actual_volume_min": int(round(sum(j.actual_volume_min for j in judged))),
        "adjusted_days": [j.date.isoformat() for j in judged if j.adjusted],
        "unjudged_days": [
            {"date": j.date.isoformat(), "reason": "；".join(j.notes) or "未判定"}
            for j in judgments if j.status is None
        ],
        "day_details": [{**j.to_dict(), "reason": day_reason(j)} for j in judged],
        "note": "计划训练量与实际训练负荷分开统计，不得混同（§12.4）",
    }


def _hr_zone(hr: float | None) -> str | None:
    if hr is None:
        return None
    idx = hr_mod.zone_index(float(hr), hr_mod.build_zones())
    return None if idx is None else hr_mod.ZONE_NAMES[idx]


def judge_day(
    date: dt.date, *, planned_sport: str | None, planned_min: float | None = None,
    target_zone: str | None = None, adjusted: bool = False,
    activities: list[dict] | None = None, counted_sports: frozenset[str] | None = None,
    as_of: dt.date | None = None,
) -> DayJudgment:
    """按优先级判定单日完成度：未到期 → 无计划 → 未执行 → 替代 → 时长/强度双达标。"""
    acts = list(activities or [])
    if counted_sports is not None:
        acts = [a for a in acts if str(a.get("sport")) in counted_sports]
    j = DayJudgment(
        date=date, planned_sport=planned_sport, planned_min=planned_min, adjusted=adjusted,
        target_zone=target_zone, actual_sports=tuple(sorted({str(a.get("sport")) for a in acts})),
    )
    if as_of is not None and date > as_of:
        j.notes = ("未到期，不做判定",)
        return j
    actual_min = sum(float(a.get("minutes") or 0.0) for a in acts)
    j.actual_min = j.actual_volume_min = round(actual_min, 1)
    if planned_sport is None:
        if acts:
            j.status = ExecutionStatus.SUBSTITUTED
        else:
            j.notes = ("无计划且无记录，不做判定",)
        return j
    if not acts:
        j.status = ExecutionStatus.MISSED
        return j
    matching = [a for a in acts if str(a.get("sport")) == planned_sport]
    if not matching:
        j.status = ExecutionStatus.SUBSTITUTED
        return j
    j.actual_min = round(sum(float(a.get("minutes") or 0.0) for a in matching), 1)
    hr_pairs = [
        (float(a["average_hr"]), max(0.0, float(a.get("minutes") or 0.0)))
        for a in matching
        if a.get("average_hr") is not None
    ]
    if hr_pairs:
        w_sum = sum(w for _, w in hr_pairs)
        avg_hr = (
            sum(hr * w for hr, w in hr_pairs) / w_sum
            if w_sum > 0
            else sum(hr for hr, _ in hr_pairs) / len(hr_pairs)
        )
        j.actual_zone = _hr_zone(avg_hr)
    if planned_min is None or planned_min <= 0:
        j.status, j.notes = ExecutionStatus.OTHER, ("计划时长缺失，无法判定时长",)
        return j
    j.duration_met = j.actual_min >= planned_min - DURATION_TOLERANCE_MIN
    if target_zone is None:
        j.notes = (_NO_TARGET_NOTE,)
    elif hr_pairs:
        j.intensity_met, j.notes = (j.actual_zone == target_zone), (_INTENSITY_LIMIT_NOTE,)
    else:
        j.notes = (_NO_HR_NOTE,)
    ok = j.duration_met and (j.intensity_met is not False)
    j.status = (
        (ExecutionStatus.ADJUSTED_COMPLETED if adjusted else ExecutionStatus.COMPLETED)
        if ok else ExecutionStatus.PARTIAL
    )
    return j


__all__ = [
    "ADJUSTMENT_PREFIX", "DURATION_TOLERANCE_MIN", "DailyAdjustment", "DayJudgment",
    "ExecutionStatus", "apply_adjustment_name", "build_week_execution", "card_view",
    "day_reason", "judge_day",
]
