"""Alembic 单基线迁移测试（26 张现役表）。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

HEAD_REVISION = "d4e5f6a7b8c9"
HEAD_TABLES = {
    "acwr",
    "athlete_profile",
    "audit_event",
    "baseline",
    "daily_plan_proposal",
    "daily_report",
    "environment_daily",
    "exercise_e1rm_history",
    "fault_recovery_task",
    "fitness_benchmark",
    "garmin_activity_record",
    "message",
    "monthly_report",
    "plan_12w",
    "risk_assessment",
    "standard_daily",
    "strategy_event",
    "strategy_version",
    "sync_ledger",
    "system_config",
    "task_run",
    "training_conflict",
    "training_load",
    "training_session",
    "weekly_plan",
    "weekly_report",
}

_BACKEND = Path(__file__).resolve().parents[1]


def _alembic_config(db_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    monkeypatch.setenv("DB_PATH", str(db_path))
    cfg = Config(str(_BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND / "app" / "db" / "migrations"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    return cfg


def _table_names(db_path: Path) -> set[str]:
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    finally:
        conn.close()
    return {r[0] for r in rows if not r[0].startswith("sqlite") and r[0] != "alembic_version"}


def test_upgrade_head_creates_all_26_tables_and_is_idempotent(tmp_path, monkeypatch):
    db = tmp_path / "head.db"
    cfg = _alembic_config(db, monkeypatch)
    command.upgrade(cfg, "head")
    assert _table_names(db) == HEAD_TABLES
    command.upgrade(cfg, "head")
    assert _table_names(db) == HEAD_TABLES

    engine = create_engine(f"sqlite:///{db}")
    with engine.connect() as conn:
        ver = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
        assert ver == HEAD_REVISION
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(standard_daily)"))}
    assert {"hrv_low_upper", "hrv_balanced_low", "hrv_balanced_high", "sleep_score"} <= cols


def test_stamp_head_preserves_existing_data(tmp_path, monkeypatch):
    db = tmp_path / "existing.db"
    cfg = _alembic_config(db, monkeypatch)
    command.upgrade(cfg, "head")

    engine = create_engine(f"sqlite:///{db}")
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO standard_daily (date, created_at) "
                "VALUES ('2026-10-14', '2026-10-14 08:00:00')"
            )
        )
        conn.execute(text("DROP TABLE alembic_version"))

    command.stamp(cfg, "head")
    assert _table_names(db) == HEAD_TABLES
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM standard_daily")).scalar() == 1
        ver = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
        assert ver == HEAD_REVISION


def test_downgrade_base_drops_all_tables(tmp_path, monkeypatch):
    db = tmp_path / "down.db"
    cfg = _alembic_config(db, monkeypatch)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")
    assert _table_names(db) == set()
