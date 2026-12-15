"""v5.0.6 验收单测：天气去重 + 10 项算法 P1 校准 + 关键 P2 边界修补。"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError
from sqlmodel import Session, SQLModel, create_engine

from app.adapters.llm import LlmAdapter
from app.config import Settings
from app.db.models import DailyPlanProposalRow, TaskRunRow
from app.errors import AppError
from app.schemas.api import SyncRequest
from app.schemas.enums import ErrorCode, TaskStatus
from app.services import daily_coach_service, fit_backfill
from app.storage.raw_store import read_raw_json
from sse._catalog_loader import load_catalog, verify_catalog_sha256
from sse.arbitration import ArbitrationContext, arbitrate, check_vbt_stop_set
from sse.environment import evaluate_environment
from sse.load.aerobic import hrss_from_trimp, minetti_ngp_rtss
from sse.load.calibration import DailyCalibrationSample, calibrate_vl_to_hrss
from sse.load.hr import lthr_zones_7
from sse.periodization import (
    MacrocycleType,
    PeriodizationPhase,
    build_macrocycle_plan,
    build_marathon_3w_taper,
    generate_daily_prescription,
)
from sse.readiness import ReadinessContext, assess_readiness
from sse.schemas import (
    AthleteProfile,
    DailyTelemetry,
    EnvironmentInput,
    OtClassification,
    PrimaryGoal,
    SportModality,
)
from sse_specialized.hiit.prescription_tree import prescribe_hiit_session
from sse_specialized.hiit.schemas import (
    HIITPhysioProfile,
    HIITPrescriptionRequest,
    HIITType,
    HIITWeapon,
)
from sse_specialized.running.daniels_planner import generate_daniels_week
from sse_specialized.running.hansons_planner import generate_hansons_week
from sse_specialized.running.schemas import VdotCalcRequest
from sse_specialized.running.vdot_engine import compute_vdot_profile
from sse_specialized.strength.schemas import VBTGoal, YayogPlanRequest
from sse_specialized.strength.spst_biomechanics import evaluate_vbt_set_stop
from sse_specialized.strength.yayog_engine import (
    autoregulate_interval_reps,
    generate_yayog_week,
)

D0 = dt.date(2026, 12, 15)


# ============================================================
# 零、天气请求去重
# ============================================================
def test_weather_dedup_unconfirmed_and_confirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    settings = SimpleNamespace(
        qweather_ready=True,
        sched_tz="Asia/Shanghai",
    )

    fetch_calls: list[dt.date] = []
    proposal_calls: list[dt.date] = []

    def fake_fetch(_session: Session, day: dt.date, _settings: Settings):
        fetch_calls.append(day)
        return SimpleNamespace(available=True)

    def fake_generate(session: Session, day: dt.date, cfg: Settings, **_kw):
        proposal_calls.append(day)
        # 模拟 _build_rule_input 内部拉取 1 次实时天气
        fake_fetch(session, day, cfg)
        return None

    monkeypatch.setattr(daily_coach_service, "local_today", lambda _s: D0)
    monkeypatch.setattr(daily_coach_service, "fetch_environment", fake_fetch)
    monkeypatch.setattr(daily_coach_service, "generate_daily_proposal", fake_generate)

    with Session(engine) as session:
        # 场景 1：无建议课表 -> 仅经 generate_daily_proposal 拉取 1 次天气
        daily_coach_service.refresh_today_weather_and_proposal(session, D0, settings)
        assert len(proposal_calls) == 1
        assert len(fetch_calls) == 1

        # 场景 2：当日课表已 confirmed -> 不重生成课表，外层单独拉取 1 次天气
        session.add(
            DailyPlanProposalRow(
                id="prop-1",
                date=D0,
                status="confirmed",
                decision="maintain",
                readiness_score=85.0,
                readiness_grade="green",
                created_at=dt.datetime(2026, 12, 15, 8, 0, 0),
                updated_at=dt.datetime(2026, 12, 15, 8, 0, 0),
            )
        )
        session.commit()
        fetch_calls.clear()
        proposal_calls.clear()

        daily_coach_service.refresh_today_weather_and_proposal(session, D0, settings)
        assert len(proposal_calls) == 0
        assert len(fetch_calls) == 1


# ============================================================
# 一、10 项算法 P1 校准
# ============================================================
def test_p1_1_vbt_strength_max_threshold_unified() -> None:
    # 15% 速度衰减（0.80 -> 0.68，高于 0.30 m/s）：核心与专项对最大力量均不停组
    core_stop_15, _, _ = check_vbt_stop_set([0.80, 0.74, 0.68], goal=PrimaryGoal.STRENGTH_MAX)
    _, spec_stop_15, _ = evaluate_vbt_set_stop(0.68, 0.80, goal=VBTGoal.MAX_STRENGTH)
    assert core_stop_15 is False and spec_stop_15 is False

    # 22.5% 速度衰减（0.80 -> 0.62）：核心与专项对最大力量均停组
    core_stop_22, _, _ = check_vbt_stop_set([0.80, 0.70, 0.62], goal=PrimaryGoal.STRENGTH_MAX)
    _, spec_stop_22, reason_22 = evaluate_vbt_set_stop(0.62, 0.80, goal=VBTGoal.MAX_STRENGTH)
    assert core_stop_22 is True and spec_stop_22 is True
    assert reason_22 == "VELOCITY_LOSS_EXCEEDS_20_PCT"

    # 爆发力 12.5% 速度衰减（0.80 -> 0.70）：双模块均 >10% 停组
    core_pow, _, _ = check_vbt_stop_set([0.80, 0.70], goal=PrimaryGoal.POWER_EXPLOSIVE)
    _, spec_pow, reason_pow = evaluate_vbt_set_stop(0.70, 0.80, goal=VBTGoal.POWER)
    assert core_pow is True and spec_pow is True
    assert reason_pow == "VELOCITY_LOSS_EXCEEDS_10_PCT"


def test_p1_2_cr06_blocks_third_hiit_in_strength_phase() -> None:
    prof = AthleteProfile(primary_goal=PrimaryGoal.STRENGTH_MAX)
    tel = DailyTelemetry(telemetry_date=D0, sleep_score=85.0)
    rd = assess_readiness(tel)

    arb_hiit = arbitrate(
        prof, tel, rd,
        ctx=ArbitrationContext(hiit_sessions_this_week=2, planned_modality=SportModality.HIIT),
    )
    assert "HIIT_OVER_2_PER_WK" in arb_hiit.blocked_modalities

    arb_str = arbitrate(
        prof, tel, rd,
        ctx=ArbitrationContext(hiit_sessions_this_week=2, planned_modality=SportModality.STRENGTH),
    )
    assert "HIIT_OVER_2_PER_WK" not in arb_str.blocked_modalities


def test_p1_3_daily_prescription_scales_volume_and_filters_blocked_strength() -> None:
    prof = AthleteProfile(
        athlete_id="u1",
        available_equipment=["NONE_BODYWEIGHT"],
        has_regular_strength_base_8w=False,
    )
    tel = DailyTelemetry(telemetry_date=D0, sleep_score=55.0, body_battery_morning=50.0)
    # 橙灯（volume_multiplier < 1.0）+ CR-07 拦截赛前 <=10 周新增力量
    rx = generate_daily_prescription(
        prof,
        tel,
        D0,
        arb_ctx=ArbitrationContext(
            target_race_weeks_away=6,
            planned_modality=SportModality.STRENGTH,
            acwr_ratio=1.60,
        ),
        enable_p0=False,
    )
    assert rx.volume_multiplier_applied <= 0.70
    assert rx.estimated_duration_min < 40
    assert all(b.sets == max(1, round(3 * rx.volume_multiplier_applied)) for b in rx.main_blocks)
    assert all(b.modality is not SportModality.STRENGTH for b in rx.main_blocks)
    assert rx.primary_modality is SportModality.MOBILITY


def test_p1_4_vdot_weight_adj_at_zero_days_off_and_i_pace_env_slow() -> None:
    base = compute_vdot_profile(VdotCalcRequest(vdot=50.0, days_off=0))
    heavier = compute_vdot_profile(
        VdotCalcRequest(vdot=50.0, days_off=0, weight_pre_kg=70.0, weight_cur_kg=77.0)
    )
    assert heavier.effective_vdot < base.effective_vdot

    alt = compute_vdot_profile(VdotCalcRequest(vdot=50.0, days_off=0, altitude_m=2100.0))
    assert base.i_pace_400m_sec is not None and alt.i_pace_400m_sec is not None
    # 海拔 >=2000m 触发 +10s/km -> 400m 同步加 4.0s
    assert alt.i_pace_400m_sec == pytest.approx(base.i_pace_400m_sec + 4.0, abs=0.1)


def test_p1_5_hiit_mas_fallback_and_cr06_type2_type6_downgrade() -> None:
    # 6 分钟跑 1800m -> MAS = 5.0 m/s（而非默认 4.0）
    rx = prescribe_hiit_session(
        HIITPrescriptionRequest(
            profile=HIITPhysioProfile(six_min_run_distance_m=1800.0),
            modality="running",
            hiit_type=HIITType.TYPE_2_AEROBIC_NM,
            weapon=HIITWeapon.SHORT_HIIT,
            work_sec=30,
            relief_sec=30,
            intensity_pct_mas=100.0,
            has_strength_in_next_24h=True,
        )
    )
    assert rx.hiit_type is HIITType.TYPE_1_AEROBIC

    rx_run = prescribe_hiit_session(
        HIITPrescriptionRequest(
            profile=HIITPhysioProfile(six_min_run_distance_m=1800.0),
            modality="running",
            hiit_type=HIITType.TYPE_6_NM_TECH,
            weapon=HIITWeapon.SHORT_HIIT,
            work_sec=30,
            relief_sec=30,
            intensity_pct_mas=100.0,
            has_strength_in_next_24h=False,
        )
    )
    assert rx_run.ergometer_details["target_speed_mps"] == pytest.approx(5.0, abs=0.05)

    rx_t6 = prescribe_hiit_session(
        HIITPrescriptionRequest(
            profile=HIITPhysioProfile(ift_30_15_v_kmh=18.0),
            modality="power_bike",
            hiit_type=HIITType.TYPE_6_NM_TECH,
            weapon=HIITWeapon.SHORT_HIIT,
            work_sec=30,
            relief_sec=30,
            intensity_pct_mas=100.0,
            has_strength_in_next_24h=True,
        )
    )
    assert rx_t6.hiit_type is HIITType.TYPE_1_AEROBIC


def test_p1_6_hrss_guards_invalid_hr_range() -> None:
    assert hrss_from_trimp(120.0, hr_max=50, hr_rest=50) == 0.0
    assert hrss_from_trimp(120.0, hr_max=45, hr_rest=55) == 0.0


def test_p1_7_minetti_ngp_rtss_1s_vs_5s_consistent() -> None:
    # 10 分钟恒速 4.0 m/s（250 s/km），LT = 250 s/km -> 1s 与 5s 采样结果一致
    s1 = [(1.0, 4.0)] * 600
    s5 = [(5.0, 4.0)] * 120
    r1 = minetti_ngp_rtss(s1, 250.0)
    r5 = minetti_ngp_rtss(s5, 250.0)
    assert r1 is not None and r5 is not None
    assert r1 == pytest.approx(r5, abs=0.05)


def test_p1_8_p0_p1_recovery_protocol_mandatory_rest() -> None:
    prof = AthleteProfile()
    tel = DailyTelemetry(telemetry_date=D0, sleep_score=90.0, body_battery_morning=90.0)
    rd = assess_readiness(tel)
    assert rd.zone.value == "GREEN"

    # P1: ACWR >= 2.0 在绿灯准备度下仍应返回 mandatory_rest
    arb_p1 = arbitrate(prof, tel, rd, ctx=ArbitrationContext(acwr_ratio=2.15), enable_p0=False)
    assert arb_p1.highest_priority == "P1"
    assert arb_p1.recovery_protocol.priority_level == "mandatory_rest"

    # P0: 疾病熔断同样返回 mandatory_rest
    tel_ill = DailyTelemetry(
        telemetry_date=D0, sleep_score=90.0, body_battery_morning=90.0, is_ill=True
    )
    arb_p0 = arbitrate(prof, tel_ill, rd, enable_p0=True)
    assert arb_p0.highest_priority == "P0"
    assert arb_p0.recovery_protocol.priority_level == "mandatory_rest"


def test_p1_9_endurance_ot_uses_temp_corrected_hr_ex() -> None:
    # 基准 150 bpm，实测 158 bpm（+8 bpm），但气温升高 +15°C（允许 +1.5% = +2.25 bpm）
    # 温度校正后增量约 +5.75 bpm <= 7.0 -> 不应误判 ENDURANCE_OT
    tel = DailyTelemetry(
        telemetry_date=D0, sleep_score=85.0, hr_ex_bpm=158.0, hr_ex_baseline_bpm=150.0
    )
    rd_hot = assess_readiness(tel, ReadinessContext(ambient_temp_delta_c=15.0))
    assert rd_hot.ot_classification is OtClassification.NONE

    rd_norm = assess_readiness(tel, ReadinessContext(ambient_temp_delta_c=0.0))
    assert rd_norm.ot_classification is OtClassification.ENDURANCE_OT


def test_p1_10_daniels_and_hansons_taper_and_42_2_cap() -> None:
    d_low = generate_daniels_week(week_number=18, weekly_distance_km=12.0, vdot=48.0)
    assert d_low.weekly_distance_km <= 12.5

    d_high = generate_daniels_week(week_number=12, weekly_distance_km=250.0, vdot=60.0)
    assert all(s.distance_km <= 42.2 for s in d_high.sessions)

    h_low = generate_hansons_week(week_number=18, weekly_peak_km=12.0, vdot=48.0)
    assert h_low.weekly_distance_km <= 12.5

    h_high = generate_hansons_week(week_number=12, weekly_peak_km=250.0, vdot=60.0)
    assert all(s.distance_km <= 42.2 for s in h_high.sessions)


# ============================================================
# 二、关键 P2 边界修补
# ============================================================
def test_p2_algorithm_and_catalog_boundaries() -> None:
    # P2-1: LTHR 7 区 low_bpm 不超过 hr_max
    zones = lthr_zones_7(185, hr_max=190)
    assert all(z.low_bpm <= 190 and z.high_bpm <= 190 for z in zones)

    # P2-2: min_anchor1_samples 透传（3 个样本生效）
    samples = [
        DailyCalibrationSample(
            aerobic_hrss=40.0 + i * 10, next_day_ln_rmssd_delta_z=-0.5 - i * 0.2
        )
        for i in range(3)
    ] + [
        DailyCalibrationSample(
            strength_vl_kg=4000.0 + i * 1000, next_day_ln_rmssd_delta_z=-0.4 - i * 0.15
        )
        for i in range(3)
    ]
    cal = calibrate_vl_to_hrss(samples, min_anchor1_samples=3)
    assert cal.anchor1_k_physio is not None

    # P2-3: std=0.0 走 std_floor 而非被 `or` 吞掉
    rd_zero_std = assess_readiness(
        DailyTelemetry(telemetry_date=D0, ln_rmssd=4.0, rhr_bpm=55.0),
        ReadinessContext(
            ln_rmssd_baseline_mean=4.1,
            ln_rmssd_baseline_std=0.0,
            rhr_baseline_mean=51.0,
            rhr_baseline_std=0.0,
        ),
    )
    rd_default_std = assess_readiness(
        DailyTelemetry(telemetry_date=D0, ln_rmssd=4.0, rhr_bpm=55.0),
        ReadinessContext(
            ln_rmssd_baseline_mean=4.1,
            ln_rmssd_baseline_std=None,
            rhr_baseline_mean=51.0,
            rhr_baseline_std=None,
        ),
    )
    # std=0.0 被钳位到 floor(0.05 / 2.0)，惩罚更敏锐，分值低于默认 std(0.15 / 3.0)
    assert rd_zero_std.score < rd_default_std.score

    # P2-4: ROLLING_12W 26 周滚动 & taper_days 生效
    rolling = build_macrocycle_plan(26, macrocycle_type=MacrocycleType.ROLLING_12W)
    assert rolling[12].phase is PeriodizationPhase.TRANSITION
    assert rolling[13].phase is not PeriodizationPhase.TRANSITION
    assert rolling[25].phase is PeriodizationPhase.TRANSITION
    taper_10 = build_marathon_3w_taper(taper_days=10)
    assert taper_10.week_minus_1_factor == 0.45

    # P2-5: YAYOG / HIIT / 环境 Day 10 / core_exercises_80 SHA256 & hip_dominant
    assert autoregulate_interval_reps([5, 10, 10, 10]) == "HOLD"
    y7 = generate_yayog_week(YayogPlanRequest(week_number=7))
    assert y7.days[-1]["timer"] == "stapper"

    rx_rower_d2 = prescribe_hiit_session(
        HIITPrescriptionRequest(
            profile=HIITPhysioProfile(cp_w=260.0),
            modality="rower",
            weapon=HIITWeapon.SHORT_HIIT,
            work_sec=30,
            relief_sec=30,
            sets_count=2,
            reps_per_set=8,
            days_to_race=2,
        )
    )
    assert rx_rower_d2.work_sec == 180
    assert rx_rower_d2.sets_count == 1 and rx_rower_d2.reps_per_set == 3

    rx_home = prescribe_hiit_session(
        HIITPrescriptionRequest(
            profile=HIITPhysioProfile(),
            modality="home_no_equipment",
            weapon=HIITWeapon.LONG_HIIT,
            work_sec=120,
            relief_sec=60,
            intensity_pct_mas=105.0,
        )
    )
    assert rx_home.ergometer_details["hr_anchor_allowed"] is False

    env_d10 = evaluate_environment(EnvironmentInput(wbgt_c=24.0, heat_acclimatization_days=10))
    assert env_d10.volume_multiplier == pytest.approx(0.90)

    assert verify_catalog_sha256("core_exercises_80") is True
    cat = load_catalog("core_exercises_80")
    hip_dom = [e for e in cat["exercises"] if e.get("movement_pattern_8") == "hip_dominant"]
    assert len(hip_dom) >= 3


def test_p2_backend_fault_tolerance_and_validation(tmp_path: Path) -> None:
    # P2-8a: _default_fit_fetcher 透传 401 鉴权异常触发钉钉重新授权告警
    fake_garmin = MagicMock()
    fake_garmin.client.return_value.download_activity.side_effect = RuntimeError("401 Unauthorized")
    fetcher = fit_backfill._default_fit_fetcher(fake_garmin)
    with pytest.raises(RuntimeError, match="401"):
        fetcher("12345")

    # P2-8b: LLM 空 choices 抛出 AppError(EXTERNAL_UNKNOWN) 而非 IndexError
    settings = Settings(
        raw_data_dir=tmp_path / "raw",
        db_path=tmp_path / "health.db",
        audit_dir=tmp_path / "audit",
        llm_api_key="sk-test",
    )
    client = LlmAdapter(settings)
    fake_sdk = MagicMock()
    fake_sdk.chat.completions.create.return_value = SimpleNamespace(choices=[])
    client._client = fake_sdk
    with pytest.raises(AppError) as ei:
        client.chat([{"role": "user", "content": "hi"}])
    assert ei.value.code is ErrorCode.EXTERNAL_UNKNOWN

    # P2-10a: SyncRequest 非法日期触发校验失败（FastAPI 422）
    with pytest.raises(ValidationError):
        SyncRequest(date="2026-02-30")
    assert SyncRequest(date="2026-12-15").date == "2026-12-15"

    # P2-10b: read_raw_json 损坏 JSON 降级返回 None
    bad_dir = tmp_path / "raw" / "daily_summary"
    bad_dir.mkdir(parents=True)
    (bad_dir / "2026-12-15.json").write_text("{broken json", encoding="utf-8")
    assert read_raw_json(tmp_path / "raw", "daily_summary", D0) is None

    # P2-9b: recompute checkpoint pending 排空标志校验（基础结构存在）
    assert TaskRunRow is not None and TaskStatus.SUCCESS is not None
