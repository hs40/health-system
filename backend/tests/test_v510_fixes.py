"""v5.0.10 P1/P2 回归验收单测（12+ 条确定性用例）。"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.db.models import TrainingLoadRow
from app.db.session import get_session
from app.domain.adjustment import judge_day
from app.domain.daily_adjustment import CoachDecision, CoachRuleInput, CoachRuleVerdict
from app.domain.load import hr_zones
from app.domain.load.types import StandardScore
from app.domain.strategy_validator import _check_types_and_range
from app.main import app
from app.orchestrator import recompute_cli
from app.schemas.enums import PriorityLevel
from app.services import benchmark_auto_service, plan12w_signals
from app.services.daily_coach_service import _merge_sse_bridge_verdict
from app.services.reports.goal_progress import _flexibility_activity_count
from app.services.sse_bridge import HostBridgeDecision
from sse.arbitration import ArbitrationContext, arbitrate
from sse.readiness import assess_readiness, detect_data_tier
from sse.schemas import (
    ArbitrationResult,
    AthleteProfile,
    DailyTelemetry,
    DataTier,
    EnvironmentAdjustment,
    ReadinessState,
    ReadinessZone,
    SportModality,
)
from sse_specialized.strength.schemas import SPSTBiomechRequest
from sse_specialized.strength.spst_biomechanics import evaluate_spst_vbt


def test_p1_01_plan12w_signals_reads_nested_by_sport_items(db_session: Session) -> None:
    """P1-1: TrainingLoadRow.by_sport 嵌套 items 结构能被识别并产出 EF 衰退与解耦信号。"""
    as_of = dt.date(2026, 12, 20)
    rows = [
        # 前半窗口（14-27 天前）EF = 1.50
        TrainingLoadRow(
            date=as_of - dt.timedelta(days=20),
            combined=50.0,
            by_sport={"items": {"running": 50.0}, "not_computable": [], "unverified_sports": {}},
            aerobic_efficiency=1.50,
            decoupling_pct=3.0,
        ),
        TrainingLoadRow(
            date=as_of - dt.timedelta(days=17),
            combined=52.0,
            by_sport={"items": {"running": 52.0}, "not_computable": [], "unverified_sports": {}},
            aerobic_efficiency=1.50,
            decoupling_pct=3.2,
        ),
        # 近 14 天 EF 明显衰退（1.30 < 1.50 * 0.95 = 1.425），解耦 7.2%
        TrainingLoadRow(
            date=as_of - dt.timedelta(days=6),
            combined=48.0,
            by_sport={"items": {"running": 48.0}, "not_computable": [], "unverified_sports": {}},
            aerobic_efficiency=1.30,
            decoupling_pct=7.0,
        ),
        TrainingLoadRow(
            date=as_of - dt.timedelta(days=2),
            combined=46.0,
            by_sport={"items": {"running": 46.0}, "not_computable": [], "unverified_sports": {}},
            aerobic_efficiency=1.30,
            decoupling_pct=7.4,
        ),
    ]
    for r in rows:
        db_session.add(r)
    db_session.commit()

    dec_pct, ef_declining = plan12w_signals._outdoor_ef_and_decoupling(db_session, as_of)
    assert dec_pct == pytest.approx(7.2, abs=0.01)
    assert ef_declining is True


def test_p1_02_goal_progress_flexibility_reads_nested_items() -> None:
    """P1-2: _flexibility_activity_count 读取嵌套 by_sport['items'] 正确返回 1.0。"""
    row = TrainingLoadRow(
        date=dt.date(2026, 12, 20),
        combined=15.0,
        by_sport={"items": {"yoga": 30.0}, "not_computable": [], "unverified_sports": {}},
    )
    assert _flexibility_activity_count(row) == 1.0


@pytest.mark.parametrize("host_prio", [PriorityLevel.PROGRESS, PriorityLevel.MAINTAIN])
def test_p1_03_daily_coach_night_shift_downgrade_keeps_z2(host_prio: PriorityLevel) -> None:
    """P1-3: 夜班次日降级时 decision == DOWNGRADE 且 max_hr_zone 维持 Z2，禁止抬高至 Z4。"""
    verdict = CoachRuleVerdict(
        decision=CoachDecision.DOWNGRADE,
        readiness_score=70,
        readiness_grade="good",
        max_hr_zone="Z2",
        min_duration_min=20,
        max_duration_min=45,
        allowed_sports=("running", "mobility"),
        strength_forbidden=True,
        strength_forbidden_reason="夜班次日禁止力量",
        reasons=["夜班次日降级"],
        evidence={},
    )
    inp = CoachRuleInput(
        on_date=dt.date(2026, 12, 20),
        is_night_shift_yesterday=True,
    )
    bridge = HostBridgeDecision(
        readiness=ReadinessState(
            score=82.0,
            zone=ReadinessZone.GREEN,
            data_tier=DataTier.TIER_1_WEARABLE,
            available_dimensions=("sleep_score",),
            volume_multiplier=1.0,
            intensity_cap="normal",
        ),
        environment=EnvironmentAdjustment(),
        arbitration=ArbitrationResult(highest_priority="P4", volume_multiplier=1.0),
        aerobic_acwr=1.0,
        strength_acwr=None,
        force_indoor=False,
        strength_forbidden=True,
        max_duration_min=None,
        ln_rmssd=None,
        ln_rmssd_rr_ratio=None,
        ln_rmssd_rr_ratio_baseline_mean=None,
        in_activity_env={},
        policy_notes=["下夜班次日护栏：禁止安排力量训练与高强度课"],
        host_priority=host_prio,
        progress_eligible=(host_prio is PriorityLevel.PROGRESS),
    )

    merged = _merge_sse_bridge_verdict(verdict, inp, bridge)
    assert merged.decision is CoachDecision.DOWNGRADE
    assert merged.max_hr_zone == "Z2"


def test_p1_04_adjustment_duration_met_uses_matching_sport_and_weighted_hr() -> None:
    """P1-4: 计划跑步 40m、实际跑步 5m + 拉伸 35m 时，actual_min==5.0 且 duration_met 为 False。"""
    day = dt.date(2026, 12, 20)
    j = judge_day(
        day,
        planned_sport="running",
        planned_min=40.0,
        target_zone="Z2",
        activities=[
            {"sport": "running", "minutes": 5.0, "average_hr": 135},
            {"sport": "mobility", "minutes": 35.0, "average_hr": 95},
        ],
    )
    assert j.actual_min == 5.0
    assert j.duration_met is False

    # 多段匹配运动心率按时长加权（50m@135 + 2m@180 -> ~136.7 bpm -> Z2）
    j_multi = judge_day(
        day,
        planned_sport="running",
        planned_min=50.0,
        target_zone="Z2",
        activities=[
            {"sport": "running", "minutes": 50.0, "average_hr": 135},
            {"sport": "running", "minutes": 2.0, "average_hr": 180},
        ],
    )
    assert j_multi.duration_met is True
    assert j_multi.actual_zone == "Z2"


def test_p1_05_spst_biomechanics_no_fake_100pct_asymmetry_on_single_limb() -> None:
    """P1-5: 仅传单侧下肢指标 + hq_ratio_pct 时，asym_pct 为 None 且不触发伪造 100% 不对称告警。"""
    req = SPSTBiomechRequest(
        force_at_200ms_n=1200.0,
        peak_force_n=2500.0,
        time_to_peak_ms=350.0,
        force_0_50ms_n=400.0,
        max_rfd_n_per_s=8000.0,
        body_mass_kg=72.0,
        left_limb_metric=500.0,
        right_limb_metric=None,
        hq_ratio_pct=55.0,
    )
    rep = evaluate_spst_vbt(req)
    assert rep.limb_asymmetry_pct is None
    assert "ASYMMETRY_HIGH_RISK" not in rep.alert_codes
    assert "ASYMMETRY_WARNING" not in rep.alert_codes
    assert "HQ_RATIO_IMBALANCE_LT_60" in rep.alert_codes


def test_p1_06_hr_zones_to_dict_uses_actual_max_and_rest_hr() -> None:
    """P1-6: hr_zones.summarize(hrs, max_hr=192, rest_hr=48).to_dict() 返回实际参数值。"""
    stats = hr_zones.summarize([140, 145, 150], max_hr=192, rest_hr=48)
    d = stats.to_dict()
    assert d["max_hr"] == 192
    assert d["rest_hr"] == 48


def test_p1_07_recompute_cli_empty_table_looks_back_days(monkeypatch: pytest.MonkeyPatch) -> None:
    """P1-7: recompute_cli 默认 --days 7 且空表时，回溯起点为 today - 7d 而非 today。"""
    fake_today = dt.date(2026, 12, 20)
    captured: dict[str, dt.date] = {}

    class _DummySession:
        def __enter__(self) -> _DummySession:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    def _fake_request(_session: object, start: dt.date) -> dict:
        captured["start"] = start
        return {"from": start.isoformat(), "to": fake_today.isoformat(), "days": 8, "status": "ok"}

    monkeypatch.setattr(recompute_cli, "local_today", lambda _s: fake_today)
    monkeypatch.setattr(recompute_cli, "Session", lambda _e: _DummySession())
    monkeypatch.setattr(recompute_cli, "_latest_load_date", lambda _s: None)
    monkeypatch.setattr(recompute_cli.recompute_service, "request", _fake_request)

    rc = recompute_cli.main(["--days", "7"])
    assert rc == 0
    assert captured["start"] == fake_today - dt.timedelta(days=7)


def test_p1_08_pull_garmin_fit_load_local_fit_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1-8: load_local_fit_ids 正确提取 12345678_ACTIVITY.fit 为 '12345678'。"""
    import scripts.pull_garmin_fit as pull_fit

    fit_dir = tmp_path / "fits"
    fit_dir.mkdir()
    (fit_dir / "12345678_ACTIVITY.fit").write_bytes(b"")
    (fit_dir / "87654321.fit").write_bytes(b"")

    monkeypatch.setattr(pull_fit, "FIT_DIR", fit_dir)
    ids = pull_fit.load_local_fit_ids()
    assert ids == {"12345678", "87654321"}


