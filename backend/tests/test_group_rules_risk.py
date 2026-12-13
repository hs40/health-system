"""风险引擎、数据三态、四级优先级、规则注册表、阈值外置与业务规则回归测试。"""

from __future__ import annotations

import datetime as dt
import inspect
import json
from pathlib import Path

import pytest
from sqlmodel import Session

from app.adapters.garmin import GarminAdapter
from app.config import Settings
from app.db.models import DailyReportRow, TrainingSessionRow, WeeklyPlanRow
from app.domain import risk as rk_mod
from app.domain import rule_registry as rr
from app.domain.calibration import build_candidate_rules
from app.domain.daily_adjustment import CoachDecision, CoachRuleInput, evaluate_daily_adjustment
from app.domain.priority import DataStateInput, judge_data_state, judge_priority
from app.domain.quality import grade, may_generate_plan
from app.domain.sleep import NIGHT_SHIFT_DEADLINE_HOUR, SLEEP_NONE, should_defer
from app.orchestrator.calibration_cli import main as cli_main
from app.schemas.api import WeeklyPlan
from app.schemas.domain import (
    DailyReport,
    DataConflict,
    DataQualityReport,
    RiskAssessment,
    TrainingSession,
    WeekPlanDay,
)
from app.schemas.enums import (
    ConflictResolution,
    ConflictSeverity,
    DataState,
    PriorityLevel,
    QualityGrade,
    QualityLevel,
    SessionStatus,
    Sport,
)
from app.services.calibration_service import calibrate
from app.services.coach_service import _report_payload, build_today_plan
from app.services.plan_service import upload_session
from app.services.report_service import generate_daily
from tests.conftest import make_settings, mem_session

D, D_V4 = dt.date(2026, 10, 22), dt.date(2026, 12, 6)
SETTINGS = Settings(_env_file=None)  # type: ignore[call-arg]
_DS_BASE: dict[str, object] = dict(
    on_date=D, acwr_ratio=1.05, acwr_stale=False, hrv_status="BALANCED",
    hrv_last_night_avg=70.0, hrv_baseline=70.0, rhr_today=51, rhr_baseline=51.0,
    sleep_score=78, body_battery_morning=82, hrv_balanced_streak=3)
_RK_BASE: dict[str, object] = dict(
    on_date=D, acwr_ratio=1.0, hrv_status="BALANCED", hrv_last_night_avg=60.0,
    hrv_baseline=60.0, hrv_balanced_streak=3, resting_heart_rate=50, rhr_baseline=50.0,
    sleep_score=80, body_battery_morning=80)
_V4_BASE: dict[str, object] = {
    **_RK_BASE, "on_date": D_V4, "hrv_last_night_avg": 62.0, "hrv_baseline_std": 5.0,
    "hrv_baseline_mature": True, "resting_heart_rate": 51, "rhr_baseline": 52.0,
    "rhr_baseline_mature": True, "sleep_score": 85, "sleep_hours": 7.8, "body_battery_morning": 85,
}
_C_BASE: dict[str, object] = dict(
    on_date=D_V4, sleep_hours=7.8, sleep_score=85, hrv_status="BALANCED", body_battery_morning=85)


def _ds(**over: object) -> DataStateInput:
    return DataStateInput(**{**_DS_BASE, **over})  # type: ignore[arg-type]


def _judge(**over: object):
    inp = _ds(**over)
    st, miss = judge_data_state(inp)
    return judge_priority(inp, st), st, miss


def _rk(**over: object) -> rk_mod.RiskInput:
    return rk_mod.RiskInput(**{**_RK_BASE, **over})  # type: ignore[arg-type]


def _v4(**over: object) -> rk_mod.RiskInput:
    return rk_mod.RiskInput(**{**_V4_BASE, **over})  # type: ignore[arg-type]


def _coach(**over: object):
    inp = CoachRuleInput(**{**_C_BASE, **over})  # type: ignore[arg-type]
    return evaluate_daily_adjustment(inp)


def _persist_report(sess: Session, prio: PriorityLevel, rules: list[str],
    g: QualityGrade = QualityGrade.OK, missing: list[str] | None = None) -> None:
    m = list(missing or [])
    rep = DailyReport(date=D, version=1,
        quality=DataQualityReport(date=D, level=QualityLevel.ADJUSTMENT, missing=m, grade=g),
        risk=RiskAssessment(
            date=D, priority=prio, data_state=DataState.FULL, triggered_rules=rules,
            evidence={}, missing_inputs=m, rule_version=rr.RULE_VERSION,
            decided_at=dt.datetime.now(),
        ))
    sess.add(DailyReportRow(date=D, payload=rep.model_dump(mode="json"), version=1))
    sess.commit()


