"""宿主桥接层 (sse_bridge) 集成测试：验证 P0 隔离、男性纯客观、个人策略叠加与双轨风控。"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import models as db_models
from app.domain.daily_adjustment import CoachDecision, CoachRuleInput, CoachRuleVerdict
from app.domain.rule_registry import RISK_RULE_VERSION
from app.main import app
from app.schemas.domain import StandardDaily
from app.schemas.enums import PriorityLevel
from app.services.daily_coach_service import _merge_sse_bridge_verdict
from app.services.sse_bridge import (
    PersonalPolicyOverlay,
    evaluate_day_for_host,
    evaluate_host_arbitration,
)
from app.storage.standard_store import upsert_standard
from sse.schemas import EnvironmentInput, HeatRisk, PrimaryGoal, Sex, SportModality
from tests.conftest import make_settings, mem_session


def test_bridge_fixes_male_objective_and_never_exposes_p0() -> None:
    d = dt.date(2026, 12, 10)
    res = evaluate_host_arbitration(
        as_of_date=d,
        hrv_rmssd_ms=55.0,
        ln_rmssd_baseline_mean=4.0,
        ln_rmssd_baseline_std=0.2,
        rhr_bpm=52.0,
        rhr_baseline_mean=51.0,
        rhr_baseline_std=2.5,
        sleep_hours=7.5,
        sleep_score=85.0,
        body_battery_morning=82.0,
        aerobic_acwr=1.05,
        strength_acwr=1.10,
        primary_goal=PrimaryGoal.BODY_COMP_HEALTH,
    )
    assert res.arbitration.highest_priority != "P0"
    assert res.arbitration.highest_priority in ("P1", "P2", "P3", "P4")
    assert res.readiness.data_tier.value in ("T1", "T2")


def test_bridge_personal_policy_overlay_and_no_subjective_tables() -> None:
    # 宿主数据库不存在主观打卡表或女性/经期字段
    table_names = set(db_models.SQLModel.metadata.tables.keys())
    assert "subjective_checkin" not in table_names
    for tbl in db_models.SQLModel.metadata.tables.values():
        cols = set(tbl.columns.keys())
        assert "menstrual_phase" not in cols
        assert "acute_pain_score_0_10" not in cols

    d = dt.date(2026, 12, 11)
    pol = PersonalPolicyOverlay.from_json(
        '{"night_shift_day0_max_min": 45, "strength_cutoff_time": "19:30", '
        '"home_no_cardio_machines": true, "outdoor_min_temp_c": 5.0}'
    )
    res = evaluate_host_arbitration(
        as_of_date=d,
        sleep_hours=7.0,
        sleep_score=80.0,
        body_battery_morning=75.0,
        aerobic_acwr=1.60,
        strength_acwr=1.05,
        env_input=EnvironmentInput(ambient_temp_c=3.0),
        is_night_shift_today=True,
        planned_time_hhmm="20:00",
        planned_modality=SportModality.RUNNING,
        policy=pol,
    )
    assert res.arbitration.highest_priority == "P2"
    assert res.force_indoor is True
    assert res.strength_forbidden is False
    assert res.max_duration_min == 45
    assert any("5.0°C" in n for n in res.policy_notes)
    assert any("19:30" in n for n in res.policy_notes)
    assert Sex.MALE.value == "male"


def test_bridge_alcohol_spo2_and_evening_soft_tip() -> None:
    d = dt.date(2026, 12, 14)
    common = dict(
        as_of_date=d,
        hrv_rmssd_ms=72.0,
        ln_rmssd_baseline_mean=4.20,
        ln_rmssd_baseline_std=0.15,
        rhr_bpm=49.0,
        rhr_baseline_mean=51.0,
        rhr_baseline_std=2.0,
        sleep_hours=7.8,
        sleep_score=88.0,
        body_battery_morning=85.0,
        aerobic_acwr=1.05,
        strength_acwr=1.05,
    )
    res_alc = evaluate_host_arbitration(**common, alcohol_prev=True)
    assert res_alc.host_priority is PriorityLevel.MAINTAIN
    assert res_alc.progress_eligible is False

    res_spo2 = evaluate_host_arbitration(**common, spo2_lowest=78)
    assert res_spo2.host_priority is PriorityLevel.MAINTAIN
    assert res_spo2.progress_eligible is False

    # 19:30 仅保留生活软提醒，绝不硬性禁止力量训练
    res_late = evaluate_host_arbitration(**common, planned_time_hhmm="19:45")
    assert res_late.strength_forbidden is False
    assert any("19:30" in n for n in res_late.policy_notes)


def test_evaluate_day_for_host_prefers_measured_activity_env_over_forecast(tmp_path: Path) -> None:
    """同日存在实测运动环境与和风预报时，evaluate_day_for_host 严格优先使用实测环境。"""
    s = make_settings(tmp_path)
    day = dt.date(2026, 7, 15)
    with mem_session() as sess:
        upsert_standard(
            sess,
            StandardDaily(
                date=day,
                resting_heart_rate=52,
                hrv_last_night_avg=60.0,
                sleep_duration_sec=int(7.2 * 3600),
                sleep_score=80,
                body_battery_morning=78,
            ),
        )
        sess.add(
            db_models.TrainingLoadRow(
                date=day,
                combined=55.0,
                aerobic_hrss=55.0,
                activity_temp_c=31.5,
                activity_humidity_pct=78.0,
                activity_wind_mps=1.0,
                activity_wbgt_c=29.2,
                activity_temp_source="activity_weather",
            )
        )
        sess.add(
            db_models.EnvironmentDailyRow(
                date=day,
                location="test",
                temp_c=18.0,
                humidity=40.0,
                available=True,
            )
        )
        sess.commit()

        res = evaluate_day_for_host(sess, day, s)
        assert res.environment.heat_risk is HeatRisk.VERY_HIGH
        assert res.environment.volume_multiplier < 1.0


def test_ops_health_reads_rule_registry_and_bridge_updates_readiness_grade(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """/ops/health 以 RISK_RULE_VERSION 为准，且 _merge_sse_bridge_verdict 同步刷新评级。"""
    from app.api import ops as ops_api

    stale_settings = make_settings(tmp_path).model_copy(update={"risk_rule_version": "0.2.0"})
    monkeypatch.setattr(ops_api, "get_settings", lambda: stale_settings)
    res = TestClient(app).get("/api/ops/health")
    assert res.status_code == 200
    assert res.json()["risk_rule_version"] == RISK_RULE_VERSION

    bridge = evaluate_host_arbitration(
        as_of_date=dt.date(2026, 12, 14),
        hrv_rmssd_ms=72.0,
        ln_rmssd_baseline_mean=4.20,
        ln_rmssd_baseline_std=0.15,
        rhr_bpm=48.0,
        rhr_baseline_mean=51.0,
        rhr_baseline_std=2.0,
        sleep_hours=8.0,
        sleep_score=90.0,
        body_battery_morning=90.0,
        aerobic_acwr=1.05,
        strength_acwr=1.05,
    )
    stale_verdict = CoachRuleVerdict(
        decision=CoachDecision.MAINTAIN,
        readiness_score=50,
        readiness_grade="fair",
        max_hr_zone="Z2",
        max_duration_min=45,
        min_duration_min=15,
        allowed_sports=("running",),
    )
    merged = _merge_sse_bridge_verdict(
        stale_verdict, CoachRuleInput(on_date=dt.date(2026, 12, 14)), bridge
    )
    assert merged.readiness_score is not None and merged.readiness_score >= 80
    assert merged.readiness_grade == "excellent"


def test_evaluate_day_for_host_ignores_qweather_and_yesterday_env(tmp_path: Path) -> None:
    """sse_bridge 严格只读当日实测运动气象，绝不消费和风预报或昨日活动温度。"""
    s = make_settings(tmp_path)
    day = dt.date(2026, 7, 20)
    yest = day - dt.timedelta(days=1)
    with mem_session() as sess:
        upsert_standard(
            sess,
            StandardDaily(
                date=day,
                resting_heart_rate=51,
                hrv_last_night_avg=65.0,
                sleep_duration_sec=int(7.5 * 3600),
                sleep_score=84,
                body_battery_morning=82,
            ),
        )
        # (a) 今日仅有和风高温预报、无运动实测；(b) 昨日有高温高海拔活动
        sess.add(
            db_models.EnvironmentDailyRow(
                date=day,
                location="test",
                temp_c=38.0,
                humidity=85.0,
                available=True,
            )
        )
        sess.add(
            db_models.TrainingLoadRow(
                date=yest,
                combined=60.0,
                aerobic_hrss=60.0,
                activity_temp_c=35.0,
                activity_humidity_pct=80.0,
                activity_altitude_m=2200.0,
                activity_wbgt_c=31.0,
                activity_temp_source="garmin_activity_weather",
            )
        )
        sess.commit()

        res_no_today = evaluate_day_for_host(sess, day, s)
        assert res_no_today.in_activity_env is None
        # v5.0.7: 练前无今日 FIT 实测时消费当日和风实时天气，但仍严格忽略昨日高海拔活动
        assert res_no_today.environment.heat_risk is not HeatRisk.NORMAL
        assert res_no_today.environment.altitude_zone.value == "sea_level"

        # (c) 今日补入温和实测运动气象，严格优先于和风实时天气
        sess.add(
            db_models.TrainingLoadRow(
                date=day,
                combined=40.0,
                aerobic_hrss=40.0,
                activity_temp_c=19.5,
                activity_humidity_pct=55.0,
                activity_wind_mps=2.0,
                activity_altitude_m=40.0,
                activity_wbgt_c=16.5,
                activity_temp_source="garmin_activity_weather",
            )
        )
        sess.commit()

        res_today = evaluate_day_for_host(sess, day, s)
        assert res_today.in_activity_env is not None
        assert res_today.in_activity_env["temp_c"] == 19.5
        assert res_today.environment.heat_risk is HeatRisk.NORMAL
        assert res_today.environment.volume_multiplier == 1.0


def test_evaluate_day_for_host_single_day_rhr_plus5_not_p1_vs_3days_p1(tmp_path: Path) -> None:
    """单日 RHR +5.1 bpm 不被 sse 误判 ENDURANCE_OT/P1；连续 3 日 >+5 bpm 时触发 P1。"""
    from sse.schemas import OtClassification

    s = make_settings(tmp_path)
    day = dt.date(2026, 12, 14)
    with mem_session() as sess:
        sess.add(
            db_models.BaselineRow(
                metric="resting_heart_rate",
                version=1,
                window_days=28,
                mean=50.0,
                std=2.0,
                p10=48.0,
                p90=53.0,
                mature=True,
            )
        )
        sess.add(
            db_models.BaselineRow(
                metric="ln_rmssd",
                version=1,
                window_days=28,
                mean=4.1,
                std=0.15,
                p10=3.9,
                p90=4.3,
                mature=True,
            )
        )
        # D-2, D-1 正常 RHR=50，仅 D0 单日 RHR=55.1 (+5.1 bpm) 且 HRV 正常、8h 睡眠
        for offset, rhr in ((2, 50), (1, 50), (0, 55)):
            d_i = day - dt.timedelta(days=offset)
            upsert_standard(
                sess,
                StandardDaily(
                    date=d_i,
                    resting_heart_rate=rhr,
                    hrv_last_night_avg=62.0,
                    sleep_duration_sec=8 * 3600,
                    sleep_score=85,
                    body_battery_morning=82,
                ),
            )
        sess.commit()

        res_1d = evaluate_day_for_host(sess, day, s)
        assert res_1d.readiness.ot_classification is OtClassification.NONE
        assert res_1d.host_priority is not PriorityLevel.REST

        # 改为连续 3 日 RHR=55 (恰好 +5.0 bpm >= +5.0 bpm) -> 触发 ENDURANCE_OT & P1 且放行拉伸
        for offset in (2, 1, 0):
            d_i = day - dt.timedelta(days=offset)
            upsert_standard(
                sess,
                StandardDaily(
                    date=d_i,
                    resting_heart_rate=55,
                    hrv_last_night_avg=62.0,
                    sleep_duration_sec=8 * 3600,
                    sleep_score=85,
                    body_battery_morning=82,
                ),
            )
        sess.commit()

        res_3d = evaluate_day_for_host(sess, day, s)
        assert res_3d.readiness.ot_classification is OtClassification.ENDURANCE_OT
        assert res_3d.arbitration.highest_priority == "P1"
        assert res_3d.host_priority is PriorityLevel.REST
        assert res_3d.arbitration.allow_stretching is True