def test_p2_09_arbitration_preserves_env_advisories_without_volume_cut() -> None:
    """P2-A1: 仅含 env.advisories=['TEMP_HIGH_ADVISORY'] 且 volume_multiplier=1.0 时保留提醒。"""
    prof = AthleteProfile()
    tel = DailyTelemetry(telemetry_date=dt.date(2026, 12, 20), sleep_score=85.0)
    rd = assess_readiness(tel)
    env = EnvironmentAdjustment(
        volume_multiplier=1.0,
        force_indoor_cardio=False,
        warm_up_extension_min=0,
        advisories=["TEMP_HIGH_ADVISORY"],
    )
    arb = arbitrate(
        prof, tel, rd, env_adj=env, ctx=ArbitrationContext(planned_modality=SportModality.RUNNING)
    )
    assert "TEMP_HIGH_ADVISORY" in arb.arbitration_notes


def test_p2_10_readiness_detect_data_tier_accepts_sleep_hours() -> None:
    """P2-A3: 仅传 sleep_hours=6.5 时返回 TIER_1_WEARABLE 而非 TIER_0_SUBJECTIVE_ONLY。"""
    tel = DailyTelemetry(telemetry_date=dt.date(2026, 12, 20), sleep_hours=6.5)
    assert detect_data_tier(tel) is DataTier.TIER_1_WEARABLE


