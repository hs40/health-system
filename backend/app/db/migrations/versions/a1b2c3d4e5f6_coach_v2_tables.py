"""coach v2: runtime system_config, athlete_profile, daily_plan_proposal tables.

Revision ID: a1b2c3d4e5f6
Revises: d4e6f8a1b3c5
Create Date: 2026-12-03 12:15:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a1b2c3d4e5f6"
down_revision: str | None = "d4e6f8a1b3c5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "system_config",
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("value", sa.JSON(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("key"),
    )

    op.create_table(
        "athlete_profile",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("assessed_at", sa.DateTime(), nullable=False),
        sa.Column("window_recent_days", sa.Integer(), nullable=False),
        sa.Column("history_days", sa.Integer(), nullable=False),
        sa.Column("metrics_summary", sa.JSON(), nullable=True),
        sa.Column("ai_assessment", sa.JSON(), nullable=True),
        sa.Column("model_used", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_athlete_profile_assessed_at", "athlete_profile", ["assessed_at"])

    op.create_table(
        "daily_plan_proposal",
        sa.Column("id", sa.String(), nullable=False),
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
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_daily_plan_proposal_date", "daily_plan_proposal", ["date"])
    op.create_index("ix_daily_plan_proposal_kind", "daily_plan_proposal", ["kind"])
    op.create_index("ix_daily_plan_proposal_decision", "daily_plan_proposal", ["decision"])
    op.create_index("ix_daily_plan_proposal_status", "daily_plan_proposal", ["status"])


def downgrade() -> None:
    op.drop_index("ix_daily_plan_proposal_status", table_name="daily_plan_proposal")
    op.drop_index("ix_daily_plan_proposal_decision", table_name="daily_plan_proposal")
    op.drop_index("ix_daily_plan_proposal_kind", table_name="daily_plan_proposal")
    op.drop_index("ix_daily_plan_proposal_date", table_name="daily_plan_proposal")
    op.drop_table("daily_plan_proposal")

    op.drop_index("ix_athlete_profile_assessed_at", table_name="athlete_profile")
    op.drop_table("athlete_profile")

    op.drop_table("system_config")