def _seed_week(sess: Session, day: dt.date = D) -> None:
    ws = day - dt.timedelta(days=day.weekday())
    ts = TrainingSession(id=f"wp-{day.isoformat()}", date=day, sport=Sport.RUNNING, name="轻松跑",
        target_hr_zone="Z2", duration_min=40, status=SessionStatus.CONFIRMED)
    days = [WeekPlanDay(date=ws + dt.timedelta(days=i), weekday=i,
            session=ts if ws + dt.timedelta(days=i) == day else None,
        )
        for i in range(7)]
    wp = WeeklyPlan(week_start=ws, status="confirmed", days=days)
    row = WeeklyPlanRow(
        week_start=ws, payload=wp.model_dump(mode="json"), status="confirmed", version=1)
    sess.add(row)
    sess.commit()


@pytest.mark.parametrize(("over", "exp_state", "exp_miss"), [({}, DataState.FULL, set()),
        ({"sleep_score": 0, "body_battery_morning": 0}, DataState.FULL, set()),
        ({"acwr_stale": True}, DataState.FULL, set()),
        ({"rhr_today": None}, DataState.FULL, {"rhr"}),
        ({"hrv_status": None}, DataState.LOAD_ONLY, {"hrv_status"}),
        ({"hrv_status": "NONE"}, DataState.LOAD_ONLY, {"hrv_status"}),
        ({"sleep_score": None}, DataState.LOAD_ONLY, {"sleep_score"}),
        ({"body_battery_morning": None}, DataState.LOAD_ONLY, {"body_battery_morning"}), (
            {"hrv_status": None, "sleep_score": None},
            DataState.LOAD_ONLY, {"hrv_status", "sleep_score"}),
        ({"acwr_ratio": None}, DataState.FALLBACK, {"acwr_ratio"}), (
            {"acwr_ratio": None, "hrv_status": None},
            DataState.FALLBACK, {"acwr_ratio", "hrv_status"})])
def test_data_state_gate(over: dict, exp_state: DataState, exp_miss: set[str]) -> None:
    st, miss = judge_data_state(_ds(**over))
    assert st is exp_state and exp_miss.issubset(set(miss)) if exp_miss else miss == []


F, LO, FB = DataState.FULL, DataState.LOAD_ONLY, DataState.FALLBACK
R, RD = PriorityLevel.REST, PriorityLevel.REDUCE
P, M = PriorityLevel.PROGRESS, PriorityLevel.MAINTAIN
_BLK_BOTH = {"blocks_generate": True, "blocks_upload": True}
_FLOOR_BOTH = {
    "volume_halved": True, "intensity_reduced": True, "floored_at_recovery_template": True}


