"""API 层契约：请求与响应模型（所有公开类名与属性严格对齐 OpenAPI 契约）。"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.schemas.domain import (
    AuditEvent,
    Baseline,
    DailyReport,
    DataQualityReport,
    EnvironmentDaily,
    FaultRecoveryTask,
    Message,
    RawDailyRef,
    StrategyEvent,
    StrategyVersion,
    TaskRun,
    TrainingSession,
    WeekPlanDay,
)
from app.schemas.enums import ErrorCode


# ---- 通用 / 错误 ----
class ApiErrorDetail(BaseModel):
    code: ErrorCode
    message: str
    detail: dict = Field(default_factory=dict)


class ApiError(BaseModel):
    error: ApiErrorDetail


# ---- 报告与 12 周计划 ----
class WeeklyReport(BaseModel):
    week_start: date
    review: dict = Field(default_factory=dict)
    plan_vs_actual: dict = Field(default_factory=dict)
    execution: dict = Field(default_factory=dict)
    load: dict = Field(default_factory=dict)
    recovery: dict = Field(default_factory=dict)
    goal_progress: dict = Field(default_factory=dict)
    lifestyle: dict | None = None
    deviation_reason: str | None = None
    strategy: dict | None = None
    strategy_changes: list[dict] = Field(default_factory=list)
    algo_versions: dict[str, str] = Field(default_factory=dict)


class MonthlyReport(BaseModel):
    month: str
    review: dict = Field(default_factory=dict)
    adherence: float | None = None
    goal_progress: dict = Field(default_factory=dict)
    long_term_adjustment: str | None = None
    strategy: dict | None = None
    strategy_changes: list[dict] = Field(default_factory=list)
    algo_versions: dict[str, str] = Field(default_factory=dict)


class Plan12WeekItem(BaseModel):
    week_index: int
    week_start: date
    week_end: date
    phase: str
    sse_phase: str = ""
    loading_wave: str = "step_3_1"
    focus: str
    season: str = ""
    season_focus: str = ""
    season_weights: dict[str, float] = Field(default_factory=dict)
    long_term_priority: list[str] = Field(default_factory=list)
    target_load_factor: float
    evaluation_due: bool = False
    running_sessions: int = 0
    strength_sessions: int = 0
    mobility_sessions: int = 0
    key_workout: str = ""
    adaptation_note: str = ""
    cr_advisories: list[str] = Field(default_factory=list)
    weekly_pattern_sets: dict[str, float] = Field(default_factory=dict)


class Plan12Week(BaseModel):
    start_date: date
    weeks: list[Plan12WeekItem] = Field(default_factory=list)
    goal_weights: dict[str, float] = Field(default_factory=dict)
    goal_priorities: list[str] = Field(default_factory=list)
    capability_ref: str | None = None
    roll_summary: str | None = None
    night_shift_days: list[date] = Field(default_factory=list)
    no_night_shift_weeks: list[date] = Field(default_factory=list)
    confirmed_schedule_weeks: list[date] = Field(default_factory=list)
    strategy: dict | None = None


class Plan12WeekGenerateRequest(BaseModel):
    start_date: date | None = None
    night_shift_days: list[date] = Field(default_factory=list)
    no_night_shift_weeks: list[date] = Field(default_factory=list)
    confirmed_schedule_weeks: list[date] | None = None
    force_new_cycle: bool = False
    roll_from_previous: bool = True
    use_llm: bool = True


class Plan12WeekScheduleUpdateRequest(BaseModel):
    anchor_date: date | None = None
    night_shift_days: list[date] = Field(default_factory=list)
    no_night_shift_weeks: list[date] = Field(default_factory=list)
    confirmed_schedule_weeks: list[date] = Field(default_factory=list)


# ---- 周计划 ----
class PlanConflict(BaseModel):
    days: list[str] = Field(default_factory=list)
    kind: str = ""
    severity: str = "info"
    hard_block: bool = False
    message: str = ""
    source: str = "rule"


class PlanEvaluation(BaseModel):
    week_start: date
    findings: list[str] = Field(default_factory=list)
    suggestions: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    structured_conflicts: list[PlanConflict] = Field(default_factory=list)
    hard_block: bool = False
    risk_notes: list[str] = Field(default_factory=list)
    evaluated_at: datetime


class WeekPlanCard(BaseModel):
    date: date
    original: str | None = None
    adjusted: str | None = None
    is_adjusted: bool = False
    badge: str | None = None
    reason: str | None = None
    report_ref: str | None = None
    actual: str | None = None


class WeeklyPlan(BaseModel):
    week_start: date
    days: list[WeekPlanDay] = Field(default_factory=list)
    status: str = "draft"
    version: int = 1
    strategy: dict | None = None
    cards: dict[str, WeekPlanCard] = Field(default_factory=dict)
    conflicts: list[PlanConflict] = Field(default_factory=list)
    has_hard_block: bool = False
    has_confirmed_version: bool = False
    propagation_note: str | None = None
    evaluation: PlanEvaluation | None = None


class WeeklyPlanGenerateRequest(BaseModel):
    night_shift_days: list[date] = Field(default_factory=list)
    no_night_shift: bool = False


class UploadResult(BaseModel):
    session_id: str
    status: str
    garmin_workout_id: int | None = None
    garmin_scheduled_id: int | None = None
    message: str | None = None


# ---- 数据序列与标准层 ----
class SeriesPoint(BaseModel):
    date: date
    value: float


class SeriesResponse(BaseModel):
    metric: str
    points: list[SeriesPoint] = Field(default_factory=list)


class HrZone(BaseModel):
    name: str
    low_pct: float
    high_pct: float
    low_bpm: int
    high_bpm: int


class HrParamsView(BaseModel):
    max_hr: int
    rest_hr: int
    method: str
    hrr: int
    zones: list[HrZone] = Field(default_factory=list)


class NotComputableItem(BaseModel):
    activity_id: str
    sport: str
    raw: float = 0.0
    score: float = 0.0
    display: int | None = None
    reference_load: float = 0.0
    computed: bool = False
    reason: str = ""
    verification_status: str = ""
    verification_note: str = ""


class LoadSeriesDay(BaseModel):
    date: date
    total: float
    by_sport: dict[str, float] = Field(default_factory=dict)
    acwr: float | None = None
    acwr_state: str
    acwr_note: str | None = None
    ctl_42d: float = 0.0
    atl_7d: float = 0.0
    tsb_42d: float = 0.0
    acwr_42d: float | None = None
    monotony_7d: float | None = None
    weekly_strain: float | None = None
    acwr_uncertain: bool = False
    hrss_load: float | None = None
    aerobic_trimp: float | None = None
    aerobic_hrss: float | None = None
    aerobic_rtss: float | None = None
    strength_volume_load_kg: float | None = None
    strength_effective_sets: float | None = None
    strength_pattern_sets: dict[str, float] = Field(default_factory=dict)
    combined_calibrated_load: float | None = None
    aerobic_acwr_28d: float | None = None
    aerobic_acwr_zone: str | None = None
    aerobic_cv_pct: float | None = None
    strength_acwr_28d: float | None = None
    strength_acwr_zone: str | None = None
    strength_volume_7d_kg: float | None = None
    strength_volume_28d_ewma: float | None = None
    combined_acwr_28d: float | None = None
    activity_temp_c: float | None = None
    activity_altitude_m: float | None = None
    activity_wbgt_c: float | None = None
    activity_temp_source: str | None = None
    aerobic_efficiency: float | None = None
    not_computable: list[NotComputableItem] = Field(default_factory=list)
    unverified_sports: dict[str, str] = Field(default_factory=dict)


class LoadSeriesResponse(BaseModel):
    start: date
    end: date
    days: list[LoadSeriesDay] = Field(default_factory=list)
    hr_params: HrParamsView
    reference_loads: dict[str, float] = Field(default_factory=dict)
    vl_to_hrss_k: float | None = None
    vl_ref_kg: float | None = None
    algo_versions: dict[str, str] = Field(default_factory=dict)


class StandardDetail(BaseModel):
    date: date
    metrics: dict[str, Any] = Field(default_factory=dict)
    source_refs: list[RawDailyRef] = Field(default_factory=list)


# ---- 运维 / 同步 / 故障 / 消息 / 环境 / 策略 ----
class DepStatus(BaseModel):
    name: str
    ok: bool
    detail: str | None = None


class HealthResponse(BaseModel):
    status: str
    version: str
    risk_rule_version: str
    deps: list[DepStatus] = Field(default_factory=list)


class SyncRequest(BaseModel):
    mode: str = "incremental"
    task: str | None = None
    date: str | None = None
    refresh: bool = False

    @field_validator("date")
    @classmethod
    def _validate_iso_date(cls, v: str | None) -> str | None:
        if v is None:
            return None
        try:
            date.fromisoformat(v)
        except ValueError as exc:
            raise ValueError(f"非法日期格式（需 YYYY-MM-DD）: {v}") from exc
        return v


class TaskListResponse(BaseModel):
    tasks: list[TaskRun] = Field(default_factory=list)


class DataChangeRequest(BaseModel):
    earliest_affected_date: date
    kind: str = "correction"
    detail: dict = Field(default_factory=dict)


class AuditListResponse(BaseModel):
    events: list[AuditEvent] = Field(default_factory=list)


class EnvironmentResponse(EnvironmentDaily):
    pass


class LocationsResponse(BaseModel):
    locations: list[str] = Field(default_factory=list)


class LocationsUpdateRequest(BaseModel):
    locations: list[str] = Field(default_factory=list)


class StrategyResponse(StrategyVersion):
    pass


class StrategyListResponse(BaseModel):
    versions: list[StrategyVersion] = Field(default_factory=list)


class StrategyEventListResponse(BaseModel):
    events: list[StrategyEvent] = Field(default_factory=list)


class StrategyOptimizeRequest(BaseModel):
    payload: dict | None = None
    change_reason: str = "AI 优化生成候选"
    evidence_summary: str = ""
    expected_effect: str = ""


class StrategyRestoreRequest(BaseModel):
    reason: str = "用户手动恢复"


class FaultListResponse(BaseModel):
    faults: list[FaultRecoveryTask] = Field(default_factory=list)


class PrecheckResponse(BaseModel):
    fault: FaultRecoveryTask


class FaultReportRequest(BaseModel):
    kind: str
    impact_scope: str = ""
    fix_measures: str = ""


class MessageListResponse(BaseModel):
    items: list[Message] = Field(default_factory=list)
    unread_count: int = 0


class MessageDeleteRequest(BaseModel):
    ids: list[str] = Field(default_factory=list)


class MessageDeleteResponse(BaseModel):
    deleted: int = 0


# ---- 运动训练页面 ----
class CalendarItem(BaseModel):
    seq: int
    activity_id: str
    type: str
    label: str
    emoji: str
    color: str
    template: str
    name: str = ""
    duration_sec: int = 0
    distance_km: float | None = None
    avg_hr: float | None = None
    start_time: str = ""


class CalendarDay(BaseModel):
    date: str
    items: list[CalendarItem] = Field(default_factory=list)


class CalendarType(BaseModel):
    key: str
    label: str
    emoji: str
    color: str
    template: str


class CalendarResponse(BaseModel):
    ym: str
    filter: str
    prev_ym: str
    next_ym: str
    types: list[CalendarType] = Field(default_factory=list)
    days: list[CalendarDay] = Field(default_factory=list)


class MetricRow(BaseModel):
    label: str
    value: str


class HrZoneRow(BaseModel):
    name: str
    low_bpm: int
    high_bpm: int
    seconds: int


class HrZoneStats(BaseModel):
    zones: list[HrZoneRow] = Field(default_factory=list)
    counted_seconds: int
    below_zone_seconds: int
    missing_seconds: int
    method: str
    max_hr: int
    rest_hr: int


class HrPoint(BaseModel):
    t: str | None = None
    hr: float | None = None


class TrainingEffect(BaseModel):
    label: str
    label_raw: str | None = None
    aerobic: str | None = None
    anaerobic: str | None = None


class SegmentRow(BaseModel):
    index: int | None = None
    kind: Literal["exercise", "rest"] | None = None
    label: str | None = None
    key: str | None = None
    name_zh: str | None = None
    intensity: str | None = None
    duration_sec: float = 0
    distance_m: float | None = None
    avg_hr: float | None = None
    max_hr: float | None = None
    reps: int | None = None
    weight_kg: float | None = None


class StrengthTimeline(BaseModel):
    segments: list[SegmentRow] = Field(default_factory=list)
    active_seconds: float
    rest_seconds: float
    formal_exercise_count: int
    formal_exercises: list[str] = Field(default_factory=list)


class _MuscleTagBase(BaseModel):
    code: str
    zh: str
    en: str


class ExerciseMuscleTag(_MuscleTagBase):
    pass


class MuscleRow(_MuscleTagBase):
    primary_moves: list[str] = Field(default_factory=list)
    secondary_moves: list[str] = Field(default_factory=list)


class MuscleRegion(_MuscleTagBase):
    level: Literal["primary", "secondary", "none"]


class ExerciseDetailInfo(BaseModel):
    key: str
    name_zh: str
    name_en: str
    workout_types: list[str] = Field(default_factory=list)
    primary_muscles: list[ExerciseMuscleTag] = Field(default_factory=list)
    secondary_muscles: list[ExerciseMuscleTag] = Field(default_factory=list)
    equipments: list[str] = Field(default_factory=list)
    equipments_zh: list[str] = Field(default_factory=list)
    has_detail: bool = False
    difficulty: str | None = None
    description: str | None = None
    steps: list[str] = Field(default_factory=list)
    tips: list[str] = Field(default_factory=list)
    image_url: str | None = None
    garmin_url: str | None = None


class SwimmingLength(BaseModel):
    stroke: str | None = None
    duration_sec: float
    strokes: float | None = None
    avg_speed: float | None = None
    length_type: str | None = None


class SwimmingData(BaseModel):
    distance_m: float | None = None
    pool_length_m: float | None = None
    strokes: float | None = None
    active_lengths: float | None = None
    average_swolf: float | None = None
    stroke_types: list[str] = Field(default_factory=list)
    lengths: list[SwimmingLength] = Field(default_factory=list)


DetailTemplate = Literal["running", "indoor_cardio", "hiit", "strength", "swimming", "other"]
HrDataState = Literal["ok", "no_hr_samples", "fit_missing"]


class ActivityDetail(BaseModel):
    activity_id: str
    type: str
    label: str
    template: DetailTemplate
    name: str
    duration_sec: int
    metrics: list[MetricRow] = Field(default_factory=list)
    hr_zones: HrZoneStats
    hr_series: list[HrPoint] = Field(default_factory=list)
    hr_data_state: HrDataState
    training_effect: TrainingEffect
    segments: list[SegmentRow] = Field(default_factory=list)
    timeline: StrengthTimeline | None = None
    muscle_table: list[MuscleRow] | None = None
    muscles: list[MuscleRegion] | None = None
    swimming: SwimmingData | None = None
    running_dynamics: dict | None = None
    exercise_details: dict[str, ExerciseDetailInfo] = Field(default_factory=dict)


class DetailResponse(BaseModel):
    date: str
    seq: int
    total: int
    has_training: bool
    prev_date: str
    next_date: str
    activity: ActivityDetail | None = None


class SyncDatasetStatus(BaseModel):
    files: int
    latest: str


class SyncLedgerSummary(BaseModel):
    rows: int
    failed: int


class SyncVerificationSummary(BaseModel):
    report: str
    generated_at: str | None = None
    diff: int | None = None
    error: str | None = None


class SyncStatusResponse(BaseModel):
    generated_at: str
    datasets: dict[str, SyncDatasetStatus] = Field(default_factory=dict)
    sync_ledger: SyncLedgerSummary
    last_verification: SyncVerificationSummary | None = None


class HealthBackfillRequest(BaseModel):
    since: str = Field(description="起始日期 YYYY-MM-DD（含）")
    until: str | None = Field(default=None, description="结束日期 YYYY-MM-DD（默认今天）")
    force: bool = Field(
        default=False,
        description="是否允许覆盖超出 5 天滚动窗口的历史日期（旧版仍留痕 _superseded/）",
    )


# ---- 运行时配置与教练 v2 ----
class _LlmConfigBase(BaseModel):
    provider: str = "deepseek"
    base_url: str = "https://api.deepseek.com/v1"
    model_daily: str = "deepseek-chat"
    model_reasoning: str = "deepseek-reasoner"


class LlmConfigView(_LlmConfigBase):
    has_api_key: bool = False
    api_key_masked: str | None = None


class LlmConfigUpdate(_LlmConfigBase):
    api_key: str | None = None
    clear_api_key: bool = False


class SystemConfigResponse(BaseModel):
    llm: LlmConfigView
    hr_max_bpm: int = 180
    hr_rest_bpm: int = 52
    hr_zones: list[HrZone] = Field(default_factory=list)
    dumbbell_weights_kg: list[float] = Field(default_factory=list)
    dumbbell_is_pair: bool = True
    auto_upload_daily_plan: bool = False
    equipment_tier: str = "tier1_home"
    has_pullup_bar: bool = True
    pullup_stage: int = 1
    pullup_hang_sec: int = 25
    age: int = 40
    sex: str = "male"
    lthr_bpm: int | None = None
    lt_pace_sec_per_km: float | None = None


class SystemConfigUpdateRequest(BaseModel):
    llm: LlmConfigUpdate | None = None
    hr_max_bpm: int | None = Field(default=None, ge=120, le=220)
    hr_rest_bpm: int | None = Field(default=None, ge=30, le=100)
    dumbbell_weights_kg: list[float] | None = None
    dumbbell_is_pair: bool | None = None
    equipment_tier: str | None = None
    has_pullup_bar: bool | None = None
    pullup_stage: int | None = Field(default=None, ge=1, le=4)
    pullup_hang_sec: int | None = Field(default=None, ge=0, le=300)
    age: int | None = Field(default=None, ge=16, le=90)
    sex: str | None = None
    lthr_bpm: int | None = Field(default=None, ge=100, le=210)
    lt_pace_sec_per_km: float | None = Field(default=None, ge=150, le=900)


class LlmTestRequest(BaseModel):
    model: str | None = None


class LlmTestResponse(BaseModel):
    ok: bool
    provider: str
    model: str
    latency_ms: int = 0
    reply_keys: list[str] = Field(default_factory=list)
    error: str | None = None


class AthleteProfileResponse(BaseModel):
    id: str
    assessed_at: datetime
    window_recent_days: int
    history_days: int
    metrics_summary: dict = Field(default_factory=dict)
    ai_assessment: dict = Field(default_factory=dict)
    model_used: str = ""
    version: int = 1


class DailyProposalResponse(BaseModel):
    id: str
    date: date
    kind: str = "daily_adjustment"
    decision: str
    readiness_score: int | None = None
    original_session: TrainingSession | None = None
    proposed_session: TrainingSession | None = None
    evidence: dict = Field(default_factory=dict)
    coach_rationale: str = ""
    source: str = "llm"
    status: str = "pending"
    garmin_workout_id: int | None = None
    confirmed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class DailyProposalConfirmRequest(BaseModel):
    action: Literal["confirm_proposed", "keep_original"] = "confirm_proposed"
    edited_session: TrainingSession | None = None
    sync_garmin: bool = True


class DailyProposalConfirmResponse(BaseModel):
    proposal: DailyProposalResponse
    session: TrainingSession | None = None
    garmin_upload: UploadResult | None = None


class WeeklySyncGarminItem(BaseModel):
    date: date
    session_id: str | None = None
    name: str | None = None
    status: str
    garmin_workout_id: int | None = None
    message: str | None = None


class WeeklySyncGarminResponse(BaseModel):
    week_start: date
    synced_count: int = 0
    items: list[WeeklySyncGarminItem] = Field(default_factory=list)


class BenchmarkCreateRequest(BaseModel):
    test_date: date | None = None
    category: str
    metric_key: str
    value: float
    unit: str = ""
    body_weight_kg: float | None = Field(default=None, ge=25, le=250)
    notes: str | None = None
    meta: dict | None = None


class BenchmarkItemResponse(BaseModel):
    id: str
    test_date: str
    category: str
    metric_key: str
    value: float
    unit: str = ""
    body_weight_kg: float | None = None
    notes: str | None = None


class BenchmarkListResponse(BaseModel):
    items: list[BenchmarkItemResponse] = Field(default_factory=list)
    latest_by_metric: dict[str, float] = Field(default_factory=dict)
    evaluation: dict = Field(default_factory=dict)
    auto_derived: dict[str, Any] = Field(default_factory=dict)
    recommended_tests: list[dict[str, Any]] = Field(default_factory=list)


class BenchmarkScheduleTestRequest(BaseModel):
    test_key: str
    target_date: date | None = None


class BenchmarkScheduleTestResponse(BaseModel):
    week_start: str
    scheduled_date: str
    test_key: str
    session_name: str
    message: str


__all__ = [
    "ActivityDetail", "ApiError", "ApiErrorDetail", "AthleteProfileResponse", "AuditListResponse",
    "Baseline", "BenchmarkCreateRequest", "BenchmarkItemResponse", "BenchmarkListResponse",
    "BenchmarkScheduleTestRequest", "BenchmarkScheduleTestResponse", "CalendarDay", "CalendarItem",
    "CalendarResponse", "CalendarType", "DailyProposalConfirmRequest",
    "DailyProposalConfirmResponse",
    "DailyProposalResponse", "DailyReport", "DataChangeRequest", "DataQualityReport", "DepStatus",
    "DetailResponse", "DetailTemplate", "EnvironmentDaily", "EnvironmentResponse",
    "ExerciseDetailInfo", "ExerciseMuscleTag", "FaultListResponse", "FaultRecoveryTask",
    "FaultReportRequest", "HealthBackfillRequest", "HealthResponse", "HrDataState", "HrParamsView",
    "HrPoint", "HrZone", "HrZoneRow", "HrZoneStats", "LlmConfigUpdate", "LlmConfigView",
    "LlmTestRequest", "LlmTestResponse", "LoadSeriesDay", "LoadSeriesResponse", "LocationsResponse",
    "LocationsUpdateRequest", "Message", "MessageDeleteRequest", "MessageDeleteResponse",
    "MessageListResponse", "MetricRow", "MonthlyReport", "MuscleRegion", "MuscleRow",
    "NotComputableItem", "Plan12Week", "Plan12WeekGenerateRequest", "Plan12WeekItem",
    "Plan12WeekScheduleUpdateRequest", "PlanConflict", "PlanEvaluation", "PrecheckResponse",
    "SegmentRow", "SeriesPoint", "SeriesResponse", "StandardDetail", "StrategyEvent",
    "StrategyEventListResponse", "StrategyListResponse", "StrategyOptimizeRequest",
    "StrategyResponse", "StrategyRestoreRequest", "StrategyVersion", "StrengthTimeline",
    "SwimmingData", "SwimmingLength", "SyncDatasetStatus", "SyncLedgerSummary", "SyncRequest",
    "SyncStatusResponse", "SyncVerificationSummary", "SystemConfigResponse",
    "SystemConfigUpdateRequest", "TaskListResponse", "TrainingEffect", "TrainingSession",
    "UploadResult", "WeekPlanCard", "WeeklyPlan", "WeeklyPlanGenerateRequest", "WeeklyReport",
    "WeeklySyncGarminItem", "WeeklySyncGarminResponse",
]