def test_p2_11_data_series_validates_date_order_and_span(db_session: Session) -> None:
    """P2-A8: GET /api/data/series 对 from > to 或跨度 > 120 天返回校验错误。"""
    app.dependency_overrides[get_session] = lambda: db_session
    try:
        client = TestClient(app)
        r_order = client.get(
            "/api/data/series?metric=restingHeartRate&from=2026-12-31&to=2026-01-01"
        )
        assert r_order.status_code in (400, 422)

        r_span = client.get(
            "/api/data/series?metric=restingHeartRate&from=2026-01-01&to=2026-12-31"
        )
        assert r_span.status_code in (400, 422)
    finally:
        app.dependency_overrides.pop(get_session, None)


def test_p2_12_benchmark_auto_service_invalid_tz_falls_back() -> None:
    """P2-B10: activity_date_of 传入非法时区名安全回退 Asia/Shanghai 不抛 ZoneInfoNotFoundError。"""
    fallback = dt.date(2026, 12, 19)
    act = {"startTimeGMT": "2026-12-20T01:00:00Z"}
    got = benchmark_auto_service.activity_date_of(act, fallback, tz_name="Invalid/Zone")
    assert got == dt.date(2026, 12, 20)


def test_p2_extra_display_zero_and_bool_validator() -> None:
    """P2 补充: score<=0 时 StandardScore.display==0；strategy_validator 拒绝 bool 冒充数值。"""
    s0 = StandardScore(activity_id="1", sport="strength", raw=0.0, score=0.0, reference_load=100.0)
    assert s0.display == 0
    res = _check_types_and_range({"endurance_ratio": True})
    assert res.passed is False