@pytest.mark.parametrize(("over", "st", "prio", "hit", "no_hit", "flags"),
    [({"acwr_ratio": 1.52, "hrv_status": "UNBALANCED"}, F, R, ["P1-LOAD-HRV"], [], _BLK_BOTH),
        ({"acwr_ratio": 1.52, "hrv_status": "BALANCED"}, F, RD, [], ["P1-LOAD-HRV"],
            {"volume_halved": True}),
        ({"acwr_ratio": 1.6, "hrv_status": "LOW"}, F, R, [], [], {}),
        ({"sleep_score": 45, "body_battery_morning": 35}, F, R, ["P1-SLEEP-BATTERY"], [], {}),
        ({"sleep_score": 45, "body_battery_morning": 60}, F, R, ["P1-SLEEP-CRITICAL"], [], {}),
        ({"sleep_score": 0, "body_battery_morning": 0}, F, R, [], [], {}), (
            {"acwr_ratio": 1.38}, F, RD, [], [], {
                "volume_halved": True, "intensity_reduced": False,
                "floored_at_recovery_template": False}), (
            {"hrv_last_night_avg": 63.0, "hrv_baseline": 70.0}, F, RD, [], [],
            {"intensity_reduced": True, "volume_halved": False}),
        ({"sleep_score": 55}, F, RD, [], [], {"intensity_reduced": True}), (
            {"rhr_today": 54, "rhr_baseline": 51.0}, F, RD, ["P2-RHR"], [],
            {"intensity_reduced": True}),
        ({"acwr_ratio": 1.38, "hrv_last_night_avg": 60.0, "hrv_baseline": 70.0}, F, RD, [], [],
            _FLOOR_BOTH), ({"acwr_ratio": 1.4, "sleep_score": 50}, F, RD, [], [], _FLOOR_BOTH), (
            {"acwr_ratio": 0.95, "sleep_score": 80, "body_battery_morning": 85, "rhr_today": 50},
            F, P, [], [], {"progress_duration_pct": (5, 10)}),
        ({"acwr_ratio": 0.95, "sleep_score": 82, "rhr_today": 52, "rhr_baseline": 51.0},
            F, P, [], [], {}), ({"acwr_ratio": 1.15, "hrv_balanced_streak": 1}, F, M, [], [], {}),
        ({"hrv_status": None, "sleep_score": 40, "body_battery_morning": 30}, LO, R, [], [], {}),
        ({"sleep_score": None, "acwr_ratio": 1.7, "hrv_status": "LOW"}, LO, R, [], [], {}), (
            {"acwr_ratio": None, "sleep_score": 30, "body_battery_morning": 20},
            FB, R, ["P1-SLEEP-BATTERY"], ["P1-LOAD-HRV"], _BLK_BOTH),
        ({"acwr_ratio": None, "sleep_score": 85, "body_battery_morning": 80},
            FB, M, [], [], {"blocks_generate": False}),
        ({"acwr_ratio": None, "sleep_score": 55, "body_battery_morning": 65},
            FB, RD, ["P2-SLEEP"], [],
            {"blocks_upload": True, "volume_halved": False, "intensity_reduced": True}),
        ({"acwr_ratio": 1.5, "hrv_status": "UNBALANCED"}, F, RD, ["P2-LOAD"], ["P1-LOAD-HRV"], {}),
        ({"acwr_ratio": 1.3}, F, RD, ["P2-LOAD"], [], {"volume_halved": True})])
def test_priority_rules_matrix(over, st, prio, hit, no_hit, flags) -> None:
    res, state, _ = _judge(**over)
    assert state is st and res.priority is prio and all(r in res.triggered_rules for r in hit)
    assert all(r not in res.triggered_rules for r in no_hit)
    assert all(getattr(res, k) == v for k, v in flags.items())


@pytest.mark.parametrize("over", [{"acwr_ratio": 0.95, "hrv_balanced_streak": 2},
        {"acwr_ratio": 1.25}, {"acwr_ratio": 0.95, "sleep_score": 70},
        {"acwr_ratio": 0.95, "body_battery_morning": 70},
        {"acwr_ratio": 0.95, "rhr_today": 53, "rhr_baseline": 51.0},
        {"hrv_status": None, "sleep_score": 90, "body_battery_morning": 95}])
def test_progress_gate_blocks(over: dict) -> None:
    assert _judge(**over)[0].priority is not P


def test_priority_boundaries_stale_and_registry_pct() -> None:
    assert _judge(sleep_score=50, body_battery_morning=39)[0].priority is not R
    assert _judge(sleep_score=52, body_battery_morning=40)[0].priority is not R
    assert "P2-HRV" not in _judge(hrv_last_night_avg=65.0, hrv_baseline=70.0)[0].triggered_rules
    assert _judge(acwr_ratio=None)[0].triggered_rules == []
    src_d = dt.date(2026, 10, 19)
    stale = _judge(
        acwr_ratio=1.7, acwr_stale=True, acwr_source_date=src_d, hrv_status="UNBALANCED")[0]
    assert stale.priority is R and stale.acwr_stale and stale.acwr_source_date == src_d
    prog = _judge()[0]
    assert prog.priority is P and prog.progress_duration_pct == rr.PROGRESS_DURATION_PCT
    assert prog.progress_strength_pct == rr.PROGRESS_STRENGTH_PCT
    assert prog.progress_strength_reps == rr.PROGRESS_STRENGTH_REPS


