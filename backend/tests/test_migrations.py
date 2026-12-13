"""Alembic 单基线迁移测试（26 张现役表）。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

HEAD_REVISION = "e5f6a7b8c9d0"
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


def test_sse_v3_migration_columns_and_roundtrip(tmp_path, monkeypatch):
    db = tmp_path / "v3.db"
    cfg = _alembic_config(db, monkeypatch)
    command.upgrade(cfg, "d4e5f6a7b8c9")
    command.upgrade(cfg, "head")

    engine = create_engine(f"sqlite:///{db}")
    with engine.connect() as conn:
        tl_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(training_load)"))}
        acwr_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(acwr)"))}
        base_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(baseline)"))}
        prof_cols = {r[1] for r in conn.execute(text("PRAGMA table_info(athlete_profile)"))}

    assert {
        "aerobic_trimp",
        "aerobic_hrss",
        "aerobic_rtss",
        "strength_volume_load_kg",
        "strength_effective_sets",
        "strength_pattern_sets_json",
        "combined_calibrated_load",
        "activity_temp_c",
        "activity_humidity_pct",
        "activity_wind_mps",
        "activity_altitude_m",
        "activity_wbgt_c",
        "activity_temp_source",
    } <= tl_cols
    assert "iwvl_load" not in tl_cols
    assert "estimated_srpe" not in tl_cols
    assert {
        "aerobic_acwr_28d",
        "aerobic_acwr_zone",
        "aerobic_monotony_7d",
        "aerobic_cv_pct",
        "strength_acwr_28d",
        "strength_acwr_zone",
        "strength_volume_7d_kg",
        "strength_volume_28d_ewma",
        "combined_acwr_28d",
        "ctl_42d",
        "atl_7d",
        "tsb_42d",
    } <= acwr_cols
    assert {"swc_02", "swc_05", "cv_pct"} <= base_cols
    assert {
        "birth_date",
        "height_cm",
        "vdot",
        "mas_mps",
        "vl_to_hrss_k",
        "vl_ref_kg",
        "vl_calibrated_at",
        "vl_calibration_meta_json",
        "personal_policy_json",
    } <= prof_cols

    # 可逆回滚后再升级
    command.downgrade(cfg, "d4e5f6a7b8c9")
    command.upgrade(cfg, "head")
