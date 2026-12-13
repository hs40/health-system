"""SQLModel 表定义：标准化、派生、应用、策略、同步、运维与教练 v2 表。

所有 datetime 列统一显式声明 ``sa_type=DateTime``（单时区 Asia/Shanghai 朴素墙钟时间）。
"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import JSON, Column, DateTime, Index, Text, UniqueConstraint
from sqlmodel import Field, SQLModel


def _json_col() -> Column:  # type: ignore[type-arg]
    return Column(JSON, nullable=True)


def _json_dict() -> dict:
    return Field(default_factory=dict, sa_column=_json_col())


def _json_list() -> list:
    return Field(default_factory=list, sa_column=_json_col())


def _dt_now(*, index: bool = False) -> dt.datetime:
    return Field(default_factory=dt.datetime.now, index=index, sa_type=DateTime)


def _dt_opt() -> dt.datetime | None:
    return Field(default=None, sa_type=DateTime)


class StandardDailyRow(SQLModel, table=True):
    __tablename__ = "standard_daily"
    __table_args__ = (UniqueConstraint("date", name="uq_standard_daily_date"),)

    id: int | None = Field(default=None, primary_key=True)
    date: dt.date = Field(index=True)
    resting_heart_rate: int | None = None
    min_heart_rate: int | None = None
    max_heart_rate: int | None = None
    sleep_duration_sec: int | None = None
    sleep_start_ts: dt.datetime | None = _dt_opt()
    sleep_end_ts: dt.datetime | None = _dt_opt()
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
    source_refs: dict = _json_dict()
    created_at: dt.datetime = _dt_now()


class BaselineRow(SQLModel, table=True):
    __tablename__ = "baseline"
    __table_args__ = (UniqueConstraint("metric", "version", name="uq_baseline_metric_version"),)

    id: int | None = Field(default=None, primary_key=True)
    metric: str = Field(index=True)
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
    computed_at: dt.datetime = _dt_now()


class TrainingLoadRow(SQLModel, table=True):
    __tablename__ = "training_load"
    __table_args__ = (UniqueConstraint("date", name="uq_load_date"),)

    id: int | None = Field(default=None, primary_key=True)
    date: dt.date = Field(index=True)
    by_sport: dict = _json_dict()
    combined: float = 0.0
    method: str = ""
    load_model_version: str | None = None
    hrss_load: float | None = None
    aerobic_trimp: float | None = None
    aerobic_hrss: float | None = None
    aerobic_rtss: float | None = None
    strength_volume_load_kg: float | None = None
    strength_effective_sets: float | None = None
    strength_pattern_sets_json: str | None = Field(default=None, sa_type=Text)
    combined_calibrated_load: float | None = None
    activity_temp_c: float | None = None
    activity_humidity_pct: float | None = None
    activity_wind_mps: float | None = None
    activity_altitude_m: float | None = None
    activity_wbgt_c: float | None = None
    activity_temp_source: str | None = None
    effective_hard_sets_json: str | None = Field(default=None, sa_type=Text)
    aerobic_efficiency: float | None = None
    decoupling_pct: float | None = None


class AcwrRow(SQLModel, table=True):
    __tablename__ = "acwr"
    __table_args__ = (UniqueConstraint("date", name="uq_acwr_date"),)

    id: int | None = Field(default=None, primary_key=True)
    date: dt.date = Field(index=True)
    ctl_42d: float
    atl_7d: float
    tsb_42d: float = 0.0
    acwr_42d: float | None = None
    monotony_7d: float | None = None
    weekly_strain: float | None = None
    acwr_uncertain: bool = False
    acwr_version: str | None = None
    aerobic_acwr_28d: float | None = None
    aerobic_acwr_zone: str | None = None
    aerobic_monotony_7d: float | None = None
    aerobic_cv_pct: float | None = None
    strength_acwr_28d: float | None = None
    strength_acwr_zone: str | None = None
    strength_volume_7d_kg: float | None = None
    strength_volume_28d_ewma: float | None = None
    combined_acwr_28d: float | None = None


class RiskAssessmentRow(SQLModel, table=True):
    __tablename__ = "risk_assessment"
    __table_args__ = (UniqueConstraint("date", name="uq_risk_date"),)

    id: int | None = Field(default=None, primary_key=True)
    date: dt.date = Field(index=True)
    priority: str = Field(index=True)
    data_state: str = Field(index=True)
    triggered_rules: dict = _json_dict()
    evidence: dict = _json_dict()
    missing_inputs: dict = _json_dict()
    volume_halved: bool = False
    intensity_reduced: bool = False
    floored_at_recovery_template: bool = False
    rule_version: str
    decided_at: dt.datetime = _dt_now()


class DailyReportRow(SQLModel, table=True):
    __tablename__ = "daily_report"
    __table_args__ = (UniqueConstraint("date", name="uq_report_date"),)

    id: int | None = Field(default=None, primary_key=True)
    date: dt.date = Field(index=True)
    payload: dict = _json_dict()
    version: int = 1
    generated_at: dt.datetime = _dt_now()


class TrainingSessionRow(SQLModel, table=True):
    __tablename__ = "training_session"

    id: str = Field(primary_key=True)
    date: dt.date = Field(index=True)
    sport: str = Field(index=True)
    name: str
    payload: dict = _json_dict()
    status: str = Field(default="draft", index=True)
    garmin_workout_id: int | None = None
    garmin_scheduled_id: int | None = None


class WeeklyReportRow(SQLModel, table=True):
    __tablename__ = "weekly_report"
    __table_args__ = (UniqueConstraint("week_start", name="uq_weekly_report_start"),)

    id: int | None = Field(default=None, primary_key=True)
    week_start: dt.date = Field(index=True)
    payload: dict = _json_dict()
    version: int = 1
    generated_at: dt.datetime = _dt_now()


class WeeklyPlanRow(SQLModel, table=True):
    __tablename__ = "weekly_plan"
    __table_args__ = (UniqueConstraint("week_start", "version", name="uq_weekly_start_version"),)

    id: int | None = Field(default=None, primary_key=True)
    week_start: dt.date = Field(index=True)
    payload: dict = _json_dict()
    status: str = Field(default="draft", index=True)
    version: int = 1
    updated_at: dt.datetime = _dt_now()


class MonthlyReportRow(SQLModel, table=True):
    __tablename__ = "monthly_report"
    __table_args__ = (UniqueConstraint("month", name="uq_monthly_month"),)

    id: int | None = Field(default=None, primary_key=True)
    month: str = Field(index=True)
    payload: dict = _json_dict()
    version: int = 1
    generated_at: dt.datetime = _dt_now()


class Plan12WeekRow(SQLModel, table=True):
    __tablename__ = "plan_12w"

    id: int | None = Field(default=None, primary_key=True)
    start_date: dt.date = Field(index=True)
    payload: dict = _json_dict()
    version: int = 1
    updated_at: dt.datetime = _dt_now()


class TaskRunRow(SQLModel, table=True):
    __tablename__ = "task_run"

    id: str = Field(primary_key=True)
    task_type: str = Field(index=True)
    idempotency_key: str = Field(index=True)
    status: str = Field(index=True)
    started_at: dt.datetime = _dt_now()
    finished_at: dt.datetime | None = _dt_opt()
    attempts: int = 0
    checkpoint: str | None = None
    error: dict = _json_dict()


class AuditEventRow(SQLModel, table=True):
    __tablename__ = "audit_event"

    id: str = Field(primary_key=True)
    at: dt.datetime = _dt_now(index=True)
    category: str = Field(index=True)
    ref: str = Field(default="")
    detail: dict = _json_dict()


class EnvironmentDailyRow(SQLModel, table=True):
    __tablename__ = "environment_daily"
    __table_args__ = (UniqueConstraint("date", "location_id", name="uq_environment_date_location"),)

    id: int | None = Field(default=None, primary_key=True)
    date: dt.date = Field(index=True)
    location_id: str = Field(default="", index=True)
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
    fetched_at: dt.datetime = _dt_now()
    payload: dict = _json_dict()


class TrainingConflictRow(SQLModel, table=True):
    __tablename__ = "training_conflict"

    id: int | None = Field(default=None, primary_key=True)
    date: dt.date = Field(index=True)
    metric: str = Field(index=True)
    severity: str = Field(index=True)
    resolution: str = ""
    kept_source: str = ""
    kept_value: dict = _json_dict()
    detail: dict = _json_dict()
    created_at: dt.datetime = _dt_now()


class StrategyVersionRow(SQLModel, table=True):
    __tablename__ = "strategy_version"
    __table_args__ = (
        UniqueConstraint("strategy_type", "version_number", name="uq_strategy_type_ver"),
    )

    strategy_version_id: str = Field(primary_key=True)
    strategy_type: str = Field(index=True)
    version_number: str = Field(index=True)
    status: str = Field(index=True)
    change_type: str  # aiOptimize|manualRestore
    parent_version_id: str | None = Field(default=None, index=True)
    created_at: dt.datetime = _dt_now()
    effective_at: dt.datetime | None = _dt_opt()
    created_by: str = ""
    change_reason: str = ""
    evidence_summary: str = ""
    expected_effect: str = ""
    actual_effect: str | None = None
    payload: dict = _json_dict()
    applicability_conditions: dict = _json_dict()
    safety_constraints: dict = _json_dict()
    validation_status: str = "pending"
    validation_result: dict = _json_dict()
    limitations: list[str] = _json_list()
    immutable: bool = True


class StrategyEventRow(SQLModel, table=True):
    __tablename__ = "strategy_event"

    event_id: str = Field(primary_key=True)
    event_type: str = Field(index=True)
    triggered_at: dt.datetime = _dt_now(index=True)
    current_version_id: str | None = None
    target_version_id: str | None = None
    task_id: str | None = Field(default=None, index=True)
    trigger_reason: str = ""
    steps: list[dict] = _json_list()
    validation_result: dict = _json_dict()
    failure_reason: str | None = None
    risk_state: str = ""
    notify_status: str = "pending"
    related_report_ref: str | None = None
    follow_up_status: str = "open"


class FaultRecoveryTaskRow(SQLModel, table=True):
    __tablename__ = "fault_recovery_task"

    fault_id: str = Field(primary_key=True)
    severity: str = Field(index=True)
    impact_scope: str = ""
    started_at: dt.datetime = _dt_now()
    fix_measures: str = ""
    fixed_at: dt.datetime | None = _dt_opt()
    precheck_status: str = "pending"
    precheck_report: dict = _json_dict()
    residual_risk: list[str] = _json_list()
    needs_user_confirm: bool = False
    user_confirmed: bool = False
    user_confirmed_at: dt.datetime | None = _dt_opt()
    recovery_executed_at: dt.datetime | None = _dt_opt()
    final_result: str = ""


class MessageRow(SQLModel, table=True):
    __tablename__ = "message"

    message_id: str = Field(primary_key=True)
    at: dt.datetime = _dt_now(index=True)
    category: str = Field(index=True)
    importance: str = Field(default="normal")
    title: str
    body: str = ""
    ref_type: str = ""
    ref_id: str = ""
    link: str = ""
    is_read: bool = False
    is_resolved: bool = False
    send_status: str = "sent"


# ---- FIT 逐秒明细与同步台账（不参与 baseline / risk / report）----
class GarminActivityRecordRow(SQLModel, table=True):
    __tablename__ = "garmin_activity_record"
    __table_args__ = (Index("ix_garmin_activity_record_activity_t", "activity_id", "t"),)

    activity_id: str = Field(primary_key=True)
    seq: int = Field(primary_key=True)
    t: int
    hr: int | None = None
    speed: float | None = None
    power: float | None = None
    cadence: float | None = None
    altitude: float | None = None
    distance: float | None = None


class SyncLedgerRow(SQLModel, table=True):
    __tablename__ = "sync_ledger"
    __table_args__ = (
        UniqueConstraint("entity", "entity_id", "direction", name="uq_sync_ledger"),
        Index("ix_sync_ledger_state_direction", "state", "direction"),
    )

    id: int | None = Field(default=None, primary_key=True)
    entity: str = Field(index=True)
    entity_id: str = Field(index=True)
    direction: str = Field(index=True)
    local_hash: str = ""
    remote_hash: str = ""
    state: str = Field(default="pending", index=True)
    first_failed_at: dt.datetime | None = _dt_opt()
    last_checked_at: dt.datetime | None = _dt_opt()
    attempts: int = 0
    detail: dict = _json_dict()


# ---- 运行时配置、体能档案、每日建议单与基准测试 ----
class SystemConfigRow(SQLModel, table=True):
    """运行时系统配置（LLM 接入参数与运动画像/心率/器材校准）。"""

    __tablename__ = "system_config"

    key: str = Field(primary_key=True)
    value: dict = _json_dict()
    updated_at: dt.datetime = _dt_now()


class AthleteProfileRow(SQLModel, table=True):
    __tablename__ = "athlete_profile"

    id: str = Field(primary_key=True)
    assessed_at: dt.datetime = _dt_now(index=True)
    window_recent_days: int = 84
    history_days: int = 0
    metrics_summary: dict = _json_dict()
    ai_assessment: dict = _json_dict()
    model_used: str = ""
    version: int = 1
    equipment_tier: str = Field(default="tier1_home")
    has_pullup_bar: bool = Field(default=True)
    lthr_bpm: int | None = None
    lt_pace_sec_per_km: float | None = None
    vo2max_field: float | None = None
    profile_calibrated_at: dt.datetime | None = _dt_opt()
    birth_date: dt.date | None = None
    height_cm: float | None = None
    vdot: float | None = None
    mas_mps: float | None = None
    map_w: float | None = None
    mss_mps: float | None = None
    ift_30_15_v: float | None = None
    cs_mps: float | None = None
    d_prime_m: float | None = None
    cp_w: float | None = None
    w_prime_j: float | None = None
    css_sec_per_100m: float | None = None
    vl_to_hrss_k: float | None = None
    vl_ref_kg: float | None = None
    vl_calibrated_at: dt.datetime | None = _dt_opt()
    vl_calibration_meta_json: str | None = Field(default=None, sa_type=Text)
    personal_policy_json: str | None = Field(default=None, sa_type=Text)


class DailyPlanProposalRow(SQLModel, table=True):
    __tablename__ = "daily_plan_proposal"

    id: str = Field(primary_key=True)
    date: dt.date = Field(index=True)
    kind: str = Field(default="daily_adjustment", index=True)
    decision: str = Field(index=True)
    readiness_score: int | None = None
    original_session: dict | None = Field(default=None, sa_column=_json_col())
    proposed_session: dict | None = Field(default=None, sa_column=_json_col())
    evidence: dict = _json_dict()
    coach_rationale: str = ""
    source: str = "llm"
    status: str = Field(default="pending", index=True)
    garmin_workout_id: int | None = None
    confirmed_at: dt.datetime | None = _dt_opt()
    created_at: dt.datetime = _dt_now()
    updated_at: dt.datetime = _dt_now()


class FitnessBenchmarkRow(SQLModel, table=True):
    __tablename__ = "fitness_benchmark"

    id: str = Field(primary_key=True)
    test_date: dt.date = Field(index=True)
    category: str = Field(index=True)
    metric_key: str = Field(index=True)
    value: float
    unit: str = ""
    body_weight_kg: float | None = None
    notes: str | None = Field(default=None, sa_type=Text)
    meta_json: str | None = Field(default=None, sa_type=Text)
    created_at: dt.datetime = _dt_now()


class ExerciseE1rmHistoryRow(SQLModel, table=True):
    __tablename__ = "exercise_e1rm_history"
    __table_args__ = (
        UniqueConstraint("activity_id", "exercise_key", name="uq_e1rm_activity_exercise"),
    )

    id: str = Field(primary_key=True)
    date: dt.date = Field(index=True)
    activity_id: str = Field(index=True)
    exercise_key: str = Field(index=True)
    e1rm_kg: float
    allometric_score: float | None = None
    source_weight_kg: float | None = None
    source_reps: int | None = None
    source_rir: float | None = None
    created_at: dt.datetime = _dt_now()