def test_risk_evaluate_assembly_blocking_and_reasons() -> None:
    ev = rk_mod.evaluate
    a = ev(_rk())
    assert a.priority is P and a.data_state is F and a.missing_inputs == []
    assert a.rule_version == rr.RULE_VERSION and not rk_mod.blocks_generate(a)
    assert not rk_mod.blocks_upload(a)
    assert list(a.progress_duration_pct) == list(rr.PROGRESS_DURATION_PCT)
    assert list(a.progress_strength_pct) == list(rr.PROGRESS_STRENGTH_PCT)
    assert list(a.progress_strength_reps) == list(rr.PROGRESS_STRENGTH_REPS)
    inp_p1 = _rk(acwr_ratio=1.6, hrv_status="LOW")
    p1, p1_b = ev(inp_p1), ev(inp_p1)
    assert (p1.priority, p1.data_state, p1.triggered_rules) == (
        p1_b.priority, p1_b.data_state, p1_b.triggered_rules)
    assert p1.priority is R and p1.triggered_rules == ["P1-LOAD-HRV"]
    assert rk_mod.blocks_generate(p1) and rk_mod.blocks_plan(p1)
    assert rk_mod.blocks_upload(p1) and rk_mod.allows_recovery_day(p1)
    assert any("负荷过高" in r for r in p1.evidence["reasons"])
    assert any("ACWR 1.60" in r and "1.5" in r for r in p1.reasons)
    assert p1.evidence["reasons"] == p1.reasons
    p2l = ev(_rk(acwr_ratio=1.35))
    assert p2l.priority is RD and not rk_mod.blocks_generate(p2l) and not rk_mod.blocks_plan(p2l)
    assert rk_mod.blocks_upload(p2l) and not rk_mod.allows_recovery_day(p2l)
    assert p2l.volume_halved and not p2l.intensity_reduced
    p2r = ev(_rk(sleep_score=55))
    assert p2r.priority is RD and not p2r.volume_halved and p2r.intensity_reduced
    assert any("睡眠" in r and "55" in r for r in p2r.reasons)
    p2s = ev(_rk(acwr_ratio=1.35, sleep_score=55))
    assert p2s.volume_halved and p2s.intensity_reduced and p2s.floored_at_recovery_template
    p4 = ev(_rk(acwr_ratio=1.15, hrv_balanced_streak=1))
    assert p4.priority is M and not rk_mod.blocks_generate(p4) and not rk_mod.blocks_upload(p4)
    b0 = ev(_rk(hrv_status=None))
    assert b0.data_state is LO and "hrv_status" in b0.missing_inputs and b0.priority is not P
    b1 = ev(_rk(hrv_status=None, sleep_score=40, body_battery_morning=30))
    assert b1.data_state is LO and b1.priority is R and rk_mod.blocks_generate(b1)
    c1 = ev(_rk(acwr_ratio=None, sleep_score=40, body_battery_morning=30))
    assert c1.data_state is FB and "acwr_ratio" in c1.missing_inputs and c1.priority is R
    assert rk_mod.blocks_generate(c1) and rk_mod.blocks_upload(c1)
    st = ev(_rk(
        acwr_ratio=1.6, acwr_stale=True, acwr_source_date=dt.date(2026, 10, 12), hrv_status="LOW"
    ))
    assert st.priority is R and st.evidence["acwr_stale"]
    assert st.evidence["acwr_source_date"] == "2026-10-12"
    abn = ev(_rk(resting_heart_rate=200, rhr_baseline=50.0))
    assert abn.data_state is F and "rhr" not in abn.missing_inputs
    assert abn.priority is R and "P1-RHR-CRITICAL" in abn.triggered_rules


