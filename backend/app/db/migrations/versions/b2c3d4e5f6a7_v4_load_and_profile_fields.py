"""v4.0 load and profile fields (athlete_profile + training_load).

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6
Create Date: 2026-12-06 19:45:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b2c3d4e5f6a7"
down_revision: str | None = "a1b2c3d4e5f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("athlete_profile") as batch_op:
        batch_op.add_column(
            sa.Column("equipment_tier", sa.String(length=32), nullable=False, server_default="tier1_home")
        )
        batch_op.add_column(
            sa.Column("has_pullup_bar", sa.Boolean(), nullable=False, server_default=sa.text("1"))
        )
        batch_op.add_column(sa.Column("lthr_bpm", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("lt_pace_sec_per_km", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("vo2max_field", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("profile_calibrated_at", sa.DateTime(), nullable=True))

    with op.batch_alter_table("training_load") as batch_op:
        batch_op.add_column(sa.Column("load_model_version", sa.String(length=16), nullable=True))
        batch_op.add_column(sa.Column("hrss_load", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("iwvl_load", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("effective_hard_sets_json", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("aerobic_efficiency", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("decoupling_pct", sa.Float(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("training_load") as batch_op:
        batch_op.drop_column("decoupling_pct")
        batch_op.drop_column("aerobic_efficiency")
        batch_op.drop_column("effective_hard_sets_json")
        batch_op.drop_column("iwvl_load")
        batch_op.drop_column("hrss_load")
        batch_op.drop_column("load_model_version")

    with op.batch_alter_table("athlete_profile") as batch_op:
        batch_op.drop_column("profile_calibrated_at")
        batch_op.drop_column("vo2max_field")
        batch_op.drop_column("lt_pace_sec_per_km")
        batch_op.drop_column("lthr_bpm")
        batch_op.drop_column("has_pullup_bar")
        batch_op.drop_column("equipment_tier")
