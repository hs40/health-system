"""领域模型（Pydantic）：统一数据、计算、策略、训练、日报与运维契约。"""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, Field

from app.schemas.enums import (
    AuditCategory,
    ConflictResolution,
    ConflictSeverity,
    DataState,
    FaultSeverity,
    MessageCategory,
    MessageImportance,
    PriorityLevel,
    QualityGrade,
    QualityLevel,
    SessionStatus,
    Sport,
    StrategyChangeType,
    StrategyStatus,
    TaskStatus,
)


class RawDailyRef(BaseModel):
    source: str
    dataset: str
    date: date
    path: str
    fetched_at: datetime


class StandardDaily(BaseModel):
    date: date
    resting_heart_rate: int | None = None
    min_heart_rate: int | None = None
    max_heart_rate: int | None = None
    sleep_duration_sec: int | None = None
    sleep_start_ts: datetime | None = None
    sleep_end_ts: datetime | None = None
    hrv_last_night_avg: float | None = None
    hrv_low_upper: float | None = None
    hrv_balanced_low: float | None = None
    hrv_balanced_high: float | None = None
    hrv_weekly_avg: float | None = None
    hrv_status: str | None = None
    body_battery_wake: int | None = None
    sleep_score: int | None = None
    body_battery_morning: int | None = None
    weight_kg: float | None = None
    steps: int | None = None
    active_calories: int | None = None
    intensity_moderate_min: int | None = None
    intensity_vigorous_min: int | None = None
    spo2_avg: float | None = None
    respiration_avg: float | None = None
    source_refs: list[RawDailyRef] = Field(default_factory=list)


class DataConflict(BaseModel):
    metric: str
    values: list[dict] = Field(default_factory=list)
    severity: ConflictSeverity
    resolution: ConflictResolution


class DataQualityReport(BaseModel):
    date: date
    level: QualityLevel
    missing: list[str] = Field(default_factory=list)
    conflicts: list[DataConflict] = Field(default_factory=list)
    grade: QualityGrade
    notes: list[str] = Field(default_factory=list)


class Baseline(BaseModel):
    metric: str
    version: int
    window_days: int
    mean: float
    std: float
    p10: float
    p90: float
    mature: bool
    swc_02: float | None = None
    swc_05: float | None = None
    cv_pct: float | None = None
    computed_at: datetime
    threshold_low: float | None = None
    threshold_high: float | None = None


class TrainingLoad(BaseModel):
    date: date
    by_sport: dict[str, float] = Field(default_factory=dict)
    combined: float = 0.0
    method: str = ""
    not_computable: list[dict] = Field(default_factory=list)
    unverified_sports: dict[str, str] = Field(default_factory=dict)
    load_model_version: str | None = None
    hrss_load: float | None = None
    aerobic_trimp: float | None = None
    aerobic_hrss: float | None = None
    aerobic_rtss: float | None = None
    strength_volume_load_kg: float | None = None
    strength_effective_sets: float | None = None
    strength_pattern_sets: dict[str, float] = Field(default_factory=dict)
    combined_calibrated_load: float | None = None
    activity_temp_c: float | None = None
    activity_humidity_pct: float | None = None
    activity_wind_mps: float | None = None
    activity_altitude_m: float | None = None
    activity_wbgt_c: float | None = None
    activity_temp_source: str | None = None
    effective_hard_sets: dict[str, float] = Field(default_factory=dict)
    aerobic_efficiency: float | None = None
    decoupling_pct: float | None = None


class AcwrSnapshot(BaseModel):
    date: date
    ctl_42d: float
    atl_7d: float
    tsb_42d: float = 0.0
    acwr_42d: float | None = None
    monotony_7d: float | None = None
    weekly_strain: float | None = None
    acwr_uncertain: bool = False
    sufficient: bool = True
    note: str = ""
    aerobic_acwr_28d: float | None = None
    aerobic_acwr_zone: str | None = None
    aerobic_monotony_7d: float | None = None
    aerobic_cv_pct: float | None = None
    strength_acwr_28d: float | None = None
    strength_acwr_zone: str | None = None
    strength_volume_7d_kg: float | None = None
    strength_volume_28d_ewma: float | None = None
    combined_acwr_28d: float | None = None

    @property
    def acute(self) -> float:
        return self.atl_7d

    @property
    def chronic(self) -> float:
        return self.ctl_42d

    @property
    def ratio(self) -> float | None:
        return self.acwr_42d


class RiskAssessment(BaseModel):
    date: date
    priority: PriorityLevel
    data_state: DataState
    triggered_rules: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    evidence: dict = Field(default_factory=dict)
    missing_inputs: list[str] = Field(default_factory=list)
    volume_halved: bool = False
    intensity_reduced: bool = False
    floored_at_recovery_template: bool = False
    progress_duration_pct: list[int] = Field(default_factory=list)
    progress_strength_pct: list[float] = Field(default_factory=list)
    progress_strength_reps: list[int] = Field(default_factory=list)
    rule_version: str
    decided_at: datetime