def test_rule_registry_structure_execution_and_reachability() -> None:
    assert {s.priority for s in rr.RULES.values()} == {"P1", "P2", "P3", "P4"}
    assert {s.version for s in rr.RULES.values()} == {rr.RULE_VERSION}
    assert not any(rid.startswith("R-") for rid in rr.RULES)
    for rid, s in rr.active_rules().items():
        assert s.rule_id == rid and s.priority in {"P1", "P2", "P3", "P4"} and s.title
        assert isinstance(s.basis, rr.Basis) and s.basis_note and s.trigger and s.action
        assert s.version == rr.RULE_VERSION
    for rid in ("P1-LOAD-HRV", "P1-SLEEP-BATTERY", "P2-SLEEP", "P3-PROGRESS"):
        spec = rr.get_rule(rid)
        assert spec.basis != rr.Basis.MEDICAL and "候选值" in spec.basis_note
    assert rr.get_rule("P1-LOAD-HRV").thresholds["acwr_high"] == rr.ACWR_HIGH
    assert rr.get_rule("P2-LOAD").thresholds["acwr_elevated"] == rr.ACWR_ELEVATED
    assert rr.get_rule("P2-SLEEP").thresholds["sleep_low"] == rr.SLEEP_SCORE_LOW
    assert rr.get_rule("P1-SLEEP-BATTERY").thresholds["battery_critical"] == rr.BATTERY_CRITICAL
    assert rr.get_rule("P3-PROGRESS").thresholds["rhr_tolerance_bpm"] == rr.RHR_FLAT_TOLERANCE_BPM
    assert all(s.hard_block_generate and s.hard_block_upload for s in rr.rules_for_priority("P1"))
    p2_rules = rr.rules_for_priority("P2")
    assert all((not s.hard_block_generate) and s.hard_block_upload for s in p2_rules)
    for p_id in ("P3", "P4"):
        p_rules = rr.rules_for_priority(p_id)
        assert all((not s.hard_block_generate) and (not s.hard_block_upload) for s in p_rules)
    assert rr.get_rule("P2-LOAD").adjust_volume and not rr.get_rule("P2-LOAD").adjust_intensity
    for rid in ("P2-HRV", "P2-SLEEP", "P2-RHR"):
        assert rr.get_rule(rid).adjust_intensity and not rr.get_rule(rid).adjust_volume
    reach = {"P1-LOAD-HRV": dict(acwr_ratio=1.6, hrv_status="LOW"),
        "P1-SLEEP-BATTERY": dict(sleep_score=40, body_battery_morning=30),
        "P2-LOAD": dict(acwr_ratio=1.35), "P2-HRV": dict(hrv_last_night_avg=50.0),
        "P2-SLEEP": dict(sleep_score=55), "P2-RHR": dict(resting_heart_rate=56, rhr_baseline=52.0),
        "P3-PROGRESS": {}}
    for rid, ov in reach.items():
        inp = _rk(**{"resting_heart_rate": 52, "rhr_baseline": 52.0, **ov})
        assert rid in rk_mod.evaluate(inp).triggered_rules
    p4 = rk_mod.evaluate(_rk(
        acwr_ratio=1.15, hrv_balanced_streak=1, resting_heart_rate=52, rhr_baseline=52.0))
    assert p4.priority is M and p4.triggered_rules == []
    spec = rr.RULES["P2-LOAD"]
    old_t = spec.thresholds["acwr_elevated"]
    assert _judge(acwr_ratio=1.35)[0].priority is RD
    spec.thresholds["acwr_elevated"] = 1.5
    try:
        assert _judge(acwr_ratio=1.35)[0].priority is M
    finally:
        spec.thresholds["acwr_elevated"] = old_t
    assert _judge(acwr_ratio=1.4)[0].blocks_upload is True
    object.__setattr__(spec, "hard_block_upload", False)
    try:
        r = _judge(acwr_ratio=1.4)[0]
        assert r.priority is RD and r.blocks_upload is False
    finally:
        object.__setattr__(spec, "hard_block_upload", True)


@pytest.mark.parametrize(("rid", "key", "field", "op", "over"),
    [("P2-LOAD", "acwr_elevated", "acwr_ratio", "ge", {}),
        ("P2-SLEEP", "sleep_low", "sleep_score", "lt", {}),
        ("P1-SLEEP-BATTERY", "sleep_critical", "sleep_score", "lt", {"body_battery_morning": 30}),
        ("P1-SLEEP-BATTERY", "battery_critical", "body_battery_morning", "lt", {"sleep_score": 30}),
    ])
def test_documented_threshold_flip_point(rid, key, field, op, over) -> None:
    t = rr.RULES[rid].thresholds[key]
    below, at = _judge(**{field: t - 0.01}, **over)[0], _judge(**{field: t}, **over)[0]
    if op == "ge":
        assert rid not in below.triggered_rules and rid in at.triggered_rules
    else:
        assert rid in below.triggered_rules and rid not in at.triggered_rules


