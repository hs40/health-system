"""Commit 2 单测：只读影子对比 CLI（旧规则 vs sse_bridge 迁移矩阵与触发差异）。"""

from __future__ import annotations

import datetime as dt
import math
from pathlib import Path

import pytest
from sqlmodel import SQLModel, create_engine

import app.orchestrator.shadow_diff_cli as shadow_diff_cli
from app.config import Settings
from app.db.models import AcwrRow, BaselineRow, StandardDailyRow, TrainingLoadRow
from app.orchestrator.shadow_diff_cli import run_shadow_diff
from tests.conftest import make_settings, mem_session


def test_shadow_diff_cli_matrix_and_read_only(tmp_path: Path) -> None:
    settings: Settings = make_settings(tmp_path)
    base_day = dt.date(2026, 11, 1)

    with mem_session() as sess:
        for i in range(20):
            d = base_day + dt.timedelta(days=i)
            hrv = 45.0 if i < 19 else 28.0
            rhr = 52 if i < 19 else 62
            aer_28 = 1.05 if i < 19 else 2.15
            sess.add(
                StandardDailyRow(
                    date=d,
                    resting_heart_rate=rhr,
                    hrv_last_night_avg=hrv,
                    hrv_status="BALANCED" if i < 19 else "LOW",
                    sleep_duration_sec=int(7.2 * 3600) if i < 19 else int(4.5 * 3600),
                    sleep_score=80 if i < 19 else 42,
                    body_battery_morning=78 if i < 19 else 30,
                )
            )
            sess.add(
                AcwrRow(
                    date=d,
                    ctl_42d=50.0,
                    atl_7d=52.0 if i < 19 else 108.0,
                    tsb_42d=-2.0 if i < 19 else -58.0,
                    acwr_42d=1.04 if i < 19 else 2.16,
                    aerobic_acwr_28d=aer_28,
                    strength_acwr_28d=1.05,
                    monotony_7d=1.4,
                )
            )
            sess.add(
                TrainingLoadRow(
                    date=d,
                    combined=50.0,
                    aerobic_hrss=50.0,
                    activity_temp_c=18.5,
                    activity_altitude_m=420.0,
                )
            )
        for metric, mean, std in (
            ("hrv_last_night_avg", 45.0, 4.0),
            ("ln_rmssd", math.log(45.0), 0.12),
            ("resting_heart_rate", 52.0, 2.0),
        ):
            sess.add(
                BaselineRow(
                    metric=metric,
                    version=3,
                    window_days=28,
                    mean=mean,
                    std=std,
                    p10=mean - std,
                    p90=mean + std,
                    mature=True,
                )
            )
        sess.commit()

        res = run_shadow_diff(sess, settings, limit=30)
        assert res["total_days"] == 20
        assert sum(res["transition_matrix"].values()) == 20
        assert any(row["new_priority"] == "P1" for row in res["high_risk_days"])
        latest = res["high_risk_days"][0]
        assert latest["date"] == (base_day + dt.timedelta(days=19)).isoformat()
        assert latest["aerobic_acwr_28d"] == 2.15
        assert latest["in_activity_env"] is not None


def test_shadow_diff_cli_main_entrypoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    test_engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(test_engine)
    monkeypatch.setattr(shadow_diff_cli, "engine", test_engine)
    monkeypatch.setattr(shadow_diff_cli, "get_settings", lambda: make_settings(tmp_path))

    rc = shadow_diff_cli.main(["--limit", "5"])
    assert rc == 0