class EnvironmentDaily(BaseModel):
    date: date
    location_id: str = ""
    location_name: str = ""
    lat: str | None = None
    lon: str | None = None
    available: bool = True
    temp_c: float | None = None
    humidity: float | None = None
    precip_mm: float | None = None
    weather_text: str = ""
    is_rain: bool = False
    is_snow: bool = False
    wind_scale: str | None = None
    source: str = "qweather"
    fetched_at: datetime | None = None


class StrategyVersion(BaseModel):
    strategy_version_id: str
    strategy_type: str = "season"
    version_number: str
    status: StrategyStatus
    change_type: StrategyChangeType
    parent_version_id: str | None = None
    created_at: datetime
    effective_at: datetime | None = None
    created_by: str = ""
    change_reason: str = ""
    evidence_summary: str = ""
    expected_effect: str = ""
    actual_effect: str | None = None
    payload: dict = Field(default_factory=dict)
    applicability_conditions: dict = Field(default_factory=dict)
    safety_constraints: dict = Field(default_factory=dict)
    validation_status: str = "pending"
    validation_result: dict = Field(default_factory=dict)
    limitations: list[str] = Field(default_factory=list)
    immutable: bool = True


class StrategyEvent(BaseModel):
    event_id: str
    event_type: str
    triggered_at: datetime
    current_version_id: str | None = None
    target_version_id: str | None = None
    task_id: str | None = None
    trigger_reason: str = ""
    steps: list[dict] = Field(default_factory=list)
    validation_result: dict = Field(default_factory=dict)
    failure_reason: str | None = None
    risk_state: str = ""
    notify_status: str = "pending"
    related_report_ref: str | None = None
    follow_up_status: str = "open"


class StrategyDiff(BaseModel):
    summary: dict = Field(default_factory=dict)
    key_changes: dict = Field(default_factory=dict)
    full_diff: dict = Field(default_factory=dict)


class FaultRecoveryTask(BaseModel):
    fault_id: str
    severity: FaultSeverity
    impact_scope: str = ""
    started_at: datetime
    fix_measures: str = ""
    fixed_at: datetime | None = None
    precheck_status: str = "pending"
    precheck_report: dict = Field(default_factory=dict)
    residual_risk: list[str] = Field(default_factory=list)
    needs_user_confirm: bool = False
    user_confirmed: bool = False
    user_confirmed_at: datetime | None = None
    recovery_executed_at: datetime | None = None
    final_result: str = ""


class Message(BaseModel):
    message_id: str
    at: datetime
    category: MessageCategory
    importance: MessageImportance = MessageImportance.NORMAL
    title: str
    body: str = ""
    ref_type: str = ""
    ref_id: str = ""
    link: str = ""
    is_read: bool = False
    is_resolved: bool = False
    send_status: str = "sent"


class StrengthSet(BaseModel):
    exercise: str
    sets: int
    reps: int
    load_kg: float | None = None
    rest_sec: int


class TrainingSession(BaseModel):
    id: str
    date: date
    sport: Sport
    name: str
    warmup: list[dict] = Field(default_factory=list)
    main: list[dict] = Field(default_factory=list)
    cooldown: list[dict] = Field(default_factory=list)
    target_type: str | None = None
    target_hr_zone: str | None = None
    duration_min: int | None = None
    distance_m: int | None = None
    strength: list[StrengthSet] | None = None
    status: SessionStatus = SessionStatus.DRAFT
    garmin_workout_id: int | None = None
    garmin_scheduled_id: int | None = None
    rationale: str | None = None
    upload_allowed: bool = True


class WeekPlanDay(BaseModel):
    date: date
    weekday: int
    session: TrainingSession | None = None
    original_session: TrainingSession | None = None
    is_night_shift: bool = False
    note: str | None = None


class DailyReport(BaseModel):
    date: date
    yesterday_training: dict | None = None
    yesterday_completion: dict | None = None
    load: TrainingLoad | None = None
    acwr: AcwrSnapshot | None = None
    hr_params: dict | None = None
    sleep: dict | None = None
    recovery: dict | None = None
    capability: dict | None = None
    over_under_analysis: str | None = None
    today_plan_id: str | None = None
    adjustment_reason: str | None = None
    week_start: date | None = None
    week_plan: list[WeekPlanDay] | None = None
    goal_progress: dict | None = None
    quality: DataQualityReport
    risk: RiskAssessment | None = None
    limitations: list[str] = Field(default_factory=list)
    advisory: list[str] = Field(default_factory=list)
    lifestyle: dict | None = None
    strategy: dict | None = None
    algo_versions: dict[str, str] = Field(default_factory=dict)
    version: int = 1


class TaskError(BaseModel):
    code: str
    message: str


class TaskRun(BaseModel):
    id: str
    task_type: str
    idempotency_key: str
    status: TaskStatus
    started_at: datetime
    finished_at: datetime | None = None
    attempts: int = 0
    checkpoint: str | None = None
    error: TaskError | None = None


class AuditEvent(BaseModel):
    id: str
    at: datetime
    category: AuditCategory
    ref: str
    detail: dict = Field(default_factory=dict)