class TestRuleThresholdOverlay:
    @pytest.fixture(autouse=True)
    def _reset_cache(self):
        rr.reset_threshold_overlay_cache()
        yield
        rr.reset_threshold_overlay_cache()

    @staticmethod
    def _w(tmp_path: Path, payload: object) -> Path:
        p = tmp_path / "rule_thresholds.json"
        p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return p

    def test_overlay_missing_valid_calibration_and_example(self, monkeypatch, tmp_path: Path
    ) -> None:
        assert rr.load_threshold_overlay(tmp_path / "nope.json") == {}
        monkeypatch.setenv("RULE_THRESHOLDS_FILE", str(tmp_path / "absent.json"))
        rr.reset_threshold_overlay_cache()
        eff = rr.effective_rules()
        assert eff.keys() == rr.RULES.keys()
        assert all(eff[k].thresholds == s.thresholds for k, s in rr.RULES.items())
        f = self._w(tmp_path, {"P1-LOAD-HRV": {"acwr_high": 1.45}})
        monkeypatch.setenv("RULE_THRESHOLDS_FILE", str(f))
        rr.reset_threshold_overlay_cache()
        spec, dft = rr.effective_rules()["P1-LOAD-HRV"], rr.RULES["P1-LOAD-HRV"]
        assert spec.thresholds["acwr_high"] == 1.45 and dft.thresholds["acwr_high"] != 1.45
        assert spec.thresholds["balanced_status"] == dft.thresholds["balanced_status"]
        assert spec.condition is dft.condition and spec.reason is dft.reason
        assert spec.rule_id == dft.rule_id
        by_id = {s.rule_id: s for s in rr.ordered_specs()}
        assert by_id["P1-LOAD-HRV"].thresholds["acwr_high"] == 1.45
        assert [s.rule_id for s in rr.ordered_specs()] == list(rr.RULES)
        assert build_candidate_rules({})["P1-LOAD-HRV"].thresholds["acwr_high"] == 1.45
        cand_def = build_candidate_rules({}, base=rr.RULES)["P1-LOAD-HRV"].thresholds["acwr_high"]
        assert cand_def == dft.thresholds["acwr_high"]
        params = inspect.signature(calibrate).parameters
        assert "baseline" in params and params["baseline"].default is None
        ex = Path(__file__).resolve().parents[1] / "rule_thresholds.example.json"
        assert ex.exists()
        ov = rr.load_threshold_overlay(ex)
        assert ov and all(k in rr.RULES[rid].thresholds for rid, patch in ov.items() for k in patch)

    @pytest.mark.parametrize(("payload", "match"), [({"P9-NOT-A-RULE": {"x": 1}}, "未知规则"),
            ({"P1-LOAD-HRV": {"not_a_threshold": 1.0}}, "未知阈值键"),
            ({"P1-LOAD-HRV": {"acwr_high": "1.45"}}, "应为"),
            ({"P1-LOAD-HRV": {"acwr_high": True}}, "类型与默认值不符"),
            ([1, 2, 3], "顶层应为对象")])
    def test_invalid_overlay_rejected(self, tmp_path: Path, payload, match: str) -> None:
        with pytest.raises(rr.ThresholdOverlayError, match=match):
            rr.load_threshold_overlay(self._w(tmp_path, payload))

    def test_broken_json_and_cli_reject(self, tmp_path: Path, capsys) -> None:
        broken = tmp_path / "broken.json"
        broken.write_text("{not json", encoding="utf-8")
        with pytest.raises(rr.ThresholdOverlayError, match="无法读取"):
            rr.load_threshold_overlay(broken)
        bad = self._w(tmp_path, {"P9-NOT-A-RULE": {"x": 1}})
        assert cli_main(["--file", str(bad), "--limit", "1"]) == 2
        assert "未知规则" in capsys.readouterr().err


