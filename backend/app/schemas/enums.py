"""全局枚举：前后端契约与业务状态取值来源。"""

from __future__ import annotations

from enum import StrEnum


class QualityLevel(StrEnum):
    REPORT = "report"
    CAPABILITY = "capability"
    ADJUSTMENT = "adjustment"
    HIGH_RISK = "highRisk"


class QualityGrade(StrEnum):
    OK = "ok"
    PARTIAL = "partial"
    INSUFFICIENT = "insufficient"


class ConflictSeverity(StrEnum):
    IRRELEVANT = "irrelevant"
    AFFECTS_CONCLUSION = "affectsConclusion"
    AFFECTS_SAFETY = "affectsSafety"


class ConflictResolution(StrEnum):
    KEPT_SOURCE = "keptSource"
    FLAGGED = "flagged"
    BLOCKED = "blocked"


class DataState(StrEnum):
    """数据质量三态关卡：A 全景、B 纯负荷降级、C 仅关负荷类规则。"""

    FULL = "A"
    LOAD_ONLY = "B"
    FALLBACK = "C"


class PriorityLevel(StrEnum):
    """四级优先级：P1 强制休息、P2 减量、P3 进阶加量、P4 维持。"""

    REST = "P1"
    REDUCE = "P2"
    PROGRESS = "P3"
    MAINTAIN = "P4"


PRIORITY_ORDER: dict[PriorityLevel, int] = {
    PriorityLevel.REST: 3,
    PriorityLevel.REDUCE: 2,
    PriorityLevel.PROGRESS: 1,
    PriorityLevel.MAINTAIN: 0,
}


class Sport(StrEnum):
    RUNNING = "running"
    INDOOR_CARDIO = "indoorCardio"
    STRENGTH = "strength"
    MOBILITY = "mobility"


class SessionStatus(StrEnum):
    DRAFT = "draft"
    EVALUATED = "evaluated"
    CONFIRMED = "confirmed"
    UPLOADED = "uploaded"
    COMPLETED = "completed"
    SKIPPED = "skipped"


class TaskStatus(StrEnum):
    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"
    RETRY = "retry"
    UNKNOWN = "unknown"


class TaskType(StrEnum):
    GARMIN_SYNC = "garminSync"
    QUALITY_CHECK = "qualityCheck"
    STANDARDIZE = "standardize"
    BASELINE = "baseline"
    LOAD_ACWR = "loadAcwr"
    RISK_ASSESS = "riskAssess"
    DAILY_REPORT = "dailyReport"
    PLAN_UPLOAD = "planUpload"
    WEEKLY_PLAN = "weeklyPlan"
    MONTHLY_REPORT = "monthlyReport"
    RECOMPUTE = "recompute"


class AuditCategory(StrEnum):
    """审计事件分类（8 类）。"""

    DATA_SOURCE = "dataSource"
    QUALITY = "quality"
    CALCULATION = "calculation"
    RISK = "risk"
    PLAN_VERSION = "planVersion"
    UPLOAD = "upload"
    TASK = "task"
    MODEL_CHANGE = "modelChange"


class StrategyType(StrEnum):
    SEASON = "season"


class StrategyStatus(StrEnum):
    CANDIDATE = "candidate"
    VERIFIED = "verified"
    ACTIVE = "active"
    SUPERSEDED = "superseded"
    INVALID = "invalid"


class StrategyChangeType(StrEnum):
    AI_OPTIMIZE = "aiOptimize"
    MANUAL_RESTORE = "manualRestore"


class NotifyStatus(StrEnum):
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"


class FaultSeverity(StrEnum):
    GENERAL = "general"
    MAJOR = "major"


class MessageCategory(StrEnum):
    STRATEGY_VERSION = "strategyVersion"
    RISK = "risk"
    TASK_FAIL = "taskFail"
    NEED_ACTION = "needAction"


class MessageImportance(StrEnum):
    NORMAL = "normal"
    HIGH = "high"


class ErrorCode(StrEnum):
    VALIDATION = "E_VALIDATION"
    NOT_FOUND = "E_NOT_FOUND"
    DATA_MISSING = "E_DATA_MISSING"
    DATA_CONFLICT = "E_DATA_CONFLICT"
    DATA_CORRUPT = "E_DATA_CORRUPT"
    RISK_HIGH_BLOCK = "E_RISK_HIGH_BLOCK"
    TASK_IN_PROGRESS = "E_TASK_IN_PROGRESS"
    EXTERNAL_TIMEOUT = "E_EXTERNAL_TIMEOUT"
    EXTERNAL_UNKNOWN = "E_EXTERNAL_UNKNOWN"
    LLM_INVALID_OUTPUT = "E_LLM_INVALID_OUTPUT"
    RULE_NOT_VERIFIED = "E_RULE_NOT_VERIFIED"
    STRATEGY_NOT_VERIFIED = "E_STRATEGY_NOT_VERIFIED"
    STRATEGY_OPTIMIZE_PAUSED = "E_STRATEGY_OPTIMIZE_PAUSED"
    RECOVERY_NEED_CONFIRM = "E_RECOVERY_NEED_CONFIRM"
    WEATHER_UNAVAILABLE = "E_WEATHER_UNAVAILABLE"
    CONCURRENCY_CONFLICT = "E_CONCURRENCY_CONFLICT"


ERROR_HTTP_STATUS: dict[ErrorCode, int] = {
    ErrorCode.VALIDATION: 400,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.DATA_MISSING: 409,
    ErrorCode.DATA_CONFLICT: 409,
    ErrorCode.DATA_CORRUPT: 500,
    ErrorCode.RISK_HIGH_BLOCK: 409,
    ErrorCode.TASK_IN_PROGRESS: 409,
    ErrorCode.EXTERNAL_TIMEOUT: 502,
    ErrorCode.EXTERNAL_UNKNOWN: 502,
    ErrorCode.LLM_INVALID_OUTPUT: 502,
    ErrorCode.RULE_NOT_VERIFIED: 503,
    ErrorCode.STRATEGY_NOT_VERIFIED: 409,
    ErrorCode.STRATEGY_OPTIMIZE_PAUSED: 409,
    ErrorCode.RECOVERY_NEED_CONFIRM: 409,
    ErrorCode.WEATHER_UNAVAILABLE: 502,
    ErrorCode.CONCURRENCY_CONFLICT: 409,
}
