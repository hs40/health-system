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
from app.schemas.enums import PriorityLevel
from app.services.sse_bridge import evaluate_host_arbitration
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


def test_host_priority_calibration_yellow_cr08_and_rountree_redlines() -> None:
    d = dt.date(2026, 12, 12)
    # 1. YELLOW (65-79) 维持 P4 (MAINTAIN)，CR-08 配对 < 12 组忽略，且即使超 12 组也不升 P2/P3
    res_yellow = evaluate_host_arbitration(
        as_of_date=d,
        hrv_rmssd_ms=42.0,
        ln_rmssd_baseline_mean=3.85,
        ln_rmssd_baseline_std=0.20,
        rhr_bpm=53.0,
        rhr_baseline_mean=52.0,
        rhr_baseline_std=2.5,
        sleep_hours=6.4,
        sleep_score=68.0,
        body_battery_morning=66.0,
        aerobic_acwr=1.05,
        strength_acwr=1.05,
        weekly_pattern_sets={"vertical_push": 6.0, "vertical_pull": 0.0},
        min_pair_sets=12.0,
    )
    assert 65.0 <= res_yellow.readiness.score < 80.0
    assert res_yellow.host_priority is PriorityLevel.MAINTAIN
    assert res_yellow.concurrent_guardrails == []

    # 2. CR-08 达到 28d 门槛后透出到 concurrent_guardrails，但绝不把 GREEN 日污染为 P3 进阶或 P2
    res_cr = evaluate_host_arbitration(
        as_of_date=d,
        hrv_rmssd_ms=80.0,
        ln_rmssd_baseline_mean=4.25,
        ln_rmssd_baseline_std=0.15,
        rhr_bpm=48.0,
        rhr_baseline_mean=51.0,
        rhr_baseline_std=2.5,
        sleep_hours=7.5,
        sleep_score=88.0,
        body_battery_morning=85.0,
        aerobic_acwr=1.0,
        strength_acwr=1.0,
        weekly_pattern_sets={"knee_dominant": 20.0, "hip_dominant": 8.0},
        min_pair_sets=12.0,
    )
    assert len(res_cr.concurrent_guardrails) == 1
    assert res_cr.arbitration.highest_priority == "P3"
    assert res_cr.host_priority is PriorityLevel.PROGRESS

    # 3. 单维度极端睡眠 < 5.0h 虽其余全绿仍触发 ACUTE-SLEEP-HOURS -> P1 (REST)
    res_sleep = evaluate_host_arbitration(
        as_of_date=d,
        hrv_rmssd_ms=79.0,
        ln_rmssd_baseline_mean=4.23,
        ln_rmssd_baseline_std=0.15,
        rhr_bpm=43.0,
        rhr_baseline_mean=46.9,
        rhr_baseline_std=2.0,
        sleep_hours=4.5,
        sleep_score=59.0,
        body_battery_morning=93.0,
        aerobic_acwr=0.95,
    )
    assert res_sleep.host_priority is PriorityLevel.REST
    assert any("ACUTE-SLEEP-HOURS" in t for t in res_sleep.acute_redline_triggers)

    # 4. Rountree 复合判据：RHR >= +5 且 HRV < low_upper -> P1 (REST)
    res_rountree = evaluate_host_arbitration(
        as_of_date=d,
        hrv_rmssd_ms=44.0,
        hrv_low_upper=48.0,
        ln_rmssd_baseline_mean=4.15,
        ln_rmssd_baseline_std=0.15,
        rhr_bpm=57.0,
        rhr_baseline_mean=51.0,
        rhr_baseline_std=2.0,
        sleep_hours=7.2,
        sleep_score=80.0,
        body_battery_morning=78.0,
        aerobic_acwr=1.0,
    )
    assert res_rountree.host_priority is PriorityLevel.REST
    assert any("ACUTE-ROUNTREE-RHR-HRV" in t for t in res_rountree.acute_redline_triggers)
