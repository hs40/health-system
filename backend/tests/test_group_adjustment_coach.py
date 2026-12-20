"""睡眠门控、恢复日模板、执行判定、确定性调课规则与生活日志净化回归测试。"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

import app.orchestrator.scheduler as sched
from app.adapters.garmin import GarminSyncResult
from app.api.ops import update_runtime_config
from app.config import Settings
from app.db.models import (
    AcwrRow,
    DailyReportRow,
    EnvironmentDailyRow,
    TrainingLoadRow,
    TrainingSessionRow,
    WeeklyPlanRow,
)
from app.domain import adjustment as adj_mod
from app.domain import daily_adjustment as da_mod
from app.domain import indoor_cardio as ic_mod
from app.domain import lifestyle as ls_mod
from app.domain import rule_registry as rr
from app.domain.load.acwr import load_metrics_on
from app.domain.plan_rules import zone_int
from app.domain.plan_transformer import build_fallback_rationale, transform_session_fallback
from app.domain.prescription import to_garmin_workout
from app.domain.risk import RiskInput, allows_recovery_day, evaluate
from app.domain.sleep import SLEEP_COMPLETE, SLEEP_NONE, SLEEP_ONGOING, should_defer, sleep_state
from app.domain.training_profile import TrainingProfile
from app.main import app
from app.schemas.api import SystemConfigUpdateRequest, WeeklyPlan
from app.schemas.domain import (
    DailyReport,
    DataQualityReport,
    RiskAssessment,
    StandardDaily,
    StrengthSet,
    TrainingSession,
    WeekPlanDay,
)
from app.schemas.enums import (
    DataState,
    PriorityLevel,
    QualityGrade,
    QualityLevel,
    SessionStatus,
    Sport,
)
from app.services.coach_service import build_today_plan
from app.services.daily_coach_service import _upsert_session_row as _upsert_session
from app.services.daily_coach_service import confirm_daily_proposal, generate_daily_proposal
from app.services.plan_service import upload_session
from app.services.reports.daily_report import generate_daily
from app.services.reports.period_report import generate_weekly
from app.storage.config_store import effective_training_profile
from app.storage.standard_store import upsert_standard
from tests.conftest import make_settings, mem_session

SETTINGS = Settings(_env_file=None)  # type: ignore[call-arg]
DAY_SL = dt.date(2026, 10, 30)
S_ST, S_EN = dt.datetime(2026, 10, 30, 0, 30), dt.datetime(2026, 10, 30, 7, 0)
SENTINEL = dt.datetime(1970, 1, 1)
D_REC, D_ADJ, D_C2 = dt.date(2026, 10, 6), dt.date(2026, 10, 16), dt.date(2026, 12, 3)
COUNTED = frozenset({
    "running", "strength_training", "indoor_cardio", "lap_swimming", "hiit", "hiking"})
ES = adj_mod.ExecutionStatus
CD = da_mod.CoachDecision


def _sd_sl(start=None, end=None) -> StandardDaily:
    return StandardDaily(date=DAY_SL, sleep_start_ts=start, sleep_end_ts=end)


def _act(sport: str, mins: float, hr: float | None = None) -> dict:
    return {"sport": sport, "minutes": mins, "average_hr": hr}


def _iv_run(day: dt.date = D_C2) -> TrainingSession:
    return TrainingSession(id=f"session-{day.isoformat()}", date=day, sport=Sport.RUNNING,
        name="5×5min @140~152 有氧间歇跑步", target_hr_zone="Z3", duration_min=45,
        warmup=[{"name": "慢跑热身", "duration_sec": 300}], main=[{"repeat": 5, "steps": [
            {"kind": "interval", "name": "间歇跑", "duration_sec": 300,
                "hr_low": 140, "hr_high": 152},
            {"kind": "recovery", "name": "慢跑恢复", "duration_sec": 120, "hr_zone": 2}]}],
        cooldown=[{"name": "放松拉伸", "duration_sec": 300}])


def _easy_run(day: dt.date = D_C2) -> TrainingSession:
    return TrainingSession(id=f"session-{day.isoformat()}", date=day, sport=Sport.RUNNING,
        name="30min @125~139 有氧轻松跑", target_hr_zone="Z2", duration_min=30,
        main=[{"name": "轻松跑", "duration_sec": 1800, "hr_zone": 2}])


def _eval_c(prof: TrainingProfile | None = None, **kw):
    base: dict = dict(on_date=D_C2, sleep_hours=7.5, sleep_score=80, hrv_status="BALANCED",
        body_battery_morning=78, acwr=1.05)
    base.update(kw)
    inp = da_mod.CoachRuleInput(**base)
    return da_mod.evaluate_daily_adjustment(inp, prof
    ) if prof else da_mod.evaluate_daily_adjustment(inp)


def _wjson(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


# ============================================================
# 1. 睡眠完整性门控（SLEEP_NONE 与 SLEEP_ONGOING 均在 12:00 前延迟）
# ============================================================
@pytest.mark.parametrize(("st", "en", "exp"),
    [(None, S_EN, SLEEP_NONE), (SENTINEL, S_EN, SLEEP_NONE),
        (S_ST, None, SLEEP_ONGOING), (S_ST, SENTINEL, SLEEP_ONGOING), (S_ST, S_EN, SLEEP_COMPLETE),
    ])
def test_sleep_state(st, en, exp) -> None:
    assert sleep_state(_sd_sl(st, en)) == exp


@pytest.mark.parametrize(("state", "h", "m", "exp"),
    [(SLEEP_ONGOING, 8, 30, True), (SLEEP_ONGOING, 11, 59, True), (SLEEP_ONGOING, 12, 0, False),
        (SLEEP_NONE, 8, 0, True), (SLEEP_NONE, 12, 0, False), (SLEEP_COMPLETE, 8, 0, False)])
def test_should_defer(state, h, m, exp) -> None:
    assert should_defer(state, dt.datetime(2026, 10, 30, h, m)) is exp


@pytest.mark.parametrize(("sd_a", "hm", "retry", "has_r", "ek", "ev", "eds", "esync"),
    [((S_ST, None), (8, 30), False, False, "deferred", "sleep_ongoing", [], [(DAY_SL, False)]),
        ((S_ST, None), (12, 0), False, False, "deferred", None, [DAY_SL], [(DAY_SL, False)]),
        ((None, None), (8, 0), False, False, "deferred", "sleep_ongoing", [], [(DAY_SL, False)]),
        ((None, None), (12, 0), False, False, "deferred", None, [DAY_SL], [(DAY_SL, False)]),
        ((S_ST, S_EN), (8, 30), True, True, "skipped", "report_exists", [], []),
        ((S_ST, None), (12, 0), True, True, "skipped", "report_exists", [], []),
        ((S_ST, None), (8, 30), True, True, "deferred", "sleep_ongoing", [], [(DAY_SL, True)]),
        ((S_ST, S_EN), (9, 30), True, False, "deferred", None, [DAY_SL], [(DAY_SL, True)]),
        ((S_ST, S_EN), (7, 30), False, False, "deferred", None, [DAY_SL], [(DAY_SL, False)])])
def test_scheduler_sleep_gate(monkeypatch, db_session, sd_a, hm, retry, has_r, ek, ev, eds, esync
) -> None:
    if has_r:
        db_session.add(DailyReportRow(date=DAY_SL, payload={}))
        db_session.commit()
    downstream: list = []
    syncs: list = []
    monkeypatch.setattr(sched, "_sync_daily", lambda _s, t, _c, *, refresh=False: (syncs.append((
            t, refresh)) or GarminSyncResult(date=t)),
    )
    monkeypatch.setattr(sched, "_get_standard", lambda _s, _t: _sd_sl(*sd_a))
    monkeypatch.setattr(sched, "_run_downstream", lambda _s, t, _c, _o, _sy: downstream.append(t))
    out = sched._run_daily_core(
        db_session, DAY_SL, SETTINGS, dt.datetime(2026, 10, 30, *hm), retry=retry)
    assert out.get(ek) == ev and downstream == eds and syncs == esync


# ============================================================
# 2. P1 恢复日模板 & 确定性当日计划区继承
# ============================================================
def _rec_report(*, rest: bool, week_zone: str | None = "__none__") -> DailyReport:
    rep = DailyReport(date=D_REC, version=1,
        quality=DataQualityReport(date=D_REC, level=QualityLevel.ADJUSTMENT, grade=QualityGrade.OK),
        risk=RiskAssessment(
            date=D_REC, priority=PriorityLevel.REST if rest else PriorityLevel.MAINTAIN,
            data_state=DataState.FULL, triggered_rules=["P1-LOAD-HRV"] if rest else [],
            evidence={}, missing_inputs=[], rule_version=rr.RULE_VERSION,
            decided_at=dt.datetime.now(),
        ))
    if week_zone != "__none__":
        ts = TrainingSession(id=f"wp-{D_REC.isoformat()}", date=D_REC, sport=Sport.RUNNING,
            name="1006-有氧轻松跑 Z2 30min", target_hr_zone=week_zone,
            duration_min=30, status="confirmed")
        rep.week_plan = [WeekPlanDay(date=D_REC, weekday=D_REC.weekday(), session=ts)]
    return rep


def _seed_rec_week(sess: Session, zone: str | None = "Z2") -> None:
    ws = D_REC - dt.timedelta(days=D_REC.weekday())
    ts = TrainingSession(id=f"wp-{D_REC.isoformat()}", date=D_REC, sport=Sport.RUNNING,
        name="1006-有氧轻松跑", target_hr_zone=zone,
        duration_min=30, status=SessionStatus.CONFIRMED)
    days = [WeekPlanDay(date=ws + dt.timedelta(days=i), weekday=i,
            session=ts if ws + dt.timedelta(days=i) == D_REC else None,
        )
        for i in range(7)]
    wp = WeeklyPlan(week_start=ws, status="confirmed", days=days)
    sess.add(WeeklyPlanRow(
        week_start=ws, payload=wp.model_dump(mode="json"), status="confirmed", version=1))
    sess.commit()


def test_recovery_day_template_upload_block_and_zone_inheritance(monkeypatch) -> None:
    with mem_session() as s:
        s.add(DailyReportRow(
            date=D_REC, payload=_rec_report(rest=True).model_dump(mode="json"), version=1))
        s.commit()
        monkeypatch.setattr("app.adapters.llm.LlmAdapter.chat_json",
            lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("no llm")),
        )
        ts = build_today_plan(s, D_REC, SETTINGS)
        assert ts and ts.sport == Sport.MOBILITY and ts.upload_allowed is False
        min_m = rr.RECOVERY_TEMPLATE_MIN_SEC // 60
        max_m = rr.RECOVERY_TEMPLATE_MAX_SEC // 60
        assert min_m <= ts.duration_min <= max_m
        assert "恢复" in ts.name and ts.rationale == rr.RECOVERY_TEMPLATE_NOTE
        assert ts.strength is None
        assert all(x.get("hr_zone") in (None, zone_int(rr.RECOVERY_TEMPLATE_ZONE)) for x in ts.main)
    with mem_session() as s:
        ts_b = TrainingSession(
            id=f"session-{D_REC.isoformat()}", date=D_REC, sport=Sport.INDOOR_CARDIO,
            name="恢复日：15–20min 主动恢复", duration_min=rr.RECOVERY_TEMPLATE_MAX_SEC // 60,
            status=SessionStatus.DRAFT, upload_allowed=False)
        s.add(TrainingSessionRow(
            id=ts_b.id, date=ts_b.date, sport=ts_b.sport.value, name=ts_b.name,
            status=ts_b.status.value, payload=ts_b.model_dump(mode="json"),
        ))
        s.commit()
        res = upload_session(s, ts_b.id, SETTINGS)
        assert res.status == "blocked" and "不上传" in (res.message or "")
    base = dict(on_date=D_REC, acwr_ratio=1.0, hrv_status="BALANCED", hrv_last_night_avg=60.0,
        hrv_baseline=60.0, hrv_balanced_streak=3, resting_heart_rate=52, rhr_baseline=52.0,
        sleep_score=80, body_battery_morning=80)
    p1 = evaluate(RiskInput(**{**base, "acwr_ratio": 1.6, "hrv_status": "LOW"}))
    p2 = evaluate(RiskInput(**{**base, "acwr_ratio": 1.35}))
    assert p1.priority is PriorityLevel.REST and allows_recovery_day(p1) is True
    assert p2.priority is PriorityLevel.REDUCE and allows_recovery_day(p2) is False
    # 非 P1 走确定性路径（不调用 LLM），直接承接周计划心率区（缺省则给安全 Z2）
    for week_z, rep_z, llm_z in [("Z2", "__none__", None
    ), ("Z2", "Z2", None), ("Z2", "Z2", "Z3"), (None, "__none__", None)]:
        with mem_session() as s:
            s.add(DailyReportRow(date=D_REC, payload=_rec_report(
                    rest=False, week_zone=rep_z).model_dump(mode="json"), version=1))
            s.commit()
            _seed_rec_week(s, week_z)
            called = {"n": 0}

            def _fake_llm(*_a, _c=called, _z=llm_z, **_kw):
                _c["n"] += 1
                return {"sport": "running", "name": "x", "duration_min": 25, "target_hr_zone": _z}
            monkeypatch.setattr("app.adapters.llm.LlmAdapter.chat_json", _fake_llm)
            ts = build_today_plan(s, D_REC, SETTINGS)
            assert called["n"] == 0 and ts is not None and ts.target_hr_zone == "Z2"
            row_r = s.exec(select(DailyReportRow).where(DailyReportRow.date == D_REC)).first()
            assert row_r is not None


# ============================================================
# 3. 日报调整层级 & 单日/周执行度判定（§12.1~§12.4）
# ============================================================
def test_adjustment_naming_and_card_view() -> None:
    once = adj_mod.apply_adjustment_name("x", "1012-有氧轻松跑 Z2 25min")
    assert once == "调整1012-有氧轻松跑 Z2 25min"
    assert adj_mod.apply_adjustment_name("x", once) == once
    adj = adj_mod.DailyAdjustment(
        date=D_ADJ, original_name="1012-有氧轻松跑 Z2 30min", adjusted_name=once,
        reason="减量", report_ref="daily:2026-10-16", actual="完成 25min")
    v = adj_mod.card_view("1012-有氧轻松跑 Z2 30min", [adj], date=D_ADJ)
    assert v["is_adjusted"] and v["badge"] == "日报已调整"
    assert v["original"] == "1012-有氧轻松跑 Z2 30min"
    assert v["adjusted"] == once and v["reason"] == "减量"
    assert v["report_ref"] == "daily:2026-10-16" and v["actual"] == "完成 25min"
    v0 = adj_mod.card_view("1012-有氧轻松跑 Z2 30min", [], date=D_ADJ)
    assert not v0["is_adjusted"] and v0["badge"] is None and v0["adjusted"] is None


@pytest.mark.parametrize(
    ("off", "ps", "pm", "tz", "adj", "acts", "exp", "dm", "im", "az", "nsub"), [
        (0, "running", 30, "Z2", False, [_act("running", 30, 135)], ES.COMPLETED, True, True,
            "Z2", None), (0, "running", 30, "Z2", False, [_act(
                "running", 20, 135)], ES.PARTIAL, False, True, "Z2", None),
        (0, "running", 30, "Z2", False, [_act("running", 28.5, 135)], ES.COMPLETED, True, True,
            "Z2", None), (0, "running", 30, "Z2", False, [_act(
                "running", 30, 150)], ES.PARTIAL, True, False, "Z3", "全程平均心率"),
        (0, "running", 30, "Z2", False, [_act(
                "running", 30, 122)], ES.PARTIAL, True, False, "Z1", None),
        (0, "running", 30, "Z2", False, [], ES.MISSED, None, None, None, None), (
            0, "running", 30, "Z2", False, [_act("walking", 60, 100)], ES.MISSED, None, None, None,
            None),
        (0, "running", 30, "Z2", False, [_act("strength_training", 40, 120)], ES.SUBSTITUTED,
            None, None, None, None),
        (0, None, None, None, False, [_act("hiit", 25, 145)], ES.SUBSTITUTED, None, None, None,
            None), (0, None, None, None, False, [], None, None, None, None, "无计划且无记录"), (
            0, "running", 25, "Z2", True, [_act("running", 25, 135)], ES.ADJUSTED_COMPLETED, True,
            True, "Z2", None),
        (0, "running", 25, "Z2", True, [_act("running", 18, 135)], ES.PARTIAL, False, True, "Z2",
            None),
        (0, "running", 30, None, False, [_act("running", 32, 100)], ES.COMPLETED, True, None,
            None, "无强度目标"),
        (1, "running", 30, "Z2", False, [], None, None, None, None, "未到期"), (
            0, "running", 30, "Z2", False, [_act("running", 30, None)], ES.COMPLETED, True, None,
            None, "无平均心率")])
def test_judge_day_matrix(off, ps, pm, tz, adj, acts, exp, dm, im, az, nsub) -> None:
    j = adj_mod.judge_day(
        D_ADJ + dt.timedelta(days=off), planned_sport=ps, planned_min=pm, target_zone=tz,
        adjusted=adj, activities=acts, counted_sports=COUNTED, as_of=D_ADJ)
    assert j.status == exp
    if dm is not None:
        assert j.duration_met is dm
    if im is not None or nsub in ("无强度目标", "无平均心率"):
        assert j.intensity_met is im
    if az is not None or nsub == "无平均心率":
        assert j.actual_zone == az
    if nsub:
        assert any(nsub in n for n in j.notes)


def test_judge_day_serialization_multi_volume_and_week_agg() -> None:
    j = adj_mod.judge_day(D_ADJ, planned_sport="running", planned_min=30, target_zone="Z2",
        activities=[_act("running", 30, 135), _act("strength_training", 25, 120)],
        counted_sports=COUNTED, as_of=D_ADJ)
    assert j.status == ES.COMPLETED and j.actual_min == 30 and j.actual_volume_min == 55
    d = j.to_dict()
    assert d["date"] == D_ADJ.isoformat() and d["status"] == ES.COMPLETED
    assert d["duration_met"] and d["intensity_met"] and d["target_zone"] == "Z2"
    assert d["actual_zone"] == "Z2" and d["planned_min"] == 30 and d["actual_min"] == 30
    assert isinstance(d["notes"], list)

    def _jd(
        off: int, sp: str | None, pm: int | None, tz: str | None, acts: list, adj: bool = False):
        return adj_mod.judge_day(
            D_ADJ + dt.timedelta(days=off), planned_sport=sp, planned_min=pm, target_zone=tz,
            adjusted=adj, activities=acts, counted_sports=COUNTED, as_of=D_ADJ)
    week = [_jd(0, "running", 30, "Z2", [_act("running", 30, 135)]),
        _jd(-1, "running", 30, "Z2", [_act("running", 20, 135)]), _jd(-2, "hiit", 25, "Z4", []),
        _jd(-3, "running", 30, "Z2", [_act("strength_training", 40, 120)]),
        _jd(-4, "running", 25, "Z2", [_act("running", 25, 135)], adj=True),
        _jd(-5, None, None, None, []), _jd(1, "running", 30, "Z2", [])]
    out = adj_mod.build_week_execution(week)
    assert out["status_counts"] == {
        ES.COMPLETED: 1, ES.PARTIAL: 1, ES.MISSED: 1, ES.SUBSTITUTED: 1, ES.ADJUSTED_COMPLETED: 1}
    unjudged = [
        (D_ADJ - dt.timedelta(days=5)).isoformat(), (D_ADJ + dt.timedelta(days=1)).isoformat()]
    assert [u["date"] for u in out["unjudged_days"]] == unjudged
    assert any("未到期" in u["reason"] for u in out["unjudged_days"])
    assert out["planned_volume_min"] == 140 and out["actual_volume_min"] == 115
    details = {x["date"]: x for x in out["day_details"]}
    assert "时长不足" in details[(D_ADJ - dt.timedelta(days=1)).isoformat()]["reason"]
    assert "未执行" in details[(D_ADJ - dt.timedelta(days=2)).isoformat()]["reason"]
    assert out["adjusted_days"] == [(D_ADJ - dt.timedelta(days=4)).isoformat()]


# ============================================================
# 4. Phase 2 确定性调课、天气室内替课、无器械护栏与防失眠力量护栏
# ============================================================
def test_coach_v2_load_metrics_decisions_and_night_shift() -> None:
    m = load_metrics_on({D_C2 - dt.timedelta(days=i): 50.0 for i in range(4, 30)}, D_C2)
    assert m["rest_days_streak"] == 3 and m["ctl"] > m["atl"] and m["tsb"] > 0
    assert m["acwr"] is not None and m["acwr"] < 1.0
    v_down = _eval_c(sleep_hours=5.3, sleep_score=58, hrv_last_night_avg=42.0, hrv_status="LOW",
        hrv_baseline_mean=55.0, hrv_baseline_std=5.0, hrv_baseline_mature=True,
        resting_heart_rate=56, rhr_baseline_mean=52.0, rhr_baseline_mature=True,
        body_battery_morning=52, acwr=1.10, planned_session=_iv_run(),
    )
    assert v_down.decision is CD.DOWNGRADE and v_down.max_hr_zone == "Z2"
    assert v_down.max_duration_min <= 35
    fb = transform_session_fallback(D_C2, _iv_run(), v_down)
    assert fb and fb.sport is Sport.RUNNING and fb.target_hr_zone == "Z2"
    assert fb.duration_min <= 30 and fb.name.startswith("调整")
    assert "【降级】" in build_fallback_rationale(v_down, _iv_run(), fb)
    missed = [{"date": (D_C2 - dt.timedelta(days=2)).isoformat(), "name": "长距离耐力跑 50min",
        "sport": "running", "duration_min": 50, "target_hr_zone": "Z2"}]
    v_up = _eval_c(sleep_hours=7.8, sleep_score=86, recent_sleep_scores=(82, 85, 86),
        hrv_last_night_avg=62.0, hrv_baseline_mean=58.0, hrv_baseline_std=4.0,
        hrv_baseline_mature=True, resting_heart_rate=51, rhr_baseline_mean=52.0,
        rhr_baseline_mature=True, body_battery_morning=85, acwr=0.72,
        rest_days_streak=3, planned_session=_easy_run(), missed_sessions=missed)
    assert v_up.decision is CD.UPGRADE_MAKEUP and v_up.makeup_candidate is not None
    fb_up = transform_session_fallback(D_C2, _easy_run(), v_up)
    assert fb_up and fb_up.duration_min >= 45 and fb_up.name.startswith("调整")
    v_d0 = _eval_c(
        is_night_shift_today=True, is_night_shift_yesterday=False, planned_session=_iv_run())
    assert v_d0.decision is CD.MAINTAIN and v_d0.night_shift_protected is False
    v_d1 = _eval_c(
        sleep_hours=7.8, sleep_score=85, body_battery_morning=80, acwr=0.75, rest_days_streak=3,
        is_night_shift_yesterday=True, planned_session=_iv_run(),
    )
    assert v_d1.decision is CD.DOWNGRADE and v_d1.night_shift_protected is True
    v_th = _eval_c(
        sleep_hours=7.2, sleep_score=62, body_battery_morning=70, planned_session=_easy_run())
    assert v_th.decision is CD.MAINTAIN and rr.RULE_VERSION == "2.3.0"
    assert da_mod.DECISION_LABELS_ZH[CD.REST] == "休息"
    assert da_mod.DECISION_LABELS_ZH[CD.DOWNGRADE] == "降级"
    assert da_mod.DECISION_LABELS_ZH[CD.MAINTAIN] == "维持"
    assert da_mod.DECISION_LABELS_ZH[CD.UPGRADE_MAKEUP] == "进阶"


def test_coach_v2_weather_swap_indoor_cardio_and_guardrails() -> None:
    prof = TrainingProfile()
    val_fn = da_mod.validate_session_against_verdict
    v_e = _eval_c(planned_session=_easy_run(), weather_force_indoor=True, weather_reason="中雨 4℃")
    assert v_e.decision is CD.WEATHER_SWAP and v_e.weather_swap
    assert Sport.INDOOR_CARDIO.value in v_e.allowed_sports
    fb_e = transform_session_fallback(D_C2, _easy_run(), v_e)
    assert fb_e and fb_e.sport is Sport.INDOOR_CARDIO and fb_e.upload_allowed
    assert not ic_mod.has_forbidden_cardio_equipment(fb_e)
    assert val_fn(fb_e, v_e, prof.dumbbell_weights_kg)[0]
    w_e = to_garmin_workout(fb_e)
    assert w_e["sportType"]["sportTypeKey"] == "cardio_training"
    assert w_e["workoutSegments"][0]["workoutSteps"]
    v_iv = _eval_c(sleep_score=82, planned_session=_iv_run(),
        weather_force_indoor=True, weather_reason="低温 2℃")
    fb_iv = transform_session_fallback(D_C2, _iv_run(), v_iv, prof)
    assert v_iv.decision is CD.WEATHER_SWAP and fb_iv and fb_iv.sport is Sport.INDOOR_CARDIO
    assert fb_iv.target_hr_zone == "Z3"
    assert any(isinstance(s, dict) and s.get("repeat") for s in fb_iv.main)
    assert not ic_mod.has_forbidden_cardio_equipment(fb_iv)
    iv_steps = to_garmin_workout(fb_iv)["workoutSegments"][0]["workoutSteps"]
    assert any(st.get("type") == "RepeatGroupDTO" for st in iv_steps)
    v_dw = _eval_c(
        sleep_hours=5.2, sleep_score=55, hrv_status="LOW", body_battery_morning=50, acwr=1.0,
        planned_session=_iv_run(), weather_force_indoor=True, weather_reason="寒潮小雨 3℃")
    fb_dw = transform_session_fallback(D_C2, _iv_run(), v_dw, prof)
    assert v_dw.decision is CD.DOWNGRADE and fb_dw and fb_dw.sport is Sport.INDOOR_CARDIO
    assert fb_dw.target_hr_zone == "Z2" and fb_dw.duration_min == 25
    assert not any(isinstance(s, dict) and s.get("repeat") for s in fb_dw.main)
    assert val_fn(fb_dw, v_dw, prof.dumbbell_weights_kg)[0]
    s1 = ic_mod.build_no_equipment_indoor_cardio(
        dt.date(2026, 12, 4), duration_min=40, profile=prof, target_zone="Z2")
    s2 = ic_mod.build_no_equipment_indoor_cardio(
        dt.date(2026, 12, 5), duration_min=40, profile=prof, target_zone="Z2")
    assert s1.name != s2.name and not ic_mod.has_forbidden_cardio_equipment(s1)
    assert not ic_mod.has_forbidden_cardio_equipment(s2)
    w_ic = rr.PRESCRIPTION_WARMUP_NAMES["indoorCardio"]
    m_ic = rr.PRESCRIPTION_MAIN_NAMES["indoorCardio"]
    assert not any(kw in w_ic for kw in ic_mod.FORBIDDEN_CARDIO_EQUIPMENT)
    assert not any(kw in m_ic for kw in ic_mod.FORBIDDEN_CARDIO_EQUIPMENT)
    bad_c = TrainingSession(
        id="s-bad-c", date=D_C2, sport=Sport.INDOOR_CARDIO, name="调整：室内椭圆机 40min",
        target_hr_zone="Z2", duration_min=40, main=[{
            "name": "低阻力椭圆机有氧", "duration_sec": 1800, "hr_zone": 2}])
    ok_c, errs_c = val_fn(bad_c, v_e, prof.dumbbell_weights_kg)
    assert not ok_c and any("椭圆机" in e for e in errs_c)
    # 越界校验、跑步不改力量、连日/高强跑次日禁力量、组间休息 <30s 拦截 & 180s 放行
    v_oob = da_mod.evaluate_daily_adjustment(da_mod.CoachRuleInput(
            on_date=D_C2, sleep_hours=5.2, sleep_score=55, planned_session=_iv_run()))
    assert v_oob.decision is CD.DOWNGRADE
    assert not val_fn(_iv_run(), v_oob, prof.dumbbell_weights_kg)[0]
    bad_w = TrainingSession(id="s-w", date=D_C2, sport=Sport.STRENGTH, name="哑铃",
        target_hr_zone="Z2", duration_min=30,
        strength=[StrengthSet(exercise="弯举", sets=3, reps=10, load_kg=12.0, rest_sec=60)])
    ok_w, errs_w = val_fn(bad_w, v_oob, prof.dumbbell_weights_kg)
    assert not ok_w and any("12.0kg" in e for e in errs_w)
    v_m = _eval_c(prof, planned_session=_easy_run())
    assert v_m.decision is CD.MAINTAIN and v_m.allowed_sports == (Sport.RUNNING.value,)
    assert Sport.STRENGTH.value not in v_e.allowed_sports
    assert Sport.STRENGTH.value not in v_oob.allowed_sports
    p_str = TrainingSession(id="s-str", date=D_C2, sport=Sport.STRENGTH, name="居家哑铃力量",
        target_hr_zone="Z2", duration_min=45,
        strength=[StrengthSet(exercise="深蹲", sets=3, reps=12, load_kg=4.0, rest_sec=75)])
    v_con = _eval_c(prof, planned_session=p_str, yesterday_sport=Sport.STRENGTH.value)
    assert v_con.decision is CD.MAINTAIN and not v_con.strength_forbidden
    assert Sport.STRENGTH.value in v_con.allowed_sports
    assert any("昨日已进行力量训练" in r for r in v_con.reasons)
    v_hir = _eval_c(prof, planned_session=p_str, yesterday_sport=Sport.RUNNING.value,
        yesterday_high_intensity_run=True)
    assert v_hir.strength_forbidden and not val_fn(p_str, v_hir, prof.dumbbell_weights_kg)[0]
    v_sok = _eval_c(prof, planned_session=p_str)
    short_r = p_str.model_copy(update={"strength": [StrengthSet(
        exercise="深蹲", sets=3, reps=12, load_kg=4.0, rest_sec=20)]})
    ok_r, errs_r = val_fn(short_r, v_sok, prof.dumbbell_weights_kg)
    assert not ok_r and any("30s" in e for e in errs_r)
    long_r = p_str.model_copy(update={"strength": [StrengthSet(
        exercise="保加利亚分腿蹲", sets=4, reps=5, load_kg=8.0, rest_sec=180)]})
    assert val_fn(long_r, v_sok, prof.dumbbell_weights_kg)[0]


# ============================================================
# 5. 生活日志净化、周均体重四档温和预警、血氧警示与哑铃配置
# ============================================================
@pytest.mark.parametrize(("delta", "code", "level"),
    [(-1.2, "weight_weekly_drop_gt_1kg", "warn"), (-0.7, "weight_weekly_drop_gt_05kg", "info"),
        (-0.5, None, None), (0.0, None, None), (0.5, None, None),
        (0.7, "weight_weekly_gain_gt_05kg", "info"), (1.2, "weight_weekly_gain_gt_1kg", "warn")])
def test_weekly_weight_alerts_tiers(delta, code, level) -> None:
    summ, alerts = ls_mod.evaluate_weekly_weight_alerts([round(75.0 + delta, 2)] * 4, [75.0] * 4)
    assert summ["comparable"] and summ["alert_code"] == code and summ["alert_level"] == level
    if code is None:
        assert alerts == []
    else:
        assert len(alerts) == 1 and alerts[0]["code"] == code and alerts[0]["level"] == level


def test_lifestyle_purification_reports_coach_and_dumbbell_config(tmp_path: Path, monkeypatch
) -> None:
    app_root = Path(__file__).resolve().parent.parent / "app"
    hits = [str(p.relative_to(app_root))
        for p in app_root.rglob("*.py")
        if "estazolam" in p.read_text(encoding="utf-8").lower()
        or "艾司唑仑" in p.read_text(encoding="utf-8")]
    assert hits == []
    raw_ls = {"calendarDate": "2026-12-03", "dailyLogsReport": [{
                "behaviourId": 1, "name": "Alcohol", "logStatus": "YES",
                "details": [{"subTypeName": "BEER", "amount": 3}]},
            {"behaviourId": 9916, "name": "安眠药", "logStatus": "YES", "details": [{"amount": 2}]},
            {"behaviourId": 3721, "name": "夜班", "logStatus": "YES"}]}
    parsed = ls_mod.parse_lifestyle_raw(raw_ls, D_C2)
    assert parsed["alcohol"] and parsed["alcohol_label"] == "啤酒 3 瓶" and parsed["night_shift"]
    assert "estazolam_mg" not in parsed and "estazolam_tier" not in parsed
    s1, a1 = ls_mod.evaluate_weekly_weight_alerts([73.0, 73.0], [75.0, 75.0, 75.0])
    s2, a2 = ls_mod.evaluate_weekly_weight_alerts([73.0, 73.0, 73.0], [75.0, 75.0])
    assert not s1["comparable"] and a1 == [] and not s2["comparable"] and a2 == []
    assert _eval_c(planned_session=_easy_run()).decision is CD.MAINTAIN
    s = make_settings(tmp_path)
    garmin = s.raw_data_dir / "garmin"
    alc_p = {"dailyLogsReport": [{"behaviourId": 1, "name": "Alcohol", "logStatus": "YES",
        "details": [{"subTypeName": "SPIRIT", "amount": 3}]}]}
    _wjson(garmin / "lifestyle_logging" / "2026-12-02.json", alc_p)
    _wjson(garmin / "spo2" / "2026-12-03.json", {"lowestSpO2": 78, "averageSpO2": 93.0})
    _wjson(garmin / "lifestyle_logging" / "2026-12-03.json",
        {"dailyLogsReport": [{"behaviourId": 3721, "name": "夜班", "logStatus": "YES"}]})
    _wjson(garmin / "spo2" / "2026-12-04.json", {"lowestSpO2": 84, "averageSpO2": 95.0})

    def _sd(day: dt.date, **kw) -> StandardDaily:
        base = dict(
            date=day, resting_heart_rate=52, hrv_last_night_avg=62.0, hrv_status="BALANCED",
            sleep_duration_sec=int(7.2 * 3600), sleep_score=78,
            body_battery_morning=75, weight_kg=74.8)
        base.update(kw)
        return StandardDaily(**base)
    with mem_session() as sess:
        for i in range(7):
            upsert_standard(sess, _sd(dt.date(2026, 11, 23) + dt.timedelta(days=i), weight_kg=76.0))
        for d in (dt.date(2026, 11, 30), dt.date(2026, 12, 1), dt.date(2026, 12, 2)):
            upsert_standard(sess, _sd(d))
        upsert_standard(sess,
            _sd(dt.date(2026, 12, 3), resting_heart_rate=54, hrv_last_night_avg=48.0,
                hrv_status="LOW", sleep_duration_sec=int(6.2 * 3600), sleep_score=52,
                body_battery_morning=38))
        upsert_standard(sess,
            _sd(dt.date(2026, 12, 4), resting_heart_rate=51, hrv_last_night_avg=66.0,
                sleep_duration_sec=int(6.0 * 3600), sleep_score=74, body_battery_morning=66))
        rep = generate_daily(sess, dt.date(2026, 12, 3), s)
        codes = [a["code"] for a in rep.lifestyle["gentle_alerts"]]  # type: ignore[index]
        assert rep.lifestyle["alcohol_prev"] and rep.lifestyle["spo2_below_80"]  # type: ignore[index]
        assert "spo2_below_80" in codes and "weight_weekly_drop_gt_05kg" in codes
        assert any("80%" in a for a in rep.advisory)
        assert generate_daily(sess, dt.date(2026, 12, 4), s
        ).lifestyle["night_shift_prev"] is True  # type: ignore[index]
        wk = generate_weekly(sess, dt.date(2026, 11, 30), s)
        w_codes = [a["code"] for a in wk.lifestyle["gentle_alerts"]]  # type: ignore[index]
        assert wk.lifestyle["alcohol_days"] == 1 and wk.lifestyle["spo2_below_80_days"] == 1  # type: ignore[index]
        assert "2026-12-03" in wk.plan_vs_actual["night_shift_days"]
        assert "weekly_spo2_below_80" in w_codes and "weight_weekly_drop_gt_1kg" in w_codes
    with mem_session() as sess:
        mon, run_d, rest_d = dt.date(2026, 11, 30), dt.date(2026, 12, 1), dt.date(2026, 12, 2)
        upsert_standard(sess, _sd(run_d, resting_heart_rate=50, hrv_last_night_avg=68.0,
                sleep_duration_sec=int(7.6 * 3600), sleep_score=82, body_battery_morning=80))
        upsert_standard(sess, _sd(
                rest_d, hrv_last_night_avg=64.0, sleep_duration_sec=int(7.0 * 3600), sleep_score=70,
                body_battery_morning=68))
        sess.add(EnvironmentDailyRow(date=run_d, available=True, temp_c=2.5,
            is_rain=False, is_snow=False, weather_text="晴"))
        run_s = TrainingSession(
            id="s-1", date=run_d, sport=Sport.RUNNING, name="轻松有氧跑 45min", target_hr_zone="Z2",
            duration_min=45, status=SessionStatus.DRAFT)
        wp = WeeklyPlan(week_start=mon,
            days=[WeekPlanDay(date=mon + dt.timedelta(days=i), weekday=i,
                session=run_s if mon + dt.timedelta(days=i) == run_d else None) for i in range(7)])
        sess.add(WeeklyPlanRow(
            week_start=mon, payload=wp.model_dump(mode="json"), status="confirmed", version=1))
        sess.commit()
        p_r = generate_daily_proposal(sess, run_d, s, use_llm=False)
        assert p_r.decision == "WEATHER_SWAP" and p_r.proposed_session
        assert p_r.proposed_session.sport is Sport.INDOOR_CARDIO
        p_rest = generate_daily_proposal(sess, rest_d, s, use_llm=False)
        assert p_rest.decision == "MAINTAIN" and p_rest.proposed_session is None
        _upsert_session(sess, TrainingSession(id=f"session-{run_d.isoformat()}", date=run_d,
                sport=Sport.STRENGTH, name="旧力量课",
                duration_min=40, status=SessionStatus.DRAFT))
        _upsert_session(sess, TrainingSession(
                id=f"session-{run_d.isoformat()}", date=run_d, sport=Sport.RUNNING, name="新轻松跑",
                duration_min=45, target_hr_zone="Z2", status=SessionStatus.DRAFT))
        row = sess.get(TrainingSessionRow, f"session-{run_d.isoformat()}")
        assert row and row.sport == "running" and row.name == "新轻松跑"
        monkeypatch.setattr("app.api.ops.get_settings", lambda: s)
        res = update_runtime_config(SystemConfigUpdateRequest(
                dumbbell_weights_kg=[8.0, 4.0, 4.0, 9.5], dumbbell_is_pair=True), sess)
        assert res.dumbbell_weights_kg == [4.0, 8.0, 9.5] and res.dumbbell_is_pair is True
        assert effective_training_profile(sess, s).dumbbell_weights_kg == (4.0, 8.0, 9.5)
        assert TestClient(app) is not None


def test_sse_bridge_authoritative_takeover_releases_legacy_p2_false_positive(
    tmp_path: Path,
) -> None:
    """旧规则误报 P2（HRV UNBALANCED）时，generate_daily 与调课彻底释放误报。"""
    s = make_settings(tmp_path)
    day = dt.date(2026, 12, 13)
    mon = day - dt.timedelta(days=day.weekday())
    with mem_session() as sess:
        for i in range(1, 29):
            d_hist = day - dt.timedelta(days=i)
            upsert_standard(
                sess,
                StandardDaily(
                    date=d_hist,
                    resting_heart_rate=52,
                    hrv_last_night_avg=62.0,
                    hrv_status="BALANCED",
                    sleep_duration_sec=int(7.5 * 3600),
                    sleep_score=82,
                    body_battery_morning=80,
                ),
            )
            if i % 4 != 0:
                sess.add(
                    TrainingLoadRow(
                        date=d_hist,
                        combined=50.0,
                        aerobic_hrss=50.0,
                        strength_volume_load_kg=2000.0,
                    )
                )
        # 当日 HRV=61 (与基线 62 正常一致)，仅 Garmin 字符串标成 UNBALANCED（旧规则会误拦 P2）
        upsert_standard(
            sess,
            StandardDaily(
                date=day,
                resting_heart_rate=51,
                hrv_last_night_avg=61.0,
                hrv_status="UNBALANCED",
                sleep_duration_sec=int(7.6 * 3600),
                sleep_score=85,
                body_battery_morning=84,
            ),
        )
        sess.add(
            AcwrRow(
                date=day,
                ctl_42d=50.0,
                atl_7d=52.0,
                tsb_42d=-2.0,
                acwr_42d=1.04,
                aerobic_acwr_28d=1.04,
                strength_acwr_28d=1.02,
                monotony_7d=1.2,
            )
        )
        run_s = TrainingSession(
            id="s-takeover",
            date=day,
            sport=Sport.RUNNING,
            name="常规有氧跑",
            target_hr_zone="Z2",
            duration_min=45,
            status=SessionStatus.DRAFT,
        )
        wp = WeeklyPlan(
            week_start=mon,
            days=[
                WeekPlanDay(
                    date=mon + dt.timedelta(days=i),
                    weekday=i,
                    session=run_s if (mon + dt.timedelta(days=i)) == day else None,
                )
                for i in range(7)
            ],
        )
        sess.add(
            WeeklyPlanRow(
                week_start=mon, payload=wp.model_dump(mode="json"), status="confirmed", version=1
            )
        )
        sess.commit()

        rep = generate_daily(sess, day, s)
        assert rep.risk is not None
        assert rep.risk.evidence["legacy_shadow"]["priority"] == "P2"
        assert rep.risk.priority in (PriorityLevel.MAINTAIN, PriorityLevel.PROGRESS)
        assert rep.risk.volume_halved is False

        prop = generate_daily_proposal(sess, day, s, use_llm=False, planned_time_hhmm="19:45")
        assert prop.decision in ("MAINTAIN", "UPGRADE_MAKEUP")
        assert prop.proposed_session is not None and prop.proposed_session.upload_allowed is True


def test_p2_gate_and_upload_consistent_before_and_after_daily_report(
    tmp_path: Path,
) -> None:
    """有/无 DailyReportRow 时序一致：未确认 P2 草稿均拦截直传，用户确认减量课后解锁上传。"""
    s = make_settings(tmp_path)
    day = dt.date(2026, 12, 12)
    mon = day - dt.timedelta(days=day.weekday())
    with mem_session() as sess:
        for i in range(1, 29):
            d_hist = day - dt.timedelta(days=i)
            upsert_standard(
                sess,
                StandardDaily(
                    date=d_hist,
                    resting_heart_rate=52,
                    hrv_last_night_avg=60.0,
                    hrv_status="BALANCED",
                    sleep_duration_sec=int(7.2 * 3600),
                    sleep_score=80,
                    body_battery_morning=78,
                ),
            )
            sess.add(
                TrainingLoadRow(
                    date=d_hist,
                    combined=50.0,
                    aerobic_hrss=50.0,
                    strength_volume_load_kg=1000.0,
                )
            )
        # 当日准备度 ORANGE (45-64) + ACWR 1.60（不触发 Rountree RHR+5 急红线）-> P2 (REDUCE)
        upsert_standard(
            sess,
            StandardDaily(
                date=day,
                resting_heart_rate=54,
                hrv_last_night_avg=52.0,
                hrv_status="UNBALANCED",
                sleep_duration_sec=int(6.3 * 3600),
                sleep_score=58,
                body_battery_morning=56,
            ),
        )
        sess.add(
            TrainingLoadRow(
                date=day,
                combined=80.0,
                aerobic_hrss=80.0,
                strength_volume_load_kg=0.0,
            )
        )
        sess.add(
            AcwrRow(
                date=day,
                ctl_42d=50.0,
                atl_7d=80.0,
                tsb_42d=-30.0,
                acwr_42d=1.60,
                aerobic_acwr_28d=1.60,
                strength_acwr_28d=1.05,
                monotony_7d=1.3,
            )
        )
        run_s = TrainingSession(
            id="s-p2-order",
            date=day,
            sport=Sport.RUNNING,
            name="常规耐力跑",
            target_hr_zone="Z3",
            duration_min=50,
            status=SessionStatus.DRAFT,
        )
        wp = WeeklyPlan(
            week_start=mon,
            days=[
                WeekPlanDay(
                    date=mon + dt.timedelta(days=i),
                    weekday=i,
                    session=run_s if (mon + dt.timedelta(days=i)) == day else None,
                )
                for i in range(7)
            ],
        )
        sess.add(
            WeeklyPlanRow(
                week_start=mon, payload=wp.model_dump(mode="json"), status="confirmed", version=1
            )
        )
        sess.commit()

        # 时序 A：尚无日报直接调课（未确认前禁止直传）
        prop_before = generate_daily_proposal(sess, day, s, use_llm=False)
        assert prop_before.decision == "DOWNGRADE"
        assert prop_before.proposed_session is not None
        assert prop_before.proposed_session.upload_allowed is False

        # 时序 B：先出日报再调课，未确认草稿与时序 A 100% 一致
        rep = generate_daily(sess, day, s)
        assert rep.risk is not None and rep.risk.priority is PriorityLevel.REDUCE
        prop_after = generate_daily_proposal(sess, day, s, use_llm=False)
        assert prop_after.decision == prop_before.decision == "DOWNGRADE"
        assert prop_after.proposed_session is not None
        assert prop_after.proposed_session.upload_allowed is False

        # 用户确认减量调整后的课表 -> 解锁上传手表
        confirmed = confirm_daily_proposal(sess, prop_after.id, s, sync_garmin=False)
        assert confirmed.session is not None and confirmed.session.upload_allowed is True


def test_keep_original_blocks_p2_upload_and_no_report_gate_checks_confirmed_week(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """keep_original 在 P2/换室内时禁传，且无日报前置门禁仍校验 require_confirmed_week。"""
    from app.services import daily_coach_service as dcs
    from app.services.daily_plan_gate import evaluate_daily_plan_gate

    s = make_settings(tmp_path)
    day = dt.date(2026, 12, 13)
    with mem_session() as sess:
        upsert_standard(
            sess,
            StandardDaily(
                date=day,
                resting_heart_rate=53,
                hrv_last_night_avg=52.0,
                sleep_duration_sec=int(6.3 * 3600),
                sleep_score=58,
                body_battery_morning=56,
            ),
        )
        sess.add(
            AcwrRow(
                date=day,
                ctl_42d=50.0,
                atl_7d=80.0,
                tsb_42d=-30.0,
                acwr_42d=1.60,
                aerobic_acwr_28d=1.60,
                monotony_7d=1.2,
            )
        )
        sess.commit()

        gate = evaluate_daily_plan_gate(sess, day, s, require_confirmed_week=True)
        assert gate.blocked_reason is not None and "本周计划" in gate.blocked_reason

        mon = day - dt.timedelta(days=day.weekday())
        run_s = TrainingSession(
            id="s-keep-orig",
            date=day,
            sport=Sport.RUNNING,
            name="节奏跑 50min",
            target_hr_zone="Z3",
            duration_min=50,
            status=SessionStatus.DRAFT,
        )
        wp = WeeklyPlan(
            week_start=mon,
            days=[
                WeekPlanDay(
                    date=mon + dt.timedelta(days=i),
                    weekday=i,
                    session=run_s if (mon + dt.timedelta(days=i)) == day else None,
                )
                for i in range(7)
            ],
        )
        sess.add(
            WeeklyPlanRow(
                week_start=mon, payload=wp.model_dump(mode="json"), status="confirmed", version=1
            )
        )
        sess.commit()

        prop = generate_daily_proposal(sess, day, s, use_llm=False)
        assert prop.decision == "DOWNGRADE"
        upload_calls: list[str] = []
        monkeypatch.setattr(
            dcs, "upload_session", lambda *a, **kw: upload_calls.append("called")
        )
        kept = confirm_daily_proposal(
            sess, prop.id, s, action="keep_original", sync_garmin=True
        )
        assert kept.session is not None and kept.session.upload_allowed is False
        assert kept.garmin_upload is None and upload_calls == []


def test_daily_report_disclosures_match_final_sse_verdict(tmp_path: Path) -> None:
    """日报顶部 limitations/advisory 必须反映 sse_bridge 最终裁决，不得与旧规则打架。"""
    s = make_settings(tmp_path)
    day = dt.date(2026, 12, 10)
    with mem_session() as sess:
        for i in range(1, 29):
            d_hist = day - dt.timedelta(days=i)
            upsert_standard(
                sess,
                StandardDaily(
                    date=d_hist, resting_heart_rate=52, hrv_last_night_avg=60.0,
                    hrv_status="BALANCED", sleep_duration_sec=int(7.2 * 3600),
                    sleep_score=80, body_battery_morning=78,
                ),
            )
            if i % 4 != 0:
                sess.add(TrainingLoadRow(
                    date=d_hist, combined=50.0, aerobic_hrss=50.0,
                    strength_volume_load_kg=2000.0,
                ))
        # 当日：Garmin 字符串标成 UNBALANCED（旧规则判 P2），但实测 HRV 正常
        upsert_standard(
            sess,
            StandardDaily(
                date=day, resting_heart_rate=51, hrv_last_night_avg=61.0,
                hrv_status="UNBALANCED", sleep_duration_sec=int(7.6 * 3600),
                sleep_score=85, body_battery_morning=84,
            ),
        )
        sess.add(AcwrRow(
            date=day, ctl_42d=50.0, atl_7d=52.0, tsb_42d=-2.0,
            acwr_42d=1.04, aerobic_acwr_28d=1.04, strength_acwr_28d=1.02, monotony_7d=1.2,
        ))
        sess.commit()

        rep_p4 = generate_daily(sess, day, s)
        assert rep_p4.risk is not None
        assert rep_p4.risk.evidence["legacy_shadow"]["priority"] in ("P1", "P2")
        assert rep_p4.risk.priority in (PriorityLevel.MAINTAIN, PriorityLevel.PROGRESS)
        assert all(
            "优先级 P1" not in lim and "优先级 P2" not in lim
            for lim in rep_p4.limitations
        )
        assert not any("强制休息" in adv for adv in rep_p4.advisory)

        # 反向场景：sse_bridge 降级为 P2（ACWR 1.65）时 limitations 必须反映 P2
        acwr_row = sess.exec(select(AcwrRow).where(AcwrRow.date == day)).first()
        assert acwr_row is not None
        acwr_row.aerobic_acwr_28d = 1.65
        acwr_row.acwr_42d = 1.65
        sess.add(acwr_row)
        sess.commit()

        rep_p2 = generate_daily(sess, day, s, reuse_persisted_load=True)
        assert rep_p2.risk is not None and rep_p2.risk.priority is PriorityLevel.REDUCE
        assert any("优先级 P2" in lim for lim in rep_p2.limitations)


def test_daily_plan_gate_no_report_quality_block_and_stale_report_bypass(
    tmp_path: Path,
) -> None:
    """无日报缺关键数据拦截；sleep_retry 补齐 StandardDaily 后缓存日报不误锁。"""
    from app.db.models import DailyReportRow
    from app.domain.quality import grade as grade_q
    from app.schemas.domain import DailyReport, RiskAssessment
    from app.schemas.enums import DataState, QualityLevel
    from app.services.daily_plan_gate import evaluate_daily_plan_gate

    s = make_settings(tmp_path)
    day = dt.date(2026, 12, 14)
    mon = day - dt.timedelta(days=day.weekday())
    with mem_session() as sess:
        # (a) 无日报且无生理数据 -> 拦截
        gate_empty = evaluate_daily_plan_gate(sess, day, s)
        assert gate_empty.blocked_reason is not None
        assert "关键安全数据不足" in gate_empty.blocked_reason

        # (b) 早间缓存了数据不足的 P1 日报，随后 sleep_retry 补齐 StandardDaily
        stale_q = grade_q(day, QualityLevel.ADJUSTMENT, set())
        stale_rep = DailyReport(
            date=day,
            quality=stale_q,
            risk=RiskAssessment(
                date=day, priority=PriorityLevel.REST, data_state=DataState.FALLBACK,
                rule_version="2.3.0", decided_at=dt.datetime.now(),
            ),
        )
        sess.add(DailyReportRow(date=day, payload=stale_rep.model_dump(mode="json"), version=1))
        upsert_standard(
            sess,
            StandardDaily(
                date=day, resting_heart_rate=50, hrv_last_night_avg=68.0,
                hrv_status="BALANCED", sleep_duration_sec=int(7.6 * 3600),
                sleep_score=86, body_battery_morning=84,
            ),
        )
        run_s = TrainingSession(
            id="s-stale-ok", date=day, sport=Sport.RUNNING, name="轻松跑",
            target_hr_zone="Z2", duration_min=40, status=SessionStatus.DRAFT,
        )
        wp = WeeklyPlan(
            week_start=mon,
            days=[
                WeekPlanDay(
                    date=mon + dt.timedelta(days=i), weekday=i,
                    session=run_s if (mon + dt.timedelta(days=i)) == day else None,
                )
                for i in range(7)
            ],
        )
        sess.add(WeeklyPlanRow(
            week_start=mon, payload=wp.model_dump(mode="json"), status="confirmed", version=1,
        ))
        sess.commit()

        gate_fresh = evaluate_daily_plan_gate(sess, day, s, require_confirmed_week=True)
        assert gate_fresh.blocked_reason is None
        assert gate_fresh.force_recovery_day is False


def test_live_gate_forwards_night_shift_alcohol_and_spo2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """无日报走 _evaluate_live_gate 时，必须透传夜班/饮酒/SpO2 上下文至 evaluate_day_for_host。"""
    import app.services.daily_plan_gate as gate_mod

    s = make_settings(tmp_path)
    day = dt.date(2026, 12, 14)
    mon = day - dt.timedelta(days=day.weekday())
    with mem_session() as sess:
        upsert_standard(
            sess,
            StandardDaily(
                date=day, resting_heart_rate=52, hrv_last_night_avg=62.0,
                sleep_duration_sec=int(7.5 * 3600), sleep_score=84, body_battery_morning=80,
            ),
        )
        wp = WeeklyPlan(
            week_start=mon,
            days=[
                WeekPlanDay(
                    date=mon + dt.timedelta(days=i), weekday=i,
                    is_night_shift=((mon + dt.timedelta(days=i)) == day - dt.timedelta(days=1)),
                    session=None,
                )
                for i in range(7)
            ],
        )
        sess.add(WeeklyPlanRow(
            week_start=mon, payload=wp.model_dump(mode="json"), status="confirmed", version=1,
        ))
        sess.commit()

        monkeypatch.setattr(
            gate_mod,
            "load_daily_lifestyle",
            lambda *_a, **_kw: {
                "night_shift_today": False,
                "night_shift_prev": True,
                "alcohol_prev": True,
                "spo2_lowest": 79,
            },
        )
        captured: dict = {}
        orig_eval = gate_mod.evaluate_day_for_host

        def spy_eval(*args, **kwargs):
            captured.update(kwargs)
            return orig_eval(*args, **kwargs)

        monkeypatch.setattr(gate_mod, "evaluate_day_for_host", spy_eval)
        gate_mod.evaluate_daily_plan_gate(sess, day, s)
        assert captured["is_night_shift_yesterday"] is True
        assert captured["alcohol_prev"] is True
        assert captured["spo2_lowest"] == 79


def test_realtime_weather_cold_snow_indoor_and_high_temp_advisory_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """当日仅调 adapter.current()（禁回退 daily）；低温/降雪切 indoorCardio，高温仅提示。"""
    from app.adapters.weather import LocationInfo, WeatherAdapter, WeatherResult
    from app.domain.environment_rules import ConstraintKind, evaluate_environment
    from app.services import daily_coach_service as dc_svc
    from app.services.environment_service import fetch_environment
    from app.storage.environment_store import upsert_environment
    from app.storage.standard_store import upsert_standard

    pem = tmp_path / "qweather.pem"
    pem.write_text("dummy-key", encoding="utf-8")
    s = make_settings(
        tmp_path,
        qweather_api_host="test.qweatherapi.com",
        qweather_jwt_kid="kid",
        qweather_jwt_iss="iss",
        qweather_jwt_sub="sub",
        qweather_private_key_path=pem,
    )
    today = dt.date.today()
    mon = today - dt.timedelta(days=today.weekday())

    calls = {"current": 0, "daily": 0}
    current_payload: dict = {"data": {"now": {"temp": "2.0", "text": "多云"}}, "available": True}

    def fake_resolve(self, _loc=None):
        return LocationInfo(location_id="loc1", name="测试区", lat="30.5", lon="117.0")

    def fake_current(self, _lat, _lon):
        calls["current"] += 1
        return WeatherResult(
            available=bool(current_payload["available"]),
            data=dict(current_payload["data"]),
        )

    def fake_daily(self, _lat, _lon, days=10):
        calls["daily"] += 1
        raise AssertionError("当日严禁调用 adapter.daily() 未来预报")

    monkeypatch.setattr(WeatherAdapter, "resolve_training_location", fake_resolve)
    monkeypatch.setattr(WeatherAdapter, "current", fake_current)
    monkeypatch.setattr(WeatherAdapter, "daily", fake_daily)

    with mem_session() as sess:
        # 1. 即使 current() 不可用，当日也严禁回退调用 daily()
        current_payload["available"] = False
        env_unavail = fetch_environment(sess, today, s)
        assert env_unavail.available is False
        assert calls["current"] == 1
        assert calls["daily"] == 0

        # 准备今日健康基线（常态维持区间）+ 原定室外跑步课表
        upsert_standard(
            sess,
            StandardDaily(
                date=today,
                resting_heart_rate=52,
                hrv_last_night_avg=62.0,
                sleep_duration_sec=int(7.2 * 3600),
                sleep_score=74,
                body_battery_morning=70,
            ),
        )
        run_today = TrainingSession(
            id=f"s-run-{today.isoformat()}",
            date=today,
            sport=Sport.RUNNING,
            name="有氧轻松跑 45min",
            target_hr_zone="Z2",
            duration_min=45,
        )
        wp = WeeklyPlan(
            week_start=mon,
            days=[
                WeekPlanDay(
                    date=mon + dt.timedelta(days=i),
                    weekday=i,
                    session=run_today if (mon + dt.timedelta(days=i)) == today else None,
                )
                for i in range(7)
            ],
        )
        sess.add(
            WeeklyPlanRow(
                week_start=mon, payload=wp.model_dump(mode="json"), status="confirmed", version=1
            )
        )
        sess.commit()

        # 2. 07:30 实时多云 2.0℃ -> 懒加载 current() 并切换为 indoorCardio
        current_payload["available"] = True
        current_payload["data"] = {"now": {"temp": "2.0", "text": "多云"}}
        prop_cold = dc_svc.generate_daily_proposal(sess, today, s, use_llm=False)
        assert calls["daily"] == 0
        assert prop_cold.decision == CD.WEATHER_SWAP.value
        assert prop_cold.proposed_session is not None
        assert prop_cold.proposed_session.sport is Sport.INDOOR_CARDIO

        # 3. 实时降雪 6.0℃ -> 现拉 current() 并切换为 indoorCardio
        current_payload["data"] = {"now": {"temp": "6.0", "text": "小雪"}}
        prop_snow = dc_svc.generate_daily_proposal(sess, today, s, use_llm=False)
        assert prop_snow.decision == CD.WEATHER_SWAP.value
        assert prop_snow.proposed_session is not None
        assert prop_snow.proposed_session.sport is Sport.INDOOR_CARDIO

        # 4. 实时高温 35.0℃ -> 仅 TEMP_HIGH_ADVISORY 生活提示，维持原跑步课表
        current_payload["data"] = {"now": {"temp": "35.0", "text": "晴"}}
        env_dec = evaluate_environment(
            temp_c=35.0, is_rain=False, is_snow=False, weather_available=True
        )
        assert env_dec.indoor_required is False
        assert [c.kind for c in env_dec.constraints] == [ConstraintKind.TEMP_HIGH_ADVISORY]

        prop_hot = dc_svc.generate_daily_proposal(sess, today, s, use_llm=False)
        assert prop_hot.decision == CD.MAINTAIN.value
        assert prop_hot.proposed_session is not None
        assert prop_hot.proposed_session.sport is Sport.RUNNING
        assert calls["daily"] == 0

        # 5. 缓存已有 available=True, temp_c=15.0 时，再次 generate_daily_proposal(today)
        #    仍必须现拉 adapter.current()（2.0℃）并切 WEATHER_SWAP + indoorCardio
        stale_env = fetch_environment(sess, today, s).model_copy(
            update={"temp_c": 15.0, "weather_text": "多云", "is_snow": False, "is_rain": False}
        )
        upsert_environment(sess, stale_env)
        current_payload["data"] = {"now": {"temp": "2.0", "text": "阴"}}
        before_calls = calls["current"]
        prop_refreshed = dc_svc.generate_daily_proposal(sess, today, s, use_llm=False)
        assert calls["current"] == before_calls + 1
        assert prop_refreshed.decision == CD.WEATHER_SWAP.value
        assert prop_refreshed.proposed_session is not None
        assert prop_refreshed.proposed_session.sport is Sport.INDOOR_CARDIO
        assert calls["daily"] == 0


def test_sync_and_daily_generate_refresh_unconfirmed_proposal(
    tmp_path: Path, monkeypatch
) -> None:
    """v5.0.5: sync 与 daily/generate 联动刷新当日实时天气与未确认建议课表。"""
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from app.adapters.weather import LocationInfo, WeatherAdapter, WeatherResult
    from app.db.models import DailyPlanProposalRow, WeeklyPlanRow
    from app.db.session import get_session
    from app.domain.dates import local_today
    from app.main import app
    from app.schemas.api import WeeklyPlan, WeekPlanDay
    from app.services import daily_coach_service as dc_svc
    from app.services.report_service import generate_daily
    from app.storage.standard_store import upsert_standard

    pem = tmp_path / "qweather.pem"
    pem.write_text("dummy-key", encoding="utf-8")
    s = make_settings(
        tmp_path,
        qweather_api_host="test.qweatherapi.com",
        qweather_jwt_kid="kid",
        qweather_jwt_iss="iss",
        qweather_jwt_sub="sub",
        qweather_private_key_path=pem,
    )
    today = local_today(s)
    mon = today - dt.timedelta(days=today.weekday())
    temp_box = {"temp": "15.0", "text": "晴"}

    monkeypatch.setattr(
        WeatherAdapter,
        "resolve_training_location",
        lambda self, _loc=None: LocationInfo(
            location_id="loc1", name="测试区", lat="30.5", lon="117.0"
        ),
    )
    monkeypatch.setattr(
        WeatherAdapter,
        "current",
        lambda self, _lat, _lon: WeatherResult(
            available=True, data={"now": {"temp": temp_box["temp"], "text": temp_box["text"]}}
        ),
    )
    monkeypatch.setattr(
        WeatherAdapter,
        "daily",
        lambda self, _lat, _lon, days=10: (_ for _ in ()).throw(
            AssertionError("当日严禁调用 adapter.daily()")
        ),
    )
    monkeypatch.setattr("app.api.ops.get_settings", lambda: s)
    monkeypatch.setattr("app.api.reports.get_settings", lambda: s)

    from sqlmodel import Session, SQLModel, create_engine

    engine = create_engine(s.sqlite_url, connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)

    with Session(engine) as sess:
        upsert_standard(
            sess,
            StandardDaily(
                date=today,
                resting_heart_rate=52,
                hrv_last_night_avg=62.0,
                sleep_duration_sec=int(7.2 * 3600),
                sleep_score=76,
                body_battery_morning=74,
            ),
        )
        run_today = TrainingSession(
            id=f"s-run-{today.isoformat()}",
            date=today,
            sport=Sport.RUNNING,
            name="有氧轻松跑 45min",
            target_hr_zone="Z2",
            duration_min=45,
        )
        wp = WeeklyPlan(
            week_start=mon,
            days=[
                WeekPlanDay(
                    date=mon + dt.timedelta(days=i),
                    weekday=i,
                    session=run_today if (mon + dt.timedelta(days=i)) == today else None,
                )
                for i in range(7)
            ],
        )
        sess.add(
            WeeklyPlanRow(
                week_start=mon, payload=wp.model_dump(mode="json"), status="confirmed", version=1
            )
        )
        sess.commit()

        def _fake_run_daily(session, target, settings, refresh=False):
            fake_sync = SimpleNamespace(status="ok", written=1, skipped=0, missing=0, errors=[])
            return fake_sync, generate_daily(session, target, settings)

        monkeypatch.setattr("app.api.ops.run_daily", _fake_run_daily)
        app.dependency_overrides[get_session] = lambda: sess
        try:
            client = TestClient(app)
            # 1) POST /api/reports/daily/generate 在 2.0℃ 实况下自动刷新为 WEATHER_SWAP
            temp_box["temp"] = "2.0"
            r1 = client.post(f"/api/reports/daily/generate?date={today.isoformat()}")
            assert r1.status_code == 200
            p1 = dc_svc.get_daily_proposal(sess, today)
            assert p1 is not None and p1.decision == CD.WEATHER_SWAP.value
            assert (
                p1.proposed_session is not None
                and p1.proposed_session.sport is Sport.INDOOR_CARDIO
            )

            # 2) POST /api/ops/sync 在 18.0℃ 实况下自动刷新未确认建议课表为 MAINTAIN + RUNNING
            temp_box["temp"] = "18.0"
            r2 = client.post(
                "/api/ops/sync",
                json={"mode": "incremental", "date": today.isoformat(), "refresh": True},
            )
            assert r2.status_code == 200
            p2 = dc_svc.get_daily_proposal(sess, today)
            assert p2 is not None and p2.decision == CD.MAINTAIN.value
            assert p2.proposed_session is not None and p2.proposed_session.sport is Sport.RUNNING

            # 3) 若建议已 confirmed，不再覆盖
            row = sess.get(DailyPlanProposalRow, p2.id)
            assert row is not None
            row.status = "confirmed"
            sess.add(row)
            sess.commit()
            temp_box["temp"] = "1.0"
            r3 = client.post(f"/api/reports/daily/generate?date={today.isoformat()}")
            assert r3.status_code == 200
            p3 = dc_svc.get_daily_proposal(sess, today)
            assert p3 is not None and p3.id == p2.id and p3.status == "confirmed"
        finally:
            app.dependency_overrides.clear()