def test_unified_rules_v4_parity_and_guardrails() -> None:
    ev = rk_mod.evaluate
    assert (rr.RISK_RULE_VERSION, rr.RULE_VERSION) == ("1.3.0", "1.3.0")
    r0 = ev(_v4())
    assert r0.rule_version == "1.3.0" and r0.priority is P
    r_mono = ev(_v4(monotony_7d=2.1, training_streak_days=2))
    c_mono = _coach(
        acwr=1.0, sleep_score=80, body_battery_morning=80, monotony_7d=2.1, training_streak_days=2
    )
    assert r_mono.priority is R and "P1-MONOTONY-STREAK" in r_mono.triggered_rules
    assert c_mono.decision is CoachDecision.REST
    r_hrv = ev(_v4(hrv_status="UNBALANCED", hrv_last_night_avg=58.0))
    c_hrv = _coach(
        acwr=1.0, hrv_status="UNBALANCED", hrv_last_night_avg=58.0, hrv_baseline_mean=60.0,
        hrv_baseline_std=5.0, hrv_baseline_mature=True, sleep_score=80, body_battery_morning=80)
    assert r_hrv.priority is RD and c_hrv.decision is CoachDecision.DOWNGRADE
    r_low = ev(_v4(sleep_score=50, sleep_hours=4.0, hrv_last_night_avg=45.0, hrv_status="LOW",
        resting_heart_rate=60, body_battery_morning=41))
    assert r_low.priority is R and "P1-READINESS" in r_low.triggered_rules
    assert "P1-READINESS" not in ev(rk_mod.RiskInput(
        on_date=D_V4, body_battery_morning=41)).triggered_rules
    r_pain = ev(_v4(pain_warning_flag=True))
    c_pain = _coach(
        sleep_hours=8.0, sleep_score=88, body_battery_morning=88, pain_warning_flag=True)
    assert r_pain.priority is R and "P1-PAIN" in r_pain.triggered_rules
    assert c_pain.decision is CoachDecision.REST and c_pain.strength_forbidden
    assert ev(_v4(alcohol_prev=True)).priority is not P
    c_alc = _coach(
        sleep_hours=8.0, sleep_score=88, body_battery_morning=88, acwr=0.80, rest_days_streak=2,
        alcohol_prev=True)
    assert c_alc.decision is CoachDecision.MAINTAIN
    c_ad = _coach(sleep_hours=7.5, sleep_score=65, body_battery_morning=75, alcohol_prev=True)
    assert c_ad.decision is CoachDecision.DOWNGRADE
    r_spo2 = ev(_v4(spo2_lowest=78))
    assert "P2-SPO2" not in r_spo2.triggered_rules and r_spo2.priority is P
    assert "spo2_below_80" in r_spo2.evidence.get("gentle_alert_flags", [])
    assert _coach(spo2_lowest=78).decision is not CoachDecision.DOWNGRADE
    c_ms = _coach(sleep_hours=7.5, sleep_score=80, body_battery_morning=80, monotony_7d=1.85,
        training_streak_days=3)
    assert c_ms.decision is CoachDecision.REST and any("Monotony" in r for r in c_ms.reasons)
    c_ms2 = _coach(sleep_hours=7.5, sleep_score=80, body_battery_morning=80, monotony_7d=1.85,
        training_streak_days=2)
    assert c_ms2.decision is not CoachDecision.REST
    c_ns = _coach(
        sleep_hours=7.5, sleep_score=80, body_battery_morning=75, is_night_shift_today=True)
    assert c_ns.max_duration_min <= 45 and c_ns.max_hr_zone == "Z4"
    assert any("Day 0" in r for r in c_ns.reasons) and NIGHT_SHIFT_DEADLINE_HOUR == 16
    assert should_defer(SLEEP_NONE, dt.datetime(2026, 12, 6, 14, 0), is_night_shift_prev=True)
    assert not should_defer(SLEEP_NONE, dt.datetime(2026, 12, 6, 16, 30), is_night_shift_prev=True)


@pytest.mark.parametrize(("std", "mature", "last_night", "hit"),
    [(8.0, True, 64.0, False), (8.0, True, 61.0, True), (1.5, True, 68.0, False),
        (1.5, True, 66.5, True), (8.0, False, 66.0, False), (8.0, False, 64.5, True)])
def test_hrv_1_sigma_downgrade(std, mature, last_night, hit) -> None:
    inp = _v4(hrv_baseline=70.0, hrv_baseline_std=std, hrv_baseline_mature=mature,
        hrv_last_night_avg=last_night)
    assert ("P2-HRV" in rk_mod.evaluate(inp).triggered_rules) is hit


@pytest.mark.parametrize(("kw", "rule"),
    [({"acwr_ratio": 1.5, "hrv_status": "LOW"}, "P1-LOAD-HRV"),
        ({"sleep_score": 50, "body_battery_morning": 40}, "P1-SLEEP-BATTERY"),
        ({"sleep_score": 75}, "P2-SLEEP")])
def test_business_strict_equality(kw: dict, rule: str) -> None:
    inp = _rk(**{"resting_heart_rate": 52, "rhr_baseline": 52.0, **kw})
    assert rule not in rk_mod.evaluate(inp).triggered_rules


