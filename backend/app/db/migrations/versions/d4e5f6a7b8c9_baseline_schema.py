"""单基线数据库结构（合并历史 17 个迁移至 v4.6 现状 26 张有效表）。

Revision ID: d4e5f6a7b8c9
Revises:
Create Date: 2026-12-13 00:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d4e5f6a7b8c9"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "acwr",
        sa.Column("id", sa.Integer(), nullable=False, primary_key=True),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("ctl_42d", sa.Float(), nullable=False),
        sa.Column("atl_7d", sa.Float(), nullable=False),
        sa.Column("tsb_42d", sa.Float(), nullable=False),
        sa.Column("acwr_42d", sa.Float(), nullable=True),
        sa.Column("monotony_7d", sa.Float(), nullable=True),
        sa.Column("weekly_strain", sa.Float(), nullable=True),
        sa.Column("acwr_uncertain", sa.Boolean(), nullable=False),
        sa.Column("acwr_version", sa.String(), nullable=True),
        sa.UniqueConstraint("date", name="uq_acwr_date"),
    )
    op.create_index("ix_acwr_date", "acwr", ["date"], unique=False)
    op.create_table(
        "athlete_profile",
        sa.Column("id", sa.String(), nullable=False, primary_key=True),
        sa.Column("assessed_at", sa.DateTime(), nullable=False),
        sa.Column("window_recent_days", sa.Integer(), nullable=False),
        sa.Column("history_days", sa.Integer(), nullable=False),
        sa.Column("metrics_summary", sa.JSON(), nullable=True),
        sa.Column("ai_assessment", sa.JSON(), nullable=True),
        sa.Column("model_used", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("equipment_tier", sa.String(), nullable=False),
        sa.Column("has_pullup_bar", sa.Boolean(), nullable=False),
        sa.Column("lthr_bpm", sa.Integer(), nullable=True),
        sa.Column("lt_pace_sec_per_km", sa.Float(), nullable=True),
        sa.Column("vo2max_field", sa.Float(), nullable=True),
        sa.Column("profile_calibrated_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_athlete_profile_assessed_at", "athlete_profile", ["assessed_at"], unique=False)
    op.create_table(
        "audit_event",
        sa.Column("id", sa.String(), nullable=False, primary_key=True),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.Column("category", sa.String(), nullable=False),
        sa.Column("ref", sa.String(), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=True),
    )
    op.create_index("ix_audit_event_at", "audit_event", ["at"], unique=False)
    op.create_index("ix_audit_event_category", "audit_event", ["category"], unique=False)
    op.create_table(
        "baseline",
        sa.Column("id", sa.Integer(), nullable=False, primary_key=True),
        sa.Column("metric", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("window_days", sa.Integer(), nullable=False),
        sa.Column("mean", sa.Float(), nullable=False),
        sa.Column("std", sa.Float(), nullable=False),
        sa.Column("p10", sa.Float(), nullable=False),
        sa.Column("p90", sa.Float(), nullable=False),
        sa.Column("mature", sa.Boolean(), nullable=False),
        sa.Column("computed_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("metric", "version", name="uq_baseline_metric_version"),
    )
    op.create_index("ix_baseline_metric", "baseline", ["metric"], unique=False)
    op.create_table(
        "daily_plan_proposal",
        sa.Column("id", sa.String(), nullable=False, primary_key=True),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("decision", sa.String(), nullable=False),
        sa.Column("readiness_score", sa.Integer(), nullable=True),
        sa.Column("original_session", sa.JSON(), nullable=True),
        sa.Column("proposed_session", sa.JSON(), nullable=True),
        sa.Column("evidence", sa.JSON(), nullable=True),
        sa.Column("coach_rationale", sa.String(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("garmin_workout_id", sa.Integer(), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_daily_plan_proposal_date", "daily_plan_proposal", ["date"], unique=False)
    op.create_index("ix_daily_plan_proposal_decision", "daily_plan_proposal", ["decision"], unique=False)
    op.create_index("ix_daily_plan_proposal_kind", "daily_plan_proposal", ["kind"], unique=False)
    op.create_index("ix_daily_plan_proposal_status", "daily_plan_proposal", ["status"], unique=False)
    op.create_table(
        "daily_report",
        sa.Column("id", sa.Integer(), nullable=False, primary_key=True),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("generated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("date", name="uq_report_date"),
    )
    op.create_index("ix_daily_report_date", "daily_report", ["date"], unique=False)
    op.create_table(
        "environment_daily",
        sa.Column("id", sa.Integer(), nullable=False, primary_key=True),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("location_id", sa.String(), nullable=False),
        sa.Column("location_name", sa.String(), nullable=False),
        sa.Column("lat", sa.String(), nullable=True),
        sa.Column("lon", sa.String(), nullable=True),
        sa.Column("available", sa.Boolean(), nullable=False),
        sa.Column("temp_c", sa.Float(), nullable=True),
        sa.Column("humidity", sa.Float(), nullable=True),
        sa.Column("precip_mm", sa.Float(), nullable=True),
        sa.Column("weather_text", sa.String(), nullable=False),
        sa.Column("is_rain", sa.Boolean(), nullable=False),
        sa.Column("is_snow", sa.Boolean(), nullable=False),
        sa.Column("wind_scale", sa.String(), nullable=True),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=True),
        sa.UniqueConstraint("date", "location_id", name="uq_environment_date_location"),
    )
    op.create_index("ix_environment_daily_date", "environment_daily", ["date"], unique=False)
    op.create_index("ix_environment_daily_location_id", "environment_daily", ["location_id"], unique=False)
    op.create_table(
        "exercise_e1rm_history",
        sa.Column("id", sa.String(), nullable=False, primary_key=True),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("activity_id", sa.String(), nullable=False),
        sa.Column("exercise_key", sa.String(), nullable=False),
        sa.Column("e1rm_kg", sa.Float(), nullable=False),
        sa.Column("allometric_score", sa.Float(), nullable=True),
        sa.Column("source_weight_kg", sa.Float(), nullable=True),
        sa.Column("source_reps", sa.Integer(), nullable=True),
        sa.Column("source_rir", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("activity_id", "exercise_key", name="uq_e1rm_activity_exercise"),
    )
    op.create_index("ix_exercise_e1rm_history_activity_id", "exercise_e1rm_history", ["activity_id"], unique=False)
    op.create_index("ix_exercise_e1rm_history_date", "exercise_e1rm_history", ["date"], unique=False)
    op.create_index("ix_exercise_e1rm_history_exercise_key", "exercise_e1rm_history", ["exercise_key"], unique=False)
    op.create_table(
        "fault_recovery_task",
        sa.Column("fault_id", sa.String(), nullable=False, primary_key=True),
        sa.Column("severity", sa.String(), nullable=False),
        sa.Column("impact_scope", sa.String(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("fix_measures", sa.String(), nullable=False),
        sa.Column("fixed_at", sa.DateTime(), nullable=True),
        sa.Column("precheck_status", sa.String(), nullable=False),
        sa.Column("precheck_report", sa.JSON(), nullable=True),
        sa.Column("residual_risk", sa.JSON(), nullable=True),
        sa.Column("needs_user_confirm", sa.Boolean(), nullable=False),
        sa.Column("user_confirmed", sa.Boolean(), nullable=False),
        sa.Column("user_confirmed_at", sa.DateTime(), nullable=True),
        sa.Column("recovery_executed_at", sa.DateTime(), nullable=True),
        sa.Column("final_result", sa.String(), nullable=False),
    )
    op.create_index("ix_fault_recovery_task_severity", "fault_recovery_task", ["severity"], unique=False)
    op.create_table(
        "fitness_benchmark",
        sa.Column("id", sa.String(), nullable=False, primary_key=True),
        sa.Column("test_date", sa.Date(), nullable=False),
        sa.Column("category", sa.String(), nullable=False),
        sa.Column("metric_key", sa.String(), nullable=False),
        sa.Column("value", sa.Float(), nullable=False),
        sa.Column("unit", sa.String(), nullable=False),
        sa.Column("body_weight_kg", sa.Float(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("meta_json", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_fitness_benchmark_category", "fitness_benchmark", ["category"], unique=False)
    op.create_index("ix_fitness_benchmark_metric_key", "fitness_benchmark", ["metric_key"], unique=False)
    op.create_index("ix_fitness_benchmark_test_date", "fitness_benchmark", ["test_date"], unique=False)
    op.create_table(
        "garmin_activity_record",
        sa.Column("activity_id", sa.String(), nullable=False, primary_key=True),
        sa.Column("seq", sa.Integer(), nullable=False, primary_key=True),
        sa.Column("t", sa.Integer(), nullable=False),
        sa.Column("hr", sa.Integer(), nullable=True),
        sa.Column("speed", sa.Float(), nullable=True),
        sa.Column("power", sa.Float(), nullable=True),
        sa.Column("cadence", sa.Float(), nullable=True),
        sa.Column("altitude", sa.Float(), nullable=True),
        sa.Column("distance", sa.Float(), nullable=True),
    )
    op.create_index("ix_garmin_activity_record_activity_t", "garmin_activity_record", ["activity_id", "t"], unique=False)
    op.create_table(
        "message",
        sa.Column("message_id", sa.String(), nullable=False, primary_key=True),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.Column("category", sa.String(), nullable=False),
        sa.Column("importance", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("body", sa.String(), nullable=False),
        sa.Column("ref_type", sa.String(), nullable=False),
        sa.Column("ref_id", sa.String(), nullable=False),
        sa.Column("link", sa.String(), nullable=False),
        sa.Column("is_read", sa.Boolean(), nullable=False),
        sa.Column("is_resolved", sa.Boolean(), nullable=False),
        sa.Column("send_status", sa.String(), nullable=False),
    )
    op.create_index("ix_message_at", "message", ["at"], unique=False)
    op.create_index("ix_message_category", "message", ["category"], unique=False)
    op.create_table(
        "monthly_report",
        sa.Column("id", sa.Integer(), nullable=False, primary_key=True),
        sa.Column("month", sa.String(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("generated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("month", name="uq_monthly_month"),
    )
    op.create_index("ix_monthly_report_month", "monthly_report", ["month"], unique=False)
    op.create_table(
        "plan_12w",
        sa.Column("id", sa.Integer(), nullable=False, primary_key=True),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_plan_12w_start_date", "plan_12w", ["start_date"], unique=False)
    op.create_table(
        "risk_assessment",
        sa.Column("id", sa.Integer(), nullable=False, primary_key=True),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("priority", sa.String(), nullable=False),
        sa.Column("data_state", sa.String(), nullable=False),
        sa.Column("triggered_rules", sa.JSON(), nullable=True),
        sa.Column("evidence", sa.JSON(), nullable=True),
        sa.Column("missing_inputs", sa.JSON(), nullable=True),
        sa.Column("volume_halved", sa.Boolean(), nullable=False),
        sa.Column("intensity_reduced", sa.Boolean(), nullable=False),
        sa.Column("floored_at_recovery_template", sa.Boolean(), nullable=False),
        sa.Column("rule_version", sa.String(), nullable=False),
        sa.Column("decided_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("date", name="uq_risk_date"),
    )
    op.create_index("ix_risk_assessment_data_state", "risk_assessment", ["data_state"], unique=False)
    op.create_index("ix_risk_assessment_date", "risk_assessment", ["date"], unique=False)
    op.create_index("ix_risk_assessment_priority", "risk_assessment", ["priority"], unique=False)
    op.create_table(
        "standard_daily",
        sa.Column("id", sa.Integer(), nullable=False, primary_key=True),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("resting_heart_rate", sa.Integer(), nullable=True),
        sa.Column("min_heart_rate", sa.Integer(), nullable=True),
        sa.Column("max_heart_rate", sa.Integer(), nullable=True),
        sa.Column("sleep_duration_sec", sa.Integer(), nullable=True),
        sa.Column("sleep_start_ts", sa.DateTime(), nullable=True),
        sa.Column("sleep_end_ts", sa.DateTime(), nullable=True),
        sa.Column("hrv_last_night_avg", sa.Float(), nullable=True),
        sa.Column("hrv_low_upper", sa.Float(), nullable=True),
        sa.Column("hrv_balanced_low", sa.Float(), nullable=True),
        sa.Column("hrv_balanced_high", sa.Float(), nullable=True),
        sa.Column("hrv_weekly_avg", sa.Float(), nullable=True),
        sa.Column("hrv_status", sa.String(), nullable=True),
        sa.Column("body_battery_wake", sa.Integer(), nullable=True),
        sa.Column("sleep_score", sa.Integer(), nullable=True),
        sa.Column("body_battery_morning", sa.Integer(), nullable=True),
        sa.Column("weight_kg", sa.Float(), nullable=True),
        sa.Column("steps", sa.Integer(), nullable=True),
        sa.Column("active_calories", sa.Integer(), nullable=True),
        sa.Column("intensity_moderate_min", sa.Integer(), nullable=True),
        sa.Column("intensity_vigorous_min", sa.Integer(), nullable=True),
        sa.Column("spo2_avg", sa.Float(), nullable=True),
        sa.Column("respiration_avg", sa.Float(), nullable=True),
        sa.Column("source_refs", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("date", name="uq_standard_daily_date"),
    )
    op.create_index("ix_standard_daily_date", "standard_daily", ["date"], unique=False)
    op.create_table(
        "strategy_event",
        sa.Column("event_id", sa.String(), nullable=False, primary_key=True),
        sa.Column("event_type", sa.String(), nullable=False),
        sa.Column("triggered_at", sa.DateTime(), nullable=False),
        sa.Column("current_version_id", sa.String(), nullable=True),
        sa.Column("target_version_id", sa.String(), nullable=True),
        sa.Column("task_id", sa.String(), nullable=True),
        sa.Column("trigger_reason", sa.String(), nullable=False),
        sa.Column("steps", sa.JSON(), nullable=True),
        sa.Column("validation_result", sa.JSON(), nullable=True),
        sa.Column("failure_reason", sa.String(), nullable=True),
        sa.Column("risk_state", sa.String(), nullable=False),
        sa.Column("notify_status", sa.String(), nullable=False),
        sa.Column("related_report_ref", sa.String(), nullable=True),
        sa.Column("follow_up_status", sa.String(), nullable=False),
    )
    op.create_index("ix_strategy_event_event_type", "strategy_event", ["event_type"], unique=False)
    op.create_index("ix_strategy_event_task_id", "strategy_event", ["task_id"], unique=False)
    op.create_index("ix_strategy_event_triggered_at", "strategy_event", ["triggered_at"], unique=False)
    op.create_table(
        "strategy_version",
        sa.Column("strategy_version_id", sa.String(), nullable=False, primary_key=True),
        sa.Column("strategy_type", sa.String(), nullable=False),
        sa.Column("version_number", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("change_type", sa.String(), nullable=False),
        sa.Column("parent_version_id", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("effective_at", sa.DateTime(), nullable=True),
        sa.Column("created_by", sa.String(), nullable=False),
        sa.Column("change_reason", sa.String(), nullable=False),
        sa.Column("evidence_summary", sa.String(), nullable=False),
        sa.Column("expected_effect", sa.String(), nullable=False),
        sa.Column("actual_effect", sa.String(), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=True),
        sa.Column("applicability_conditions", sa.JSON(), nullable=True),
        sa.Column("safety_constraints", sa.JSON(), nullable=True),
        sa.Column("validation_status", sa.String(), nullable=False),
        sa.Column("validation_result", sa.JSON(), nullable=True),
        sa.Column("limitations", sa.JSON(), nullable=True),
        sa.Column("immutable", sa.Boolean(), nullable=False),
        sa.UniqueConstraint("strategy_type", "version_number", name="uq_strategy_type_ver"),
    )
    op.create_index("ix_strategy_version_parent_version_id", "strategy_version", ["parent_version_id"], unique=False)
    op.create_index("ix_strategy_version_status", "strategy_version", ["status"], unique=False)
    op.create_index("ix_strategy_version_strategy_type", "strategy_version", ["strategy_type"], unique=False)
    op.create_index("ix_strategy_version_version_number", "strategy_version", ["version_number"], unique=False)
    op.create_table(
        "sync_ledger",
        sa.Column("id", sa.Integer(), nullable=False, primary_key=True),
        sa.Column("entity", sa.String(), nullable=False),
        sa.Column("entity_id", sa.String(), nullable=False),
        sa.Column("direction", sa.String(), nullable=False),
        sa.Column("local_hash", sa.String(), nullable=False),
        sa.Column("remote_hash", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("first_failed_at", sa.DateTime(), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=True),
        sa.UniqueConstraint("entity", "entity_id", "direction", name="uq_sync_ledger"),
    )
    op.create_index("ix_sync_ledger_direction", "sync_ledger", ["direction"], unique=False)
    op.create_index("ix_sync_ledger_entity", "sync_ledger", ["entity"], unique=False)
    op.create_index("ix_sync_ledger_entity_id", "sync_ledger", ["entity_id"], unique=False)
    op.create_index("ix_sync_ledger_state", "sync_ledger", ["state"], unique=False)
    op.create_index("ix_sync_ledger_state_direction", "sync_ledger", ["state", "direction"], unique=False)
    op.create_table(
        "system_config",
        sa.Column("key", sa.String(), nullable=False, primary_key=True),
        sa.Column("value", sa.JSON(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "task_run",
        sa.Column("id", sa.String(), nullable=False, primary_key=True),
        sa.Column("task_type", sa.String(), nullable=False),
        sa.Column("idempotency_key", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("checkpoint", sa.String(), nullable=True),
        sa.Column("error", sa.JSON(), nullable=True),
    )
    op.create_index("ix_task_run_idempotency_key", "task_run", ["idempotency_key"], unique=False)
    op.create_index("ix_task_run_status", "task_run", ["status"], unique=False)
    op.create_index("ix_task_run_task_type", "task_run", ["task_type"], unique=False)
    op.create_table(
        "training_conflict",
        sa.Column("id", sa.Integer(), nullable=False, primary_key=True),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("metric", sa.String(), nullable=False),
        sa.Column("severity", sa.String(), nullable=False),
        sa.Column("resolution", sa.String(), nullable=False),
        sa.Column("kept_source", sa.String(), nullable=False),
        sa.Column("kept_value", sa.JSON(), nullable=True),
        sa.Column("detail", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_training_conflict_date", "training_conflict", ["date"], unique=False)
    op.create_index("ix_training_conflict_metric", "training_conflict", ["metric"], unique=False)
    op.create_index("ix_training_conflict_severity", "training_conflict", ["severity"], unique=False)
    op.create_table(
        "training_load",
        sa.Column("id", sa.Integer(), nullable=False, primary_key=True),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("by_sport", sa.JSON(), nullable=True),
        sa.Column("combined", sa.Float(), nullable=False),
        sa.Column("method", sa.String(), nullable=False),
        sa.Column("load_model_version", sa.String(), nullable=True),
        sa.Column("hrss_load", sa.Float(), nullable=True),
        sa.Column("iwvl_load", sa.Float(), nullable=True),
        sa.Column("estimated_srpe", sa.Float(), nullable=True),
        sa.Column("effective_hard_sets_json", sa.Text(), nullable=True),
        sa.Column("aerobic_efficiency", sa.Float(), nullable=True),
        sa.Column("decoupling_pct", sa.Float(), nullable=True),
        sa.UniqueConstraint("date", name="uq_load_date"),
    )
    op.create_index("ix_training_load_date", "training_load", ["date"], unique=False)
    op.create_table(
        "training_session",
        sa.Column("id", sa.String(), nullable=False, primary_key=True),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("sport", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("garmin_workout_id", sa.Integer(), nullable=True),
        sa.Column("garmin_scheduled_id", sa.Integer(), nullable=True),
    )
    op.create_index("ix_training_session_date", "training_session", ["date"], unique=False)
    op.create_index("ix_training_session_sport", "training_session", ["sport"], unique=False)
    op.create_index("ix_training_session_status", "training_session", ["status"], unique=False)
    op.create_table(
        "weekly_plan",
        sa.Column("id", sa.Integer(), nullable=False, primary_key=True),
        sa.Column("week_start", sa.Date(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("week_start", "version", name="uq_weekly_start_version"),
    )
    op.create_index("ix_weekly_plan_status", "weekly_plan", ["status"], unique=False)
    op.create_index("ix_weekly_plan_week_start", "weekly_plan", ["week_start"], unique=False)
    op.create_table(
        "weekly_report",
        sa.Column("id", sa.Integer(), nullable=False, primary_key=True),
        sa.Column("week_start", sa.Date(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("generated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("week_start", name="uq_weekly_report_start"),
    )
    op.create_index("ix_weekly_report_week_start", "weekly_report", ["week_start"], unique=False)


def downgrade() -> None:
    op.drop_table("weekly_report")
    op.drop_table("weekly_plan")
    op.drop_table("training_session")
    op.drop_table("training_load")
    op.drop_table("training_conflict")
    op.drop_table("task_run")
    op.drop_table("system_config")
    op.drop_table("sync_ledger")
    op.drop_table("strategy_version")
    op.drop_table("strategy_event")
    op.drop_table("standard_daily")
    op.drop_table("risk_assessment")
    op.drop_table("plan_12w")
    op.drop_table("monthly_report")
    op.drop_table("message")
    op.drop_table("garmin_activity_record")
    op.drop_table("fitness_benchmark")
    op.drop_table("fault_recovery_task")
    op.drop_table("exercise_e1rm_history")
    op.drop_table("environment_daily")
    op.drop_table("daily_report")
    op.drop_table("daily_plan_proposal")
    op.drop_table("baseline")
    op.drop_table("audit_event")
    op.drop_table("athlete_profile")
    op.drop_table("acwr")
