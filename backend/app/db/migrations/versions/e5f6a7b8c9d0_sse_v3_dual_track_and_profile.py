"""SSE v3.1.0 双轨负荷 / 7:28 ACWR / 基线 SWC / 运动员档案字段迁移。

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
Create Date: 2026-12-13 21:15:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e5f6a7b8c9d0"
down_revision: str | Sequence[str] | None = "d4e5f6a7b8c9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("training_load") as batch:
        batch.add_column(sa.Column("aerobic_trimp", sa.Float(), nullable=True))
        batch.add_column(sa.Column("aerobic_hrss", sa.Float(), nullable=True))
        batch.add_column(sa.Column("aerobic_rtss", sa.Float(), nullable=True))
        batch.add_column(sa.Column("strength_volume_load_kg", sa.Float(), nullable=True))
        batch.add_column(sa.Column("strength_effective_sets", sa.Float(), nullable=True))
        batch.add_column(sa.Column("strength_pattern_sets_json", sa.Text(), nullable=True))
        batch.add_column(sa.Column("combined_calibrated_load", sa.Float(), nullable=True))
        batch.add_column(sa.Column("activity_temp_c", sa.Float(), nullable=True))
        batch.add_column(sa.Column("activity_humidity_pct", sa.Float(), nullable=True))
        batch.add_column(sa.Column("activity_wind_mps", sa.Float(), nullable=True))
        batch.add_column(sa.Column("activity_altitude_m", sa.Float(), nullable=True))
        batch.add_column(sa.Column("activity_wbgt_c", sa.Float(), nullable=True))
        batch.add_column(sa.Column("activity_temp_source", sa.String(), nullable=True))
        batch.drop_column("iwvl_load")
        batch.drop_column("estimated_srpe")

    with op.batch_alter_table("acwr") as batch:
        batch.add_column(sa.Column("aerobic_acwr_28d", sa.Float(), nullable=True))
        batch.add_column(sa.Column("aerobic_acwr_zone", sa.String(), nullable=True))
        batch.add_column(sa.Column("aerobic_monotony_7d", sa.Float(), nullable=True))
        batch.add_column(sa.Column("aerobic_cv_pct", sa.Float(), nullable=True))
        batch.add_column(sa.Column("strength_acwr_28d", sa.Float(), nullable=True))
        batch.add_column(sa.Column("strength_acwr_zone", sa.String(), nullable=True))
        batch.add_column(sa.Column("strength_volume_7d_kg", sa.Float(), nullable=True))
        batch.add_column(sa.Column("strength_volume_28d_ewma", sa.Float(), nullable=True))
        batch.add_column(sa.Column("combined_acwr_28d", sa.Float(), nullable=True))

    with op.batch_alter_table("baseline") as batch:
        batch.add_column(sa.Column("swc_02", sa.Float(), nullable=True))
        batch.add_column(sa.Column("swc_05", sa.Float(), nullable=True))
        batch.add_column(sa.Column("cv_pct", sa.Float(), nullable=True))

    with op.batch_alter_table("athlete_profile") as batch:
        batch.add_column(sa.Column("birth_date", sa.Date(), nullable=True))
        batch.add_column(sa.Column("height_cm", sa.Float(), nullable=True))
        batch.add_column(sa.Column("vdot", sa.Float(), nullable=True))
        batch.add_column(sa.Column("mas_mps", sa.Float(), nullable=True))
        batch.add_column(sa.Column("map_w", sa.Float(), nullable=True))
        batch.add_column(sa.Column("mss_mps", sa.Float(), nullable=True))
        batch.add_column(sa.Column("ift_30_15_v", sa.Float(), nullable=True))
        batch.add_column(sa.Column("cs_mps", sa.Float(), nullable=True))
        batch.add_column(sa.Column("d_prime_m", sa.Float(), nullable=True))
        batch.add_column(sa.Column("cp_w", sa.Float(), nullable=True))
        batch.add_column(sa.Column("w_prime_j", sa.Float(), nullable=True))
        batch.add_column(sa.Column("css_sec_per_100m", sa.Float(), nullable=True))
        batch.add_column(sa.Column("vl_to_hrss_k", sa.Float(), nullable=True))
        batch.add_column(sa.Column("vl_ref_kg", sa.Float(), nullable=True))
        batch.add_column(sa.Column("vl_calibrated_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("vl_calibration_meta_json", sa.Text(), nullable=True))
        batch.add_column(sa.Column("personal_policy_json", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("athlete_profile") as batch:
        for col in (
            "personal_policy_json",
            "vl_calibration_meta_json",
            "vl_calibrated_at",
            "vl_ref_kg",
            "vl_to_hrss_k",
            "css_sec_per_100m",
            "w_prime_j",
            "cp_w",
            "d_prime_m",
            "cs_mps",
            "ift_30_15_v",
            "mss_mps",
            "map_w",
            "mas_mps",
            "vdot",
            "height_cm",
            "birth_date",
        ):
            batch.drop_column(col)

    with op.batch_alter_table("baseline") as batch:
        batch.drop_column("cv_pct")
        batch.drop_column("swc_05")
        batch.drop_column("swc_02")

    with op.batch_alter_table("acwr") as batch:
        for col in (
            "combined_acwr_28d",
            "strength_volume_28d_ewma",
            "strength_volume_7d_kg",
            "strength_acwr_zone",
            "strength_acwr_28d",
            "aerobic_cv_pct",
            "aerobic_monotony_7d",
            "aerobic_acwr_zone",
            "aerobic_acwr_28d",
        ):
            batch.drop_column(col)

    with op.batch_alter_table("training_load") as batch:
        batch.add_column(sa.Column("estimated_srpe", sa.Float(), nullable=True))
        batch.add_column(sa.Column("iwvl_load", sa.Float(), nullable=True))
        for col in (
            "activity_temp_source",
            "activity_wbgt_c",
            "activity_altitude_m",
            "activity_wind_mps",
            "activity_humidity_pct",
            "activity_temp_c",
            "combined_calibrated_load",
            "strength_pattern_sets_json",
            "strength_effective_sets",
            "strength_volume_load_kg",
            "aerobic_rtss",
            "aerobic_hrss",
            "aerobic_trimp",
        ):
            batch.drop_column(col)