def test_business_conjunction_quality_raw_and_gates(
    db_session: Session, tmp_path: Path, monkeypatch) -> None:
    a = rk_mod.evaluate(_rk(acwr_ratio=1.6, hrv_status="BALANCED"))
    assert "P1-LOAD-HRV" not in a.triggered_rules and a.priority is RD
    # HRV 不平衡但负荷不高 -> v1.3.0 统一规则落到 P2-HRV 减量
    b = rk_mod.evaluate(_rk(acwr_ratio=1.0, hrv_status="LOW"))
    assert "P1-LOAD-HRV" not in b.triggered_rules and b.priority is RD
    assert rk_mod.evaluate(_rk()).rule_version
    all_m = {"resting_heart_rate", "hrv_last_night_avg", "sleep_duration_sec"}
    r_ok = grade(D, QualityLevel.ADJUSTMENT, all_m)
    r_pt = grade(D, QualityLevel.ADJUSTMENT, {"resting_heart_rate", "hrv_last_night_avg"})
    r_in = grade(D, QualityLevel.ADJUSTMENT, set())
    c_ir = DataConflict(metric="resting_heart_rate", values=[{"source": "garmin", "value": 50}],
        severity=ConflictSeverity.IRRELEVANT, resolution=ConflictResolution.FLAGGED)
    assert r_ok.grade == QualityGrade.OK and may_generate_plan(r_ok)
    assert r_pt.grade == QualityGrade.PARTIAL and r_pt.missing == ["sleep_duration_sec"]
    assert may_generate_plan(r_pt)
    assert r_in.grade == QualityGrade.INSUFFICIENT and not may_generate_plan(r_in)
    assert grade(D, QualityLevel.ADJUSTMENT, all_m, conflicts=[c_ir]).grade == QualityGrade.OK
    ad = GarminAdapter(make_settings(tmp_path))
    assert ad._write_raw("daily_summary", D, {"v": 1}) is True
    assert ad._write_raw("daily_summary", D, {"v": 2}) is False
    assert ad.read_raw("daily_summary", D) == {"v": 1}

    def _no_llm(*_a, **_kw):
        raise AssertionError("no llm")
    monkeypatch.setattr("app.adapters.llm.LlmAdapter.chat_json", _no_llm)
    _persist_report(db_session, R, ["P1-LOAD-HRV"])
    p1 = build_today_plan(db_session, D, SETTINGS)
    assert p1 and not p1.upload_allowed and 15 <= p1.duration_min <= 20
    assert p1.target_hr_zone == "Z1"
    assert [s.get("hr_zone") for s in p1.main if s.get("hr_zone") is not None] == [1]
    rep = generate_daily(db_session, D + dt.timedelta(days=1), SETTINGS)
    assert rep.risk.data_state is FB and "acwr_ratio" in rep.risk.missing_inputs
    assert rep.risk.priority is M and rep.quality.grade == QualityGrade.INSUFFICIENT
    assert "规则版本闸门" not in "；".join(rep.limitations)
    assert rep.risk.rule_version == SETTINGS.risk_rule_version
    rec_rep = DailyReport(date=D, version=1,
        quality=DataQualityReport(date=D, level=QualityLevel.ADJUSTMENT, grade=QualityGrade.OK),
        recovery={"resting_heart_rate": 51, "hrv_last_night_avg": 69.0,
            "body_battery_wake": 38, "body_battery_morning": 76, "sleep_score": 77})
    pl = _report_payload(rec_rep)
    assert pl["body_battery_morning"] == 76 and pl["sleep_score"] == 77
    assert "body_battery_wake" not in pl


def test_business_insufficient_and_p2_p4_upload_gates(db_session: Session, monkeypatch) -> None:
    def _no_llm(*_a, **_kw):
        raise AssertionError("no llm")
    monkeypatch.setattr("app.adapters.llm.LlmAdapter.chat_json", _no_llm)
    _persist_report(db_session, M, [], QualityGrade.INSUFFICIENT,
        ["resting_heart_rate", "hrv_last_night_avg", "sleep_duration_sec"])
    assert build_today_plan(db_session, D, SETTINGS) is None
    with mem_session() as s:
        _seed_week(s, D)
        _persist_report(s, RD, ["P2-LOAD"])
        p2_llm = {
            "sport": "running", "name": "减量课", "duration_min": 30, "target_hr_zone": "Z2",
            "rationale": "P2"}
        monkeypatch.setattr("app.adapters.llm.LlmAdapter.chat_json", lambda *_a, **_kw: p2_llm)
        monkeypatch.setattr(GarminAdapter, "upload_workout", _no_llm)
        p2 = build_today_plan(s, D, SETTINGS)
        assert p2 and p2.upload_allowed is False
        res = upload_session(s, p2.id, SETTINGS, schedule=False)
        assert res.status == "blocked" and res.garmin_workout_id is None
        row = s.get(TrainingSessionRow, p2.id)
        assert row is not None
        row.garmin_workout_id = 999999
        s.add(row)
        s.commit()
        assert upload_session(s, p2.id, SETTINGS, schedule=False).status == "blocked"
    with mem_session() as s:
        _seed_week(s, D)
        _persist_report(s, M, [])
        p4_llm = {
            "sport": "running", "name": "常规课", "duration_min": 40, "target_hr_zone": "Z2",
            "rationale": "P4"}
        monkeypatch.setattr("app.adapters.llm.LlmAdapter.chat_json", lambda *_a, **_kw: p4_llm)
        p4 = build_today_plan(s, D, SETTINGS)
        assert p4 and p4.upload_allowed is True
