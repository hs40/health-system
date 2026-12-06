"""v4.0 fitness_benchmark and exercise_e1rm_history tables.

Revision ID: c3d4e5f6a7b8
Revises: b2c3d4e5f6a7
Create Date: 2026-12-06 19:57:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c3d4e5f6a7b8"
down_revision: str | None = "b2c3d4e5f6a7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "fitness_benchmark",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("test_date", sa.Date(), nullable=False, index=True),
        sa.Column("category", sa.String(length=32), nullable=False, index=True),
        sa.Column("metric_key", sa.String(length=64), nullable=False, index=True),
        sa.Column("value", sa.Float(), nullable=False),
        sa.Column("unit", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("body_weight_kg", sa.Float(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("meta_json", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )

    op.create_table(
        "exercise_e1rm_history",
        sa.Column("id", sa.String(length=96), primary_key=True),
        sa.Column("date", sa.Date(), nullable=False, index=True),
        sa.Column("activity_id", sa.String(length=64), nullable=False, index=True),
        sa.Column("exercise_key", sa.String(length=128), nullable=False, index=True),
        sa.Column("e1rm_kg", sa.Float(), nullable=False),
        sa.Column("allometric_score", sa.Float(), nullable=True),
        sa.Column("source_weight_kg", sa.Float(), nullable=True),
        sa.Column("source_reps", sa.Integer(), nullable=True),
        sa.Column("source_rir", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("activity_id", "exercise_key", name="uq_e1rm_activity_exercise"),
    )


def downgrade() -> None:
    op.drop_table("exercise_e1rm_history")
    op.drop_table("fitness_benchmark")
