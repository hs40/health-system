"""数据质量分级（纯计算）：按场景要求评估关键指标完整性与安全冲突。"""

from __future__ import annotations

from datetime import date

from app.schemas.domain import DataConflict, DataQualityReport
from app.schemas.enums import ConflictSeverity, QualityGrade, QualityLevel

_FULL_SET = frozenset({"resting_heart_rate", "hrv_last_night_avg", "sleep_duration_sec"})
REQUIRED_METRICS: dict[QualityLevel, frozenset[str]] = {
    QualityLevel.REPORT: frozenset({"resting_heart_rate", "sleep_duration_sec"}),
    QualityLevel.CAPABILITY: frozenset({"resting_heart_rate", "hrv_last_night_avg"}),
    QualityLevel.ADJUSTMENT: _FULL_SET,
    QualityLevel.HIGH_RISK: _FULL_SET,
}


def grade(
    on_date: date,
    level: QualityLevel,
    present_metrics: set[str],
    conflicts: list[DataConflict] | None = None,
    notes: list[str] | None = None,
) -> DataQualityReport:
    """按档位评估数据质量，返回可复现质量报告。"""
    conflicts = conflicts or []
    note_list = list(notes or [])
    required = REQUIRED_METRICS[level]
    missing = sorted(required - set(present_metrics))

    if not missing:
        grade_value = QualityGrade.OK
    elif len(missing) < len(required):
        grade_value = QualityGrade.PARTIAL
    else:
        grade_value = QualityGrade.INSUFFICIENT

    if any(c.severity == ConflictSeverity.AFFECTS_SAFETY for c in conflicts):
        grade_value = QualityGrade.INSUFFICIENT
        note_list.append("存在影响安全决策的关键冲突，已降级为「不足」")
    if missing:
        note_list.append(f"缺失关键指标：{'、'.join(missing)}")

    return DataQualityReport(
        date=on_date,
        level=level,
        missing=missing,
        conflicts=conflicts,
        grade=grade_value,
        notes=note_list,
    )


def may_generate_plan(report: DataQualityReport) -> bool:
    return report.grade != QualityGrade.INSUFFICIENT
