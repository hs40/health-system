"""load v2.0.0: single-track 42d CTL-ATL-TSB, Foster Monotony, drop Tredict tables.

Revision ID: d4e5f6a7b8c9
Revises: c3d4e5f6a7b8
Create Date: 2026-12-06 22:50:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "d4e5f6a7b8c9"
down_revision: str | None = "c3d4e5f6a7b8"
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None


def _has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def _has_col(table: str, col: str) -> bool:
    insp = sa.inspect(op.get_bind())
    return any(c["name"] == col for c in insp.get_columns(table))


def upgrade() -> None:
    if _has_table("tredict_activity"):
        op.drop_table("tredict_activity")
    if _has_table("tredict_generated"):
        op.drop_table("tredict_generated")

    if _has_table("training_load") and not _has_col("training_load", "estimated_srpe"):
        with op.batch_alter_table("training_load") as batch:
            batch.add_column(sa.Column("estimated_srpe", sa.Float(), nullable=True))

    if _has_table("acwr"):
        with op.batch_alter_table("acwr") as batch:
            if not _has_col("acwr", "ctl_42d"):
                batch.add_column(
                    sa.Column("ctl_42d", sa.Float(), nullable=False, server_default="0.0")
                )
            if not _has_col("acwr", "atl_7d"):
                batch.add_column(
                    sa.Column("atl_7d", sa.Float(), nullable=False, server_default="0.0")
                )
            if not _has_col("acwr", "tsb_42d"):
                batch.add_column(
                    sa.Column("tsb_42d", sa.Float(), nullable=False, server_default="0.0")
                )
            if not _has_col("acwr", "acwr_42d"):
                batch.add_column(sa.Column("acwr_42d", sa.Float(), nullable=True))
            if not _has_col("acwr", "monotony_7d"):
                batch.add_column(sa.Column("monotony_7d", sa.Float(), nullable=True))
            if not _has_col("acwr", "weekly_strain"):
                batch.add_column(sa.Column("weekly_strain", sa.Float(), nullable=True))
            if not _has_col("acwr", "acwr_uncertain"):
                batch.add_column(
                    sa.Column(
                        "acwr_uncertain",
                        sa.Boolean(),
                        nullable=False,
                        server_default=sa.text("0"),
                    )
                )
            for old_col in ("acute", "chronic", "ratio"):
                if _has_col("acwr", old_col):
                    batch.drop_column(old_col)


def downgrade() -> None:
    if _has_table("acwr"):
        with op.batch_alter_table("acwr") as batch:
            if not _has_col("acwr", "acute"):
                batch.add_column(
                    sa.Column("acute", sa.Float(), nullable=False, server_default="0.0")
                )
            if not _has_col("acwr", "chronic"):
                batch.add_column(
                    sa.Column("chronic", sa.Float(), nullable=False, server_default="0.0")
                )
            if not _has_col("acwr", "ratio"):
                batch.add_column(sa.Column("ratio", sa.Float(), nullable=True))
            for new_col in (
                "ctl_42d",
                "atl_7d",
                "tsb_42d",
                "acwr_42d",
                "monotony_7d",
                "weekly_strain",
                "acwr_uncertain",
            ):
                if _has_col("acwr", new_col):
                    batch.drop_column(new_col)

    if _has_table("training_load") and _has_col("training_load", "estimated_srpe"):
        with op.batch_alter_table("training_load") as batch:
            batch.drop_column("estimated_srpe")

    if not _has_table("tredict_activity"):
        op.create_table(
            "tredict_activity",
            sa.Column("tredict_id", sa.String(), primary_key=True),
            sa.Column("local_date", sa.Date(), nullable=True),
            sa.Column("sport_type", sa.String(), nullable=True),
            sa.Column("matched_garmin_id", sa.String(), nullable=True),
        )
        op.create_index("ix_tredict_activity_local_date", "tredict_activity", ["local_date"])
        op.create_index("ix_tredict_activity_sport_type", "tredict_activity", ["sport_type"])
        op.create_index(
            "ix_tredict_activity_matched_garmin_id",
            "tredict_activity",
            ["matched_garmin_id"],
        )
    if not _has_table("tredict_generated"):
        op.create_table(
            "tredict_generated",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("entity", sa.String(), nullable=True),
            sa.Column("entity_key", sa.String(), nullable=True),
            sa.Column("content_hash", sa.String(), nullable=True),
        )
        op.create_index("ix_tredict_generated_entity", "tredict_generated", ["entity"])
        op.create_index("ix_tredict_generated_entity_key", "tredict_generated", ["entity_key"])
        op.create_index(
            "ix_tredict_generated_content_hash", "tredict_generated", ["content_hash"]
        )
