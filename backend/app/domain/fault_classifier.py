"""故障分类纯逻辑：区分「重大故障（需人工确认恢复）」与「一般技术故障」。"""

from __future__ import annotations

from enum import StrEnum


class FaultKind(StrEnum):
    SAFETY = "safety"
    DATA_TRUST = "dataTrust"
    DECISION = "decision"
    STRATEGY_DEP = "strategyDependency"
    GENERAL_TECH = "generalTech"


MAJOR_KINDS = {
    FaultKind.SAFETY,
    FaultKind.DATA_TRUST,
    FaultKind.DECISION,
    FaultKind.STRATEGY_DEP,
}


def classify_fault(kind: FaultKind | str) -> str:
    k = kind if isinstance(kind, FaultKind) else FaultKind(kind)
    return "major" if k in MAJOR_KINDS else "general"


def needs_user_confirm(severity: str) -> bool:
    return severity == "major"


RECOVERY_STEPS: tuple[str, ...] = (
    "修复重大故障",
    "系统执行恢复前校验",
    "确认故障已解决",
    "确认原有季节策略及其依赖仍然有效",
    "确认硬性安全规则有效",
    "生成恢复校验报告",
    "报告校验结果、修复措施、剩余风险和恢复影响",
    "等待用户明确确认",
    "用户同意后，恢复季节策略优化",
    "记录确认人、确认时间、确认内容和恢复结果",
)
