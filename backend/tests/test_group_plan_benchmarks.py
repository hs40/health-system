"""周计划安全规则、处方步骤/Venu3/状态机、12+1周滚动与基准、每日教练流与日报进展回归测试。"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlmodel import Session, SQLModel, create_engine, select

from app.api.coach import create_benchmark, get_benchmarks
from app.db.models import (
    DailyPlanProposalRow,
    DailyReportRow,
    TrainingLoadRow,
    TrainingSessionRow,
    WeeklyPlanRow,
)
from app.db.session import get_session
from app.domain.capability import summarize_history
from app.domain.indoor_cardio import (
    build_no_equipment_indoor_cardio,
    has_forbidden_cardio_equipment,
)
from app.domain.load import hr_mod
from app.domain.load.hr import ZONE_BANDS
from app.domain.plan12w_templates import (
    _LOAD_FACTORS,
    WeekSchedulingSignals,
    _session_strength,
    build_macro_weeks,
    build_week_days_template,
    build_week_days_with_outcome,
)
from app.domain.plan_rules import ConflictSeverity, ConflictType, check_plan, has_hard_block
from app.domain.prescription import estimate_duration_sec, fallback_steps, to_garmin_workout
from app.domain.quality import grade
from app.domain.risk import RiskInput, evaluate
from app.domain.season_policy import Season, build_season_policy, get_season_policy
from app.domain.strength.assessment import (
    build_recommended_test_workouts,
    evaluate_field_benchmarks,
)
from app.domain.strength_templates import build_strength_session
from app.domain.training_profile import DEFAULT_GOAL_WEIGHTS, TrainingProfile
from app.errors import AppError
from app.main import app as fastapi_app
from app.schemas.api import (
    BenchmarkCreateRequest,
    DailyProposalConfirmRequest,
    Plan12Week,
    Plan12WeekItem,
    WeeklyPlan,
)
from app.schemas.domain import (
    DailyReport,
    DataQualityReport,
    RiskAssessment,
    StandardDaily,
    StrengthSet,
    TrainingLoad,
    TrainingSession,
    WeekPlanDay,
)
from app.schemas.enums import (
    DataState,
    ErrorCode,
    PriorityLevel,
    QualityGrade,
    QualityLevel,
    SessionStatus,
    Sport,
    TaskStatus,
    TaskType,
)
from app.services import training_service as ts_svc
from app.services.benchmark_service import auto_derive_benchmarks, schedule_benchmark_test_workout
from app.services.capability_service import assess_athlete_capability
from app.services.daily_coach_service import (
    confirm_daily_proposal,
    generate_daily_proposal,
    get_daily_proposal,
)
from app.services.dingtalk_service import build_daily_markdown, push_daily_report
from app.services.plan12w_service import (
    generate_plan12w,
    latest_confirmed_weekly_plan,
    update_plan12w_schedule,
)
from app.services.plan_service import (
    _complete_steps,
    confirm_weekly_plan,
    generate_weekly_plan,
    latest_weekly_plan,
    save_weekly_plan,
    sync_weekly_plan_to_garmin,
    unlock_weekly_plan,
)
from app.services.plan_upload import upload_session
from app.services.report_service import generate_daily
from app.services.reports.goal_progress import load_goal_progress
from app.storage import raw_store, task_state
from app.storage.activity_source import ActivityRef, FitMessages
from app.storage.config_store import effective_training_profile
from app.storage.derived_store import upsert_load
from app.storage.standard_store import upsert_standard
from tests.conftest import make_settings, mem_session

MON = dt.date(2026, 10, 12)
D_P = dt.date(2026, 10, 14)
D_DEC = dt.date(2026, 12, 3)
GOAL_KEYS = ["cardio", "fatLossMuscle", "flexibility", "muscleEndurance", "maxStrength"]


def _ts(day: dt.date = D_P, **kw) -> TrainingSession:
    base = dict(id=f"s-{day.isoformat()}", date=day, sport=Sport.RUNNING,
        name="轻松跑", target_hr_zone="Z2", duration_min=40, status=SessionStatus.DRAFT)
    base.update(kw)
    return TrainingSession(**base)


def _week(sessions: dict[int, TrainingSession], nights: set[int] | None = None, mon: dt.date = MON):
    ns = nights or set()
    return [WeekPlanDay(date=mon + dt.timedelta(days=i), weekday=i, session=sessions.get(i),
            is_night_shift=i in ns)
        for i in range(7)]


def _std_row(day: dt.date, **kw) -> StandardDaily:
    base = dict(date=day, resting_heart_rate=50, max_heart_rate=180,
        hrv_last_night_avg=60.0, hrv_status="BALANCED",
        sleep_duration_sec=8 * 3600, sleep_score=80, steps=8000, body_battery_wake=70,
        body_battery_morning=78)
    base.update(kw)
    return StandardDaily(**base)


# ============================================================
# 1. 周计划安全规则（plan_rules）
# ============================================================
def test_plan_rules_conflicts_guardrails_and_serialization() -> None:
    d_gap = _week({2: _ts(MON + dt.timedelta(days=2), target_hr_zone="Z4", name="间歇跑"),
        3: _ts(MON + dt.timedelta(days=3), target_hr_zone="Z4", name="节奏跑")})
    gaps = [c for c in check_plan(d_gap) if c.type is ConflictType.RECOVERY_GAP]
    assert len(gaps) == 1 and gaps[0].severity is ConflictSeverity.BLOCK and gaps[0].hard_block
    assert set(gaps[0].days) == {
        (MON + dt.timedelta(days=2)).isoformat(), (MON + dt.timedelta(days=3)).isoformat()}
    d_easy = _week({0: _ts(MON), 1: _ts(MON + dt.timedelta(days=1))})
    assert [c for c in check_plan(d_easy) if c.type is ConflictType.RECOVERY_GAP] == []
    d_3h = _week({i: _ts(
        MON + dt.timedelta(days=i), target_hr_zone="Z3", name=f"训练{i}") for i in (0, 1, 2)})
    c3 = [c for c in check_plan(d_3h) if c.type is ConflictType.RECOVERY_GAP]
    assert any(c.hard_block for c in c3)
    assert {MON.isoformat(), (MON + dt.timedelta(days=2)).isoformat()} <= set(c3[0].days)
    d_ns4 = _week(
        {3: _ts(MON + dt.timedelta(days=3), target_hr_zone="Z4", name="间歇跑")}, nights={2})
    ns4 = [c for c in check_plan(d_ns4) if c.type is ConflictType.NIGHT_SHIFT]
    assert len(ns4) == 1 and ns4[0].hard_block and has_hard_block(check_plan(d_ns4))
    assert not has_hard_block([])
    assert ns4[0].days == [
        (MON + dt.timedelta(days=2)).isoformat(), (MON + dt.timedelta(days=3)).isoformat()]
    pl = ns4[0].to_dict()
    assert set(pl) == {"days", "kind", "severity", "hard_block", "message", "source"}
    assert (pl["kind"], pl["severity"], pl["hard_block"], pl["source"]
    ) == ("night_shift", "block", True, "rule")
    assert isinstance(pl["message"], str) and pl["message"]
    ns2 = [c for c in check_plan(_week(
        {3: _ts(MON + dt.timedelta(days=3))}, nights={2})) if c.type is ConflictType.NIGHT_SHIFT]
    assert len(ns2) == 1 and not ns2[0].hard_block and ns2[0].severity is ConflictSeverity.INFO
    sp = [c for c in check_plan(_week({0: _ts(MON, target_hr_zone="Z1", duration_min=20),
        5: _ts(MON + dt.timedelta(days=5), duration_min=180, name="长距离"),
    })) if c.type is ConflictType.LOAD_SPIKE]
    assert sp and any(c.hard_block for c in sp)
    bal = _week({0: _ts(MON, duration_min=40),
        2: _ts(MON + dt.timedelta(days=2), target_hr_zone="Z4", duration_min=45),
        4: _ts(MON + dt.timedelta(days=4), duration_min=40),
        5: _ts(MON + dt.timedelta(days=5), duration_min=70)})
    assert [c for c in check_plan(bal) if c.hard_block] == []
    st = [StrengthSet(exercise="深蹲", sets=5, reps=5, load_kg=8.0, rest_sec=75)]
    sc = [c for c in check_plan(_week({
        0: _ts(MON, sport=Sport.STRENGTH, target_hr_zone=None, strength=st, name="力量A"), 1: _ts(
            MON + dt.timedelta(days=1), sport=Sport.STRENGTH, target_hr_zone=None, strength=st,
            name="力量B")})) if c.type is ConflictType.SPORT_CONFLICT]
    assert len(sc) == 1 and sc[0].severity is ConflictSeverity.BLOCK and sc[0].hard_block
    hi_str = check_plan(_week({0: _ts(MON, target_hr_zone="Z3", name="间歇跑"),
        1: _ts(MON + dt.timedelta(days=1), sport=Sport.STRENGTH, strength=st, name="力量A")}))
    assert any("禁止紧接力量" in c.message for c in hi_str if c.hard_block)
    ok_str = check_plan(_week({0: _ts(MON, target_hr_zone="Z2"),
        1: _ts(MON + dt.timedelta(days=1), sport=Sport.STRENGTH, strength=st, name="力量A")}))
    assert [c for c in ok_str if c.hard_block] == []


# ============================================================
# 2. 处方步骤补全、Venu 3 协议、原位上传与任务状态机
# ============================================================
@pytest.mark.parametrize(("sp", "nm"), [(Sport.RUNNING, "轻松有氧跑"),
        (Sport.INDOOR_CARDIO, "室内单车"), (Sport.STRENGTH, "全身力量")])
def test_complete_steps_all_sports(sp: Sport, nm: str) -> None:
    ts = _complete_steps(_ts(dt.date(2026, 10, 19), sport=sp, name=nm))
    assert ts.warmup and ts.main and ts.cooldown
    assert all(isinstance(s.get("name"), str) and s["name"] for b in (
        ts.warmup, ts.main, ts.cooldown) for s in b)


def test_prescription_steps_venu3_upload_and_task_state(tmp_path: Path, monkeypatch) -> None:
    d19 = dt.date(2026, 10, 19)
    ts40 = _complete_steps(_ts(d19, duration_min=40))
    tot = sum(int(s.get("duration_sec") or 0) for b in (
        ts40.warmup, ts40.main, ts40.cooldown) for s in b)
    assert ts40.warmup and ts40.main and ts40.cooldown and abs(tot - 2400) <= 90 and ts40.rationale
    assert [s.get("hr_zone") for s in _complete_steps(_ts(
        d19, target_hr_zone="Z4")).main if s.get("hr_zone") is not None] == [4]
    ts_str = _complete_steps(_ts(d19, sport=Sport.STRENGTH, name="全身力量", target_hr_zone=None))
    assert ts_str.strength
    assert all(x.sets > 0 and x.reps > 0 and x.load_kg is None and x.rest_sec > 0
        for x in ts_str.strength)
    ts_nd = _complete_steps(_ts(d19, duration_min=None))
    assert ts_nd.warmup and ts_nd.main and ts_nd.cooldown
    kept = _complete_steps(_ts(d19, name="间歇", target_hr_zone="Z5", duration_min=30, warmup=[{
        "name": "LLM 热身", "duration_sec": 120}], main=[{
            "name": "LLM 主项", "duration_sec": 1500, "hr_zone": 5}], cooldown=[{
                "name": "LLM 放松", "duration_sec": 180}]))
    assert [s["name"] for s in kept.main] == ["LLM 主项"] and kept.main[0]["duration_sec"] == 1500
    part = _complete_steps(_ts(d19, name="节奏跑", target_hr_zone="Z3", duration_min=45, main=[{
        "name": "LLM 主项", "duration_sec": 2000, "hr_zone": 3}]))
    assert [s["name"] for s in part.main] == ["LLM 主项"] and part.warmup and part.cooldown
    assert _complete_steps(_ts(d19, target_hr_zone="Z3")).main[0]["hr_zone"] == 3
    for bad_z in (None, "Z9", "abc"):
        assert _complete_steps(_ts(d19, target_hr_zone=bad_z)).main[0].get("hr_zone") is None
    # 处方构建 & Venu 3 RepeatGroupDTO / 自定义 bpm / 运动类型映射
    base_s = _ts(D_P, duration_min=None, warmup=[{"name": "热身", "duration_sec": 300}],
        main=[{"name": "主项", "duration_sec": 1800, "hr_zone": 2}],
        cooldown=[{"name": "放松", "duration_sec": 300}])
    assert estimate_duration_sec(base_s) == 2400
    assert estimate_duration_sec(base_s.model_copy(update={"duration_min": 45})) == 2700
    w = to_garmin_workout(base_s)
    steps = w["workoutSegments"][0]["workoutSteps"]
    assert w["workoutName"] == "轻松跑" and w["sportType"]["sportTypeId"] == 1
    assert w["estimatedDurationInSecs"] == 2400
    assert [s["stepType"]["stepTypeKey"] for s in steps] == ["warmup", "main", "cooldown"]
    assert steps[1]["targetType"]["workoutTargetTypeKey"] == "heart.rate.zone"
    assert steps[1]["zoneNumber"] == 2 and steps[1]["endCondition"]["conditionTypeKey"] == "time"
    assert steps[1]["endConditionValue"] == 1800.0
    m_dist = to_garmin_workout(base_s.model_copy(update={"main": [{
        "name": "5K", "distance_m": 5000}]}))["workoutSegments"][0]["workoutSteps"][1]
    assert m_dist["endCondition"]["conditionTypeKey"] == "distance"
    assert m_dist["endConditionValue"] == 5000.0
    assert len(to_garmin_workout(base_s.model_copy(update={
        "warmup": [], "main": [], "cooldown": []}))["workoutSegments"][0]["workoutSteps"]) == 1
    w_str = to_garmin_workout(base_s.model_copy(update={"sport": Sport.STRENGTH}))
    w_ic = to_garmin_workout(base_s.model_copy(update={"sport": Sport.INDOOR_CARDIO}))
    assert w_str["sportType"]["sportTypeId"] == 5 and w_ic["sportType"]["sportTypeId"] == 6
    d4 = dt.date(2026, 12, 4)
    iv = _ts(d4, duration_min=None, name="5×5min @140~152 间歇跑", target_hr_zone="Z3",
        warmup=[{"name": "热身慢跑", "duration_sec": 300}], main=[{"repeat": 5, "steps": [
                {"kind": "interval", "name": "间歇快跑", "duration_sec": 300, "hr_low": 140,
                    "hr_high": 152},
                {"kind": "recovery", "name": "慢跑恢复", "duration_sec": 120, "hr_zone": 2}]}],
        cooldown=[{"name": "拉伸冷身", "duration_sec": 300}])
    assert estimate_duration_sec(iv) == 300 + 5 * 420 + 300
    rep = to_garmin_workout(iv)["workoutSegments"][0]["workoutSteps"][1]
    fast = rep["workoutSteps"][0]
    assert rep["type"] == "RepeatGroupDTO" and rep["numberOfIterations"] == 5
    assert fast["targetValueOne"] == 140.0 and fast["targetValueTwo"] == 152.0
    assert "zoneNumber" not in fast
    assert to_garmin_workout(_ts(d4, sport=Sport.MOBILITY, main=[{
        "name": "髋胸椎柔韧拉伸", "duration_sec": 1800
    }]))["sportType"]["sportTypeKey"] == "cardio_training"
    ws_str = to_garmin_workout(_ts(d4, sport=Sport.STRENGTH,
        strength=[StrengthSet(exercise="高脚杯深蹲", sets=3, reps=10, load_kg=9.5, rest_sec=60)]))
    assert ws_str["sportType"]["sportTypeId"] == 5
    assert "9.5kg" in ws_str["workoutSegments"][0]["workoutSteps"][0]["description"]
    # 原位覆盖上传 & 任务状态机
    calls: list[tuple[str, object]] = []

    class _FakeGarmin:
        def __init__(self, _s):
            pass

        def upload_workout(self, pl):
            calls.append(("upload", pl["workoutName"]))
            return 777

        def update_workout(self, wid, pl):
            calls.append(("update", (wid, pl["workoutName"])))
            return wid

        def delete_workout(self, _wid):
            raise AssertionError("禁止删旧课")

        def schedule_workout(self, _wid, _day):
            raise AssertionError("禁止排日历")
    monkeypatch.setattr("app.services.plan_upload.GarminAdapter", _FakeGarmin)
    s_cfg = make_settings(tmp_path)
    with mem_session() as sess:
        ts_u = _ts(
            d4, id=f"session-{d4.isoformat()}", duration_min=30, status=SessionStatus.CONFIRMED)
        sess.add(TrainingSessionRow(id=ts_u.id, date=d4, sport=ts_u.sport.value, name=ts_u.name,
            payload=ts_u.model_dump(mode="json"), status="confirmed"))
        sess.commit()
        r1 = upload_session(sess, ts_u.id, s_cfg, schedule=False)
        assert r1.status == "uploaded" and r1.garmin_workout_id == 777
        assert calls[-1] == ("upload", "1204-轻松跑")
        row = sess.get(TrainingSessionRow, ts_u.id)
        assert row is not None
        ts2 = ts_u.model_copy(update={"name": "调整有氧轻松跑 25min"})
        row.name, row.payload = ts2.name, ts2.model_dump(mode="json")
        sess.add(row)
        sess.commit()
        r2 = upload_session(sess, ts_u.id, s_cfg, schedule=False, force_update=True)
        assert r2.status == "uploaded" and r2.garmin_workout_id == 777
        assert calls[-1] == ("update", (777, "调整1204-有氧轻松跑 25min"))
        k1 = task_state.begin(sess, TaskType.PLAN_UPLOAD, "k1")
        task_state.finish(sess, k1.id, TaskStatus.SUCCESS)
        k1b = task_state.begin(sess, TaskType.PLAN_UPLOAD, "k1")
        assert k1b.id == k1.id and k1b.attempts == 2 and task_state.may_retry(sess, "k1")[0] is True
        task_state.finish(sess, k1b.id, TaskStatus.SUCCESS)
        ok_s, rsn_s = task_state.may_retry(sess, "k1")
        assert ok_s is False and "已完成" in rsn_s
        k2 = task_state.begin(sess, TaskType.PLAN_UPLOAD, "k2")
        task_state.finish(sess, k2.id, TaskStatus.UNKNOWN)
        ok_u, rsn_u = task_state.may_retry(sess, "k2")
        assert ok_u is False and "回读" in rsn_u
        k3 = task_state.begin(sess, TaskType.PLAN_UPLOAD, "k3")
        task_state.finish(sess, k3.id, TaskStatus.FAILED)
        assert task_state.may_retry(sess, "k3")[0] is True
        with pytest.raises(KeyError):
            task_state.finish(sess, "nope", TaskStatus.SUCCESS)


# ============================================================
# 3. 能力评估、四季权重/RAMP/单杠、12+1 周滚动与 v4.5 契约
# ============================================================
def _seed_cap_history(sess: Session, settings, days: int = 35) -> None:
    act_dir = settings.raw_data_dir / "garmin" / "activities"
    act_dir.mkdir(parents=True, exist_ok=True)
    for i in range(days):
        d = D_DEC - dt.timedelta(days=i)
        upsert_standard(sess, _std_row(d, resting_heart_rate=52, hrv_last_night_avg=58.0,
                sleep_duration_sec=int(7.5 * 3600), weight_kg=70.0))
        lv = 45.0 if i % 2 == 0 else 0.0
        sess.add(TrainingLoadRow(date=d, by_sport={"running": lv} if lv else {}, combined=lv,
            method="mixed_banister_strength_v2"))
        if i % 4 == 0:
            (act_dir / f"{d.isoformat()}.json").write_text(json.dumps([{
                    "activityId": 10000 + i, "activityType": {"typeKey": "running"},
                    "duration": 2700, "distance": 7500, "averageHR": 144}]), encoding="utf-8")
        elif i % 4 == 2:
            (act_dir / f"{d.isoformat()}.json").write_text(json.dumps([{
                    "activityId": 20000 + i, "activityType": {"typeKey": "strength_training"},
                    "duration": 2400, "summarizedExerciseSets": [{
                        "category": "SQUAT", "subCategory": "GOBLET_SQUAT", "sets": 3}]}]),
                encoding="utf-8")
    sess.commit()


def test_capability_season_policy_v4_and_plan12w_templates(tmp_path: Path, monkeypatch) -> None:
    dailies = [StandardDaily(date=D_DEC - dt.timedelta(days=i), resting_heart_rate=50 + (i % 3)
    ) for i in range(30)]
    acts = {D_DEC - dt.timedelta(days=2): [{
            "activityId": "secret-id-123", "activityType": {"typeKey": "running"}, "duration": 3000,
            "distance": 9000, "averageHR": 146}], D_DEC - dt.timedelta(days=120): [{
            "activityId": "old-peak-999", "activityType": {"typeKey": "running"}, "duration": 4200,
            "distance": 14000, "averageHR": 152}]}
    summ = summarize_history(dailies, acts, {D_DEC - dt.timedelta(days=2): 60.0}, as_of=D_DEC)
    dumped = json.dumps(summ)
    assert "secret-id-123" not in dumped and "old-peak-999" not in dumped
    assert summ["recent"]["running"]["count"] == 1
    assert summ["all_time_peaks"]["longest_run_km"] == 14.0
    # v4.2 确定性能力快照，不调用 LLM
    s_llm = make_settings(tmp_path, llm_api_key=SecretStr("sk-test"))
    with mem_session() as sess:
        _seed_cap_history(sess, s_llm)
        def _no_llm(*_a, **_kw):
            raise AssertionError("no llm")
        monkeypatch.setattr("app.adapters.llm.LlmAdapter.chat_json", _no_llm)
        prof = assess_athlete_capability(sess, s_llm, as_of=D_DEC)
        assert prof.model_used == "deterministic_v42"
        assert prof.ai_assessment["source"] == "deterministic_v42"
        assert prof.id.startswith("snapshot-")
        assert {"muscle_weekly_sets_8w", "season_weights"} <= set(prof.metrics_summary["load_v3"])
        prof2 = assess_athlete_capability(sess, s_llm, as_of=D_DEC)
        assert prof2.model_used == "deterministic_v42" and prof2.version == 1
    # 四季权重守恒、12+1 周系数、最大力量/单杠 Stage 1、RAMP 热身禁静拉、室内 5 模式、HIEE 上限
    pols = [build_season_policy(dt.date(2026, 1, 15), override=s
    ) for s in (Season.WINTER, Season.SPRING, Season.SUMMER, Season.AUTUMN)]
    assert all(pytest.approx(sum(p.goal_weights.values()), abs=1e-9
    ) == 1.0 and p.goal_weights["flexibility"] == 0.18 for p in pols)
    for k, v in DEFAULT_GOAL_WEIGHTS.items():
        assert pytest.approx(sum(p.goal_weights[k] for p in pols) / 4.0, abs=1e-9) == v
    w_mon = dt.date(2026, 12, 7)
    macro = build_macro_weeks(w_mon)
    assert len(macro) == 13 and macro[11]["target_load_factor"] == 0.68
    assert macro[11]["evaluation_due"] is True
    assert macro[12]["phase"] == "transition" and macro[12]["target_load_factor"] == 0.50
    assert (_LOAD_FACTORS[11], _LOAD_FACTORS[12]) == (0.68, 0.50)
    tp = TrainingProfile()
    assert (tp.age, tp.sex, tp.pullup_stage, tp.pullup_hang_sec) == (40, "male", 1, 25)
    ts_max = _session_strength(w_mon, "peak", tp, focus_max=True, load_factor=1.20)
    mains = [x for x in (ts_max.strength or []) if all(k not in x.exercise for k in (
        "死挂", "滑地", "抗旋"))]
    assert mains and all(x.reps <= 6 and x.rest_sec >= 120 for x in mains)
    assert any("25s" in x.exercise or "死挂" in x.exercise for x in (ts_max.strength or []))
    assert all("核心平板支撑/死虫交替" not in x.exercise for x in (ts_max.strength or []))
    for ph in ("base", "build", "peak", "deload", "transition"):
        ds = build_week_days_template(w_mon, phase=ph, sessions_target=5, profile=tp)
        sp_set = {d.session.sport for d in ds if d.session}
        assert Sport.STRENGTH in sp_set
        assert (Sport.RUNNING in sp_set or Sport.INDOOR_CARDIO in sp_set)
        for d in ds:
            if d.session:
                for w in d.session.warmup:
                    assert "静态拉伸" not in w["name"] and "静力拉伸" not in w["name"]
                assert d.session.cooldown
    ws_f, _, cs_f = fallback_steps(_ts(w_mon, duration_min=45))
    assert all("静力拉伸" not in x["name"] and "静态拉伸" not in x["name"] for x in ws_f)
    assert any("拉伸" in x["name"] for x in cs_f)
    for kw in [dict(duration_min=30, easy_only=True, target_zone="Z2"), dict(
            duration_min=42, target_zone="Z2"), dict(
                duration_min=45, target_zone="Z3", mode_hint="fartlek_esd"), dict(
                    duration_min=45, target_zone="Z4", mode_hint="hiit_esd"), dict(
                        duration_min=52, target_zone="Z2", mode_hint="long_indoor")]:
        assert not has_forbidden_cardio_equipment(build_no_equipment_indoor_cardio(
            w_mon, profile=tp, **kw))
    hiee = check_plan(_week({i: _ts(
        w_mon + dt.timedelta(days=i), target_hr_zone="Z4", duration_min=45, name=f"Z4 {i}"
    ) for i in (0, 2, 4)}, mon=w_mon), prev_week_run_min=100)
    assert any(c.type is ConflictType.HIEE_FREQ_CAP and c.hard_block for c in hiee)
    assert any(c.type is ConflictType.WEEKLY_PROGRESSION_CAP for c in hiee)
    # 4~5 练模板与防失眠护栏、旧版 Plan12WeekItem 兼容
    def _cnt(days):
        return (sum(1 for d in days if d.session and d.session.sport in (
                Sport.RUNNING, Sport.INDOOR_CARDIO)),
            sum(1 for d in days if d.session and d.session.sport == Sport.STRENGTH),
            sum(1 for d in days if d.session and d.session.sport == Sport.MOBILITY),
        )

    def _chk_str(days):
        for d in days:
            if d.session and d.session.sport == Sport.STRENGTH:
                assert d.session.rationale and "19:30" in d.session.rationale
                assert d.session.target_hr_zone is None
                for st in d.session.strength or []:
                    assert 60 <= st.rest_sec <= 240
                    assert (st.load_kg is None or "抗旋" in st.exercise or st.rest_sec >= 90)
    aut_mon = dt.date(2026, 11, 30)  # 按 week_start=11-30 为秋季模板
    for args, exp_c in [((aut_mon, "base", set(), 5), (3, 2, 0)),
        ((aut_mon, "base", set(), 4), (2, 2, 0)),
        ((aut_mon, "build", {"2026-12-02"}, 5), (3, 2, 0)),
        ((aut_mon, "peak", {"2026-12-01", "2026-12-04"}, 5), (3, 2, 0)),
        ((aut_mon, "deload", set(), 5), (2, 1, 1))]:
        ds = build_week_days_template(
            args[0], phase=args[1], night_shift_days=args[2], sessions_target=args[3])
        assert _cnt(ds) == exp_c
        assert not has_hard_block(check_plan(ds, goal_weights=DEFAULT_GOAL_WEIGHTS))
        _chk_str(ds)
    w4 = build_week_days_template(w_mon, phase="base", night_shift_days=set(), sessions_target=4)
    w5 = build_week_days_template(w_mon, phase="build", night_shift_days=set(), sessions_target=5)
    assert _cnt(w4) == (1, 3, 0) and _cnt(w5) == (2, 3, 0)
    cur = best = 0
    for d in w4:
        cur = cur + 1 if d.session else 0
        best = max(best, cur)
    assert best <= 2
    _chk_str(w4)
    _chk_str(w5)
    item = Plan12WeekItem(
        week_index=1, week_start=MON, week_end=MON + dt.timedelta(days=6), phase="base",
        focus="有氧基础", target_load_factor=1.0)
    assert item.season == "" and item.season_focus == ""
    assert len(Plan12Week(start_date=MON, weeks=[item]).weeks) == 1


def test_plan12w_rolling_blueprint_lifecycle_and_garmin_sync(tmp_path: Path, monkeypatch) -> None:
    s = make_settings(tmp_path)
    # 1) 滚动 + 依从性 + 课程库同步
    with mem_session() as sess:
        _seed_cap_history(sess, s)
        mon = D_DEC - dt.timedelta(days=D_DEC.weekday())
        n1 = mon + dt.timedelta(days=1)
        for off in (1, 2):
            sess.add(DailyReportRow(date=mon - dt.timedelta(days=off),
                payload={"yesterday_completion": {"status": "missed"}}, version=1))
        sess.commit()
        p = generate_plan12w(
            sess, s, start_date=mon, night_shift_days=[n1],
            no_night_shift_weeks=[mon + dt.timedelta(days=7)],
            confirmed_schedule_weeks=[mon, mon + dt.timedelta(days=7)], roll_from_previous=True,
            use_llm=False,
        )
        assert len(p.weeks) == 13 and p.weeks[-1].phase == "transition"
        assert p.goal_priorities[0] == "cardio"
        assert p.goal_weights == dict(get_season_policy(mon).goal_weights)
        assert p.capability_ref is not None
        w1, w2 = latest_weekly_plan(sess, mon), latest_weekly_plan(sess, mon + dt.timedelta(days=7))
        assert w1 and w2 and len(w1.days) == 7
        nd = next(d for d in w1.days if d.date == n1)
        pnd = next(d for d in w1.days if d.date == n1 + dt.timedelta(days=1))
        assert nd.is_night_shift and nd.session is not None
        assert pnd.session is None or pnd.session.target_hr_zone in ("Z1", "Z2", None)
        assert not has_hard_block(check_plan(w1.days, goal_weights=p.goal_weights))
        assert all(40 <= (d.session.duration_min or 0) <= 60 for d in w1.days if d.session)
    # 2) 周课表同步佳明仅写课程库
    uploaded: list[str] = []

    class _FG:
        def __init__(self, _s):
            pass

        def upload_workout(self, pl):
            uploaded.append(pl["workoutName"])
            return 100 + len(uploaded)

        def update_workout(self, wid, _pl):
            return wid

        def schedule_workout(self, _w, _d):
            raise AssertionError("不得排日历")

        def delete_workout(self, _w):
            raise AssertionError("不得删旧课")
    monkeypatch.setattr("app.services.plan_upload.GarminAdapter", _FG)
    with mem_session() as sess:
        wmon = dt.date(2026, 12, 7)
        ds = _week(
            {
                0: _ts(wmon, name="有氧跑", duration_min=45),
                2: _ts(wmon + dt.timedelta(days=2), sport=Sport.MOBILITY,
                    name="全身拉伸", duration_min=45, target_hr_zone="Z1")},
            mon=wmon)
        save_weekly_plan(sess, WeeklyPlan(week_start=wmon, days=ds), "draft")
        confirm_weekly_plan(sess, wmon, s)
        assert sync_weekly_plan_to_garmin(sess, wmon, s).synced_count == 2
        assert uploaded == ["1207-有氧跑", "1209-全身拉伸"]
    # 3) v4.5 真实 13 周滚动、夜班锁定门禁、多档负荷系数与蓝图信号
    w1d, w2d, w3d = dt.date(2026, 10, 5), dt.date(2026, 10, 12), dt.date(2026, 10, 19)
    nw1 = w1d + dt.timedelta(days=2)
    with mem_session() as sess:
        assert generate_plan12w(
            sess, s, start_date=w1d, night_shift_days=[nw1], no_night_shift_weeks=[],
            confirmed_schedule_weeks=[],
        ).start_date == w1d
        assert latest_weekly_plan(sess, w1d) is None and latest_weekly_plan(sess, w2d) is None
        generate_plan12w(
            sess, s, start_date=w1d, night_shift_days=[nw1], no_night_shift_weeks=[],
            confirmed_schedule_weeks=[w1d],
        )
        assert latest_weekly_plan(sess, w1d) is not None and latest_weekly_plan(sess, w2d) is None
        confirm_weekly_plan(sess, w1d, s)
        generate_plan12w(
            sess, s, start_date=w1d, night_shift_days=None, no_night_shift_weeks=[w2d],
            confirmed_schedule_weeks=[w1d, w2d],
        )
        w1l = latest_weekly_plan(sess, w1d)
        assert w1l and w1l.status == "confirmed" and latest_weekly_plan(sess, w2d) is not None
        pr3 = generate_plan12w(
            sess, s, start_date=w3d, night_shift_days=None, no_night_shift_weeks=None
        )
        assert pr3.start_date == w1d and nw1 in pr3.night_shift_days
        assert w2d in pr3.no_night_shift_weeks and latest_weekly_plan(sess, w3d) is None
        update_plan12w_schedule(
            sess, s, anchor_date=w3d, night_shift_days=[], no_night_shift_weeks=[w3d],
            confirmed_schedule_weeks=[],
        )
        with pytest.raises(AppError) as ei:
            generate_weekly_plan(sess, w3d, s)
        assert ei.value.code == ErrorCode.VALIDATION
        update_plan12w_schedule(
            sess, s, anchor_date=w3d, night_shift_days=[], no_night_shift_weeks=[w3d],
            confirmed_schedule_weeks=[w3d],
        )
        assert len(generate_weekly_plan(sess, w3d, s).days) == 7
    prof = TrainingProfile()
    r_tot = {
        lf: sum(d.session.duration_min or 0 for d in build_week_days_with_outcome(
            MON, phase="build" if idx >= 2 else "base", night_shift_days=set(), sessions_target=5,
            profile=prof, week_index=idx + 1, load_factor=lf,
        ).days if d.session and d.session.sport == Sport.RUNNING)
        for idx, lf in ((0, 1.00), (1, 1.10), (2, 1.20), (10, 1.30))
    }
    assert r_tot[1.00] < r_tot[1.10] < r_tot[1.20] <= r_tot[1.30]
    s_st = {}
    for lf in (0.85, 1.00, 1.15, 1.25):
        ts_b = build_strength_session(MON, "build", prof, session_variant="A", load_factor=lf)
        assert ts_b.target_hr_zone is None
        s_st[lf] = (ts_b.duration_min or 0, sum(x.sets for x in (ts_b.strength or [])))
    assert s_st[0.85][0] < s_st[1.00][0] < s_st[1.15][0] < s_st[1.25][0]
    assert s_st[0.85][1] < s_st[1.00][1] < s_st[1.15][1] < s_st[1.25][1]
    # ACWR >= 1.35 且 TSB <= -22 -> build 切 deload
    rf = build_week_days_with_outcome(
        MON, phase="build", sessions_target=5, profile=prof, week_index=6, load_factor=1.15,
        signals=WeekSchedulingSignals(acwr=1.35, tsb=-22.0),
    )
    assert rf.effective_phase == "deload" and rf.effective_load_factor == pytest.approx(0.95)
    assert any("ACWR" in r for r in rf.adaptation_reasons)
    rd = build_week_days_with_outcome(
        MON, phase="build", sessions_target=5, profile=prof, week_index=6, load_factor=1.10,
        signals=WeekSchedulingSignals(outdoor_decoupling_pct=9.4),
    )
    assert any("解耦率" in r for r in rd.adaptation_reasons)
    assert all(d.session.target_hr_zone in (
        "Z1", "Z2") for d in rd.days if d.session and d.session.sport == Sport.RUNNING)
    ts_b0 = build_strength_session(MON, "build", prof, session_variant="A", load_factor=1.0)
    ts_bs = build_strength_session(
        MON, "build", prof, session_variant="A", load_factor=1.0,
        e1rm_map={"CHEST/DUMBBELL_BENCH_PRESS": 25.0}, weak_muscles={"CHEST", "TRICEPS"},
    )
    assert next(x for x in (ts_bs.strength or []) if "卧推" in x.exercise).load_kg == 9.5
    assert sum(x.sets for x in (ts_bs.strength or [])) > sum(x.sets for x in (ts_b0.strength or []))
    with mem_session() as sess:
        for off in range(30):
            lv = 120.0 if off < 5 else 20.0
            sess.add(TrainingLoadRow(
                date=MON - dt.timedelta(days=off), by_sport={"running": lv}, combined=lv))
        sess.commit()
        p12 = generate_plan12w(
            sess, s, start_date=MON, no_night_shift_weeks=[MON], confirmed_schedule_weeks=[MON]
        )
        assert p12.weeks[0].target_load_factor < 1.00
        assert "ACWR" in (p12.weeks[0].adaptation_note or "")
    # 4) 确认锁定、二次解锁保留 confirmed、传导今日计划、/evaluate 已删除
    today = dt.date.today()
    ws_t = today - dt.timedelta(days=today.weekday())
    with mem_session() as sess:
        for off in range(20):
            upsert_standard(
                sess,
                _std_row(
                    today - dt.timedelta(days=off), resting_heart_rate=52,
                    sleep_duration_sec=int(7.5 * 3600), sleep_score=84 if off == 0 else 82,
                    body_battery_morning=82 if off == 0 else 80))
        rep_t = DailyReport(
            date=today,
            quality=DataQualityReport(
                date=today, level=QualityLevel.ADJUSTMENT, grade=QualityGrade.OK),
            risk=RiskAssessment(
                date=today, priority=PriorityLevel.MAINTAIN, data_state=DataState.FULL,
                rule_version="1.3.0", decided_at=dt.datetime.now()))
        sess.add(DailyReportRow(date=today, payload=rep_t.model_dump(mode="json"), version=1))
        sess.commit()
        draft = generate_weekly_plan(sess, ws_t, s, no_night_shift=True)
        assert draft.status == "draft" and latest_confirmed_weekly_plan(sess, ws_t) is None
        assert generate_daily_proposal(sess, today, s, use_llm=False).original_session is None
        with pytest.raises(AppError) as ei:
            sync_weekly_plan_to_garmin(sess, ws_t, s)
        assert ei.value.code == ErrorCode.VALIDATION
        conf = confirm_weekly_plan(sess, ws_t, s)
        assert conf.status == "confirmed" and conf.propagation_note is not None
        lp = sess.exec(select(DailyPlanProposalRow).where(
            DailyPlanProposalRow.date == today,
            DailyPlanProposalRow.status != "superseded",
        ).order_by(DailyPlanProposalRow.created_at.desc())).first()  # type: ignore[attr-defined]
        assert lp is not None
        te = next(d for d in conf.days if d.date == today)
        if te.session:
            assert lp.original_session and lp.original_session["name"] == te.session.name
            assert sess.get(TrainingSessionRow, f"session-{today.isoformat()}") is not None
        unl = unlock_weekly_plan(sess, ws_t, s)
        sc = latest_confirmed_weekly_plan(sess, ws_t)
        assert unl.status == "draft" and unl.version == conf.version + 1
        assert unl.has_confirmed_version and sc and sc.version == conf.version
        ev_resp = TestClient(fastapi_app).post(f"/api/plan/weekly/{ws_t.isoformat()}/evaluate")
        assert ev_resp.status_code in (404, 405)


# ============================================================
# 4. 每日教练流、前一日完成度、目标进展、心率参数与基准推导
# ============================================================
def _seed_coach_env(sess: Session, *, good: bool) -> None:
    mon = D_DEC - dt.timedelta(days=D_DEC.weekday())
    for i in range(1, 21):
        p = D_DEC - dt.timedelta(days=i)
        upsert_standard(
            sess,
            _std_row(
                p, resting_heart_rate=52, hrv_last_night_avg=58.0,
                sleep_duration_sec=int(7.5 * 3600), sleep_score=82, body_battery_morning=80))
        lv = 0.0 if ((good and i <= 3) or i % 3 == 0) else 45.0
        sess.add(TrainingLoadRow(date=p, by_sport={"running": lv} if lv else {}, combined=lv))
    upsert_standard(
        sess,
        _std_row(
            D_DEC, resting_heart_rate=51 if good else 57, hrv_last_night_avg=62.0 if good else 42.0,
            hrv_status="BALANCED" if good else "LOW",
            sleep_duration_sec=int((7.8 if good else 5.9) * 3600), sleep_score=86 if good else 56,
            body_battery_morning=85 if good else 48))
    q = grade(
        D_DEC, QualityLevel.ADJUSTMENT,
        {"resting_heart_rate", "hrv_last_night_avg", "sleep_duration_sec"},
    )
    rk = evaluate(RiskInput(on_date=D_DEC, acwr_ratio=0.75 if good else 1.12))
    sess.add(DailyReportRow(
        date=D_DEC, payload=DailyReport(date=D_DEC, quality=q, risk=rk).model_dump(mode="json"),
        version=1))
    ts_t = _ts(
        D_DEC, id=f"session-{D_DEC.isoformat()}",
        name="30min @125~139 有氧轻松跑" if good else "5×5min @140~152 有氧间歇跑步",
        duration_min=30 if good else 45, target_hr_zone="Z2" if good else "Z3",
        status=SessionStatus.CONFIRMED,
    )
    save_weekly_plan(
        sess, WeeklyPlan(week_start=mon, days=_week({D_DEC.weekday(): ts_t}, mon=mon)), "confirmed"
    )
    sess.commit()


def test_daily_coach_flow_downgrade_confirm_dingtalk_and_rest_block(
    tmp_path: Path, monkeypatch
) -> None:
    s_llm = make_settings(tmp_path, llm_api_key=SecretStr("sk-test"))
    with mem_session() as sess:
        _seed_coach_env(sess, good=False)
        monkeypatch.setattr(
            "app.adapters.llm.LlmAdapter.chat_json", lambda *_a,
            **_kw: {
                "sport": "running", "name": "冲刺间歇", "duration_min": 50, "target_hr_zone": "Z4",
                "coach_rationale": "坚持练"})
        p = generate_daily_proposal(sess, D_DEC, s_llm, use_llm=True)
        assert p.decision == "DOWNGRADE" and p.source == "fallback_rule" and p.status == "pending"
        assert p.proposed_session and p.proposed_session.target_hr_zone == "Z2"
        assert (p.proposed_session.duration_min or 0) <= 30
        rep_r = sess.get(DailyReportRow, 1)
        assert rep_r and rep_r.payload["today_plan_id"] == p.proposed_session.id
    s_dt = make_settings(
        tmp_path, dingtalk_webhook="https://oapi.dingtalk.com/robot/send?access_token=t",
        app_base_url="http://hs.qingtianjian.com:18080",
    )
    g_calls: list[tuple[str, object]] = []

    class _FG2:
        def __init__(self, _s):
            pass

        def upload_workout(self, pl):
            g_calls.append(("upload", pl["workoutName"]))
            return 501

        def update_workout(self, wid, pl):
            g_calls.append(("update", (wid, pl["workoutName"])))
            return wid

        def schedule_workout(self, _w, _d):
            raise AssertionError("不排日历")

        def delete_workout(self, _w):
            raise AssertionError("不删旧课")
    monkeypatch.setattr("app.services.plan_upload.GarminAdapter", _FG2)
    with mem_session() as sess:
        _seed_coach_env(sess, good=True)
        prop = generate_daily_proposal(sess, D_DEC, s_dt, use_llm=False)
        assert prop.decision == "UPGRADE_MAKEUP" and prop.status == "pending" and g_calls == []
        sent: list[str] = []
        monkeypatch.setattr(
            "app.adapters.dingtalk.DingTalkClient.send_markdown", lambda _s, _t,
            txt: sent.append(txt) or {"errcode": 0},
        )
        assert push_daily_report(sess, D_DEC, s_dt)["ok"] is True and "教练调课" in sent[0]
        req = DailyProposalConfirmRequest(action="confirm_proposed", sync_garmin=True)
        res = confirm_daily_proposal(
            sess, prop.id, s_dt, action=req.action, sync_garmin=req.sync_garmin
        )
        assert res.proposal.status == "confirmed" and res.proposal.garmin_workout_id == 501
        assert res.garmin_upload and res.garmin_upload.status == "uploaded"
        assert g_calls == [("upload", res.session.name if res.session else "")]
        _, md = build_daily_markdown(
            DailyReport(**sess.get(DailyReportRow, 1).payload), plan_name="原课", base_url=""
        )  # type: ignore[union-attr]
        assert "今日安排：原课" in md and get_daily_proposal(sess, D_DEC) is not None

    class _Forbid:
        def __init__(self, _s):
            pass

        def upload_workout(self, _p):
            raise AssertionError("P1禁上传")

        def update_workout(self, _w, _p):
            raise AssertionError("P1禁更新")
    monkeypatch.setattr("app.services.plan_upload.GarminAdapter", _Forbid)
    with mem_session() as sess:
        _seed_coach_env(sess, good=False)
        upsert_standard(
            sess,
            _std_row(
                D_DEC, resting_heart_rate=64, hrv_last_night_avg=35.0, hrv_status="LOW",
                sleep_duration_sec=int(3.5 * 3600), sleep_score=30, body_battery_morning=15))
        p_rest = generate_daily_proposal(sess, D_DEC, make_settings(tmp_path), use_llm=False)
        assert p_rest.decision == "REST" and p_rest.proposed_session
        assert p_rest.proposed_session.sport == Sport.MOBILITY
        assert not p_rest.proposed_session.upload_allowed
        c_rest = confirm_daily_proposal(
            sess, p_rest.id, make_settings(tmp_path), action="confirm_proposed", sync_garmin=True
        )
        assert c_rest.proposal.status == "confirmed" and c_rest.proposal.garmin_workout_id is None
        assert c_rest.garmin_upload is None and c_rest.session and not c_rest.session.upload_allowed


def test_daily_completion_goal_progress_and_hr_params(test_settings, monkeypatch) -> None:
    d_fri, d_thu = dt.date(2026, 10, 16), dt.date(2026, 10, 15)
    mon_f = d_fri - dt.timedelta(days=d_fri.weekday())

    def _wp(
        sport: str = "running", name: str = "1015-有氧轻松跑 Z2 30min", zone: str | None = "Z2"
    ) -> dict:
        return {
            "week_start": mon_f.isoformat(),
            "days": [{
                "date": d_thu.isoformat(), "weekday": d_thu.weekday(),
                "session": {
                    "id": f"wp-{d_thu.isoformat()}", "date": d_thu.isoformat(), "sport": sport,
                    "name": name, "target_hr_zone": zone,
                    "duration_min": 30, "status": "confirmed"},
                "is_night_shift": False, "note": None}]}

    def _set_acts(acts: list[dict]) -> None:
        monkeypatch.setattr(
            raw_store, "read_raw_json", lambda _r, ds,
            day: acts if (ds == "activities" and day == d_thu) else None,
        )
    with mem_session() as s:
        for d in (d_thu, d_fri):
            upsert_standard(s, _std_row(d))
        _set_acts([])
        assert generate_daily(s, d_fri, test_settings).yesterday_completion is None
        s.add(WeeklyPlanRow(week_start=mon_f, payload=_wp(), status="confirmed", version=1))
        s.add(TrainingSessionRow(
            id=f"session-{d_thu.isoformat()}", date=d_thu, sport="running",
            name="调整1015-有氧轻松跑 Z2 25min",
            payload={
                "id": f"session-{d_thu.isoformat()}", "date": d_thu.isoformat(), "sport": "running",
                "name": "调整1015-有氧轻松跑 Z2 25min", "target_hr_zone": "Z2", "duration_min": 25,
                "warmup": [], "main": [], "cooldown": [], "status": "draft"},
            status="draft"))
        s.commit()
        _set_acts([{
            "activityId": 654942926, "activityName": "晨跑", "activityType": {"typeKey": "running"},
            "duration": 25 * 60, "durationSeconds": 25 * 60, "averageHR": 135,
        }])
        rep = generate_daily(s, d_fri, test_settings)
        c = rep.yesterday_completion
        assert c and c["date"] == d_thu.isoformat() and c["status"] == "adjustedCompleted"
        assert c["adjusted"] and c["planned_min"] == 25 and c["actual_min"] == 25
        assert c["target_zone"] == "Z2" and c["actual_zone"] == "Z2" and c["reason"] is None
        yt = rep.yesterday_training
        assert yt and yt["date"] == d_thu.isoformat() and len(yt["activities"]) == 1
        a0 = yt["activities"][0]
        assert a0["sport"] == "running" and a0["name"] == "晨跑" and a0["duration_sec"] == 25 * 60
        assert a0["load"] > 0
    with mem_session() as s:
        for d in (d_thu, d_fri):
            upsert_standard(s, _std_row(d))
        s.add(WeeklyPlanRow(week_start=mon_f, payload=_wp(), status="confirmed", version=1))
        s.commit()
        _set_acts([{
            "activityType": {"typeKey": "running"}, "durationSeconds": 30 * 60, "averageHR": 135
        }])
        generate_daily(s, d_fri, test_settings)
        row = s.exec(select(DailyReportRow).where(DailyReportRow.date == d_fri)).first()
        assert row and row.payload["yesterday_completion"]["status"] == "completed"
    with mem_session() as s:
        for d in (d_thu, d_fri):
            upsert_standard(s, _std_row(d))
        s.add(WeeklyPlanRow(
            week_start=mon_f, payload=_wp("strength", "1015-力量训练 45min", None),
            status="confirmed",
            version=1))
        s.commit()
        _set_acts([{
            "activityType": {"typeKey": "strength_training"}, "durationSeconds": 45 * 60,
            "averageHR": 120,
        }])
        c2 = generate_daily(s, d_fri, test_settings).yesterday_completion
        assert c2 and c2["status"] == "completed" and c2["planned_min"] == 30
        assert c2["actual_min"] == 45
    # 五项长期目标进展（7天窗口/前7天基线/缺失不编造/Z1 容错/硬组数与草稿隔离）+ 心率参数
    d20 = dt.date(2026, 10, 20)
    exp_bounds = [116, 129, 142, 154, 167, 180]
    pcts = [ZONE_BANDS[0][0]] + [b[1] for b in ZONE_BANDS]
    rest, mx = hr_mod.REST_HR_BASELINE, hr_mod.MAX_HR
    assert [int(rest + p * (mx - rest) + 0.5) for p in pcts] == exp_bounds
    with mem_session() as s:
        for i in range(14):
            upsert_standard(
                s, _std_row(d20 - dt.timedelta(days=i), weight_kg=80.0 if i < 7 else 82.0)
            )
        s.add(TrainingSessionRow(
            id="session-recovery-Z1", date=d20, sport="indoorCardio", name="恢复日",
            payload={"main": [{"name": "慢走", "duration_sec": 660, "hr_zone": "Z1"}]}))
        s.commit()
        rep = generate_daily(s, d20, test_settings)
        gp = rep.goal_progress
        assert gp and list(gp["goals"]) == GOAL_KEYS
        assert all({
            "label", "unit", "direction", "value", "baseline", "delta", "source"
        } <= set(gp["goals"][k]) for k in GOAL_KEYS)
        assert gp["range"] == {
            "start": (d20 - dt.timedelta(days=6)).isoformat(), "end": d20.isoformat()
        }
        fat = gp["goals"]["fatLossMuscle"]
        assert (
            fat["baseline_start"], fat["baseline_end"], fat["value"], fat["baseline"], fat["delta"],
            fat["source"]) == (
                (d20 - dt.timedelta(days=13)).isoformat(), (d20 - dt.timedelta(days=7)).isoformat(),
                80.0, 82.0, -2.0, "measured")
        for k in ("flexibility", "muscleEndurance", "maxStrength"):
            assert gp["goals"][k]["value"] is None and gp["goals"][k]["source"] == "insufficient"
        hp = rep.hr_params
        assert hp == hr_mod.params().to_dict() and hp["max_hr"] == mx and hp["rest_hr"] == rest
        assert hp["method"] == "karvonen" and hp["hrr"] == mx - rest and len(hp["zones"]) == 5
        assert [z["low_bpm"] for z in hp["zones"]] == exp_bounds[:5]
        assert [z["high_bpm"] for z in hp["zones"]] == exp_bounds[1:]
        row20 = s.exec(select(DailyReportRow).where(DailyReportRow.date == d20)).first()
        assert row20 and list(row20.payload["goal_progress"]["goals"]) == GOAL_KEYS
        assert row20.payload["hr_params"]["method"] == "karvonen"
        s.add(TrainingSessionRow(
            id="draft-noise", date=d20, sport="running", name="草稿",
            payload={"main": [{"name": "计划", "duration_sec": 3600, "hr_zone": "Z3"}]}))
        upsert_load(
            s,
            TrainingLoad(
                date=d20, by_sport={"strength_training": 25.0}, combined=25.0,
                method="dual_track_hrss_vl_v3", strength_volume_load_kg=15000.0,
                effective_hard_sets={"CHEST": 4.0, "LATS": 4.0}))
        s.commit()
        endur = generate_daily(
            s, d20, test_settings
        ).goal_progress["goals"]["muscleEndurance"]  # type: ignore[index]
        assert endur["source"] == "measured" and endur["value"] == 8.0


def test_benchmarks_v4_auto_derive_modality_isolation_and_api(tmp_path: Path, monkeypatch) -> None:
    s = make_settings(tmp_path)
    d6 = dt.date(2026, 12, 6)
    with mem_session() as sess:
        create_benchmark(
            BenchmarkCreateRequest(
                test_date=d6, category="aerobic", metric_key="lthr_bpm", value=166.0, unit="bpm"),
            session=sess)
        create_benchmark(
            BenchmarkCreateRequest(
                test_date=d6, category="pullup", metric_key="pullup_stage",
                value=2.0, unit="stage"),
            session=sess)
        prof = effective_training_profile(sess, s)
        listed = get_benchmarks(category=None, limit=50, session=sess)
        assert prof.lthr_bpm == 166 and prof.pullup_stage == 2 and len(listed.items) == 2
        assert listed.latest_by_metric["lthr_bpm"] == 166.0
        for i in range(14):
            day = d6 - dt.timedelta(days=i)
            upsert_standard(
                sess,
                StandardDaily(date=day, resting_heart_rate=51, weight_kg=71.0 if i < 7 else 72.0),
            )
            upsert_load(
                sess,
                TrainingLoad(
                    date=day, by_sport={"running": 50.0, "strength_training": 20.0}, combined=70.0,
                    method="dual_track_hrss_vl_v3", hrss_load=50.0, strength_volume_load_kg=12000.0,
                    effective_hard_sets={"CHEST": 3.0, "QUADS": 3.0},
                    aerobic_efficiency=1.25 if i < 7 else 1.20))
        sess.add(TrainingSessionRow(
            id="draft-1", date=d6, sport="strength", name="未执行草稿", payload={
            "main": [{"hr_zone": 3, "duration_sec": 999 * 60}],
            "strength": [{"sets": 10, "reps": 10, "load_kg": 999}],
        }, status="draft"))
        sess.commit()
        gp = load_goal_progress(sess, d6 - dt.timedelta(days=6), d6)
        assert list(gp) == GOAL_KEYS and round(sum(gp[k]["weight"] for k in gp), 6) == 1.0
        assert gp["cardio"]["policy_version"] == "season-1.0.0"
        assert gp["cardio"]["metric"] == "aerobic_efficiency"
        assert gp["cardio"]["value"] == pytest.approx(1.25, rel=1e-3)
        assert gp["fatLossMuscle"]["value"] == pytest.approx(71.0, rel=1e-3)
        assert gp["muscleEndurance"]["value"] == pytest.approx(42.0, rel=1e-3)
        assert gp["maxStrength"]["metric"] == "strength_volume_load"
        assert gp["maxStrength"]["value"] == pytest.approx(84000.0, rel=1e-3)
    recs = [{
        "t": t, "heart_rate": 140 if t < 1500 else 148, "speed": 3.0, "cadence": 88,
        "distance": float(t * 3),
    } for t in range(3000)]
    monkeypatch.setattr(
        "app.storage.activity_source.load_fit_messages", lambda *_a,
        **_kw: FitMessages(by_type={"record": recs}, source="fit_jsonl"),
    )
    ind = ts_svc._build_activity(
        tmp_path,
        ActivityRef(
            activity_id="a-in", activity_type="indoor_cardio", name="室内跳绳", start_local=None,
            start_utc=None, duration_sec=3000, payload={}))
    out = ts_svc._build_activity(
        tmp_path,
        ActivityRef(
            activity_id="a-run", activity_type="running", name="户外节奏跑", start_local=None,
            start_utc=None, duration_sec=3000, payload={}))
    assert ind["running_dynamics"] is None and out["running_dynamics"]
    assert out["running_dynamics"]["ef"] > 0
    assert ts_svc.template_of("indoor_cardio") == "indoor_cardio"
    # 自动推导、柔韧自动评级、夜班避让、周日夜班跨周顺延、Benchmarks API
    today = dt.date.today()
    act_dir = s.raw_data_dir / "garmin" / "activities"
    act_dir.mkdir(parents=True, exist_ok=True)
    (act_dir / f"{(today - dt.timedelta(days=3)).isoformat()}.json").write_text(
        json.dumps([{
            "activityId": 9001, "activityName": "阈值测试跑",
            "activityType": {"typeKey": "running"},
            "duration": 1800, "distance": 6000, "averageHR": 162, "vO2MaxValue": 48.0}]),
        encoding="utf-8")
    (act_dir / f"{(today - dt.timedelta(days=5)).isoformat()}.json").write_text(
        json.dumps([{
            "activityId": 9002, "activityName": "上肢力量",
            "activityType": {"typeKey": "strength_training"}, "duration": 2400,
            "summarizedExerciseSets": [
                {"category": "PUSH_UP", "subCategory": "PUSH_UP", "sets": 3, "reps": 75},
                {"category": "PLANK", "subCategory": "PLANK", "sets": 2, "duration": 180000}]}]),
        encoding="utf-8")
    with mem_session() as sess:
        der = auto_derive_benchmarks(sess, s.raw_data_dir, settings=s, as_of=today)
        assert (
            der["lthr_bpm"]["value"], der["lthr_bpm"]["source"], der["vo2max_field"]["value"]
        ) == (162.0, "auto_derived", 48.0)
        assert (
            der["pushups_reps"]["value"], der["plank_sec"]["value"],
            der["flexibility_sessions_4w"]["value"], der["flexibility_sessions_4w"]["source"],
        ) == (25.0, 90.0, 0.0, "missing")
        rkeys = {r["test_key"] for r in build_recommended_test_workouts(der)}
        assert "flexibility_mobility_test" in rkeys and "lthr_30min_test" not in rkeys
        assert "muscular_endurance_test" not in rkeys
        ev = evaluate_field_benchmarks(
            {"flexibility_sessions_4w": 6, "flexibility_min_weekly": 28.0}, age=40, sex="male"
        )
        assert ev["flexibility"]["grade"] == "good" and ev["flexibility"]["sessions_4w"] == 6
        mon_t = today - dt.timedelta(days=today.weekday())
        save_weekly_plan(sess, WeeklyPlan(week_start=mon_t, days=[WeekPlanDay(
            date=mon_t + dt.timedelta(days=i), weekday=i,
            is_night_shift=(mon_t + dt.timedelta(days=i) == today),
        ) for i in range(7)], status="draft", version=1))
        sch = schedule_benchmark_test_workout(sess, s, test_key="lthr_30min_test")
        sd_dt = dt.date.fromisoformat(sch["scheduled_date"])
        assert sd_dt not in (today, today + dt.timedelta(days=1))
        upd = latest_weekly_plan(sess, dt.date.fromisoformat(sch["week_start"]))
        assert upd
        assert any(
            d.date == sd_dt and d.session and "30min 乳酸阈值跑" in d.session.name
            for d in upd.days
        )
    with mem_session() as sess:
        sun, mon_s = dt.date(2026, 12, 13), dt.date(2026, 12, 7)
        save_weekly_plan(sess, WeeklyPlan(week_start=mon_s, days=[WeekPlanDay(
            date=mon_s + dt.timedelta(days=i), weekday=i,
            is_night_shift=(mon_s + dt.timedelta(days=i) == sun),
        ) for i in range(7)], status="draft", version=1))
        sch_s = schedule_benchmark_test_workout(sess, s, test_key="lthr_30min_test", today=sun)
        assert (sch_s["week_start"], sch_s["scheduled_date"]) == ("2026-12-14", "2026-12-15")
        np = latest_weekly_plan(sess, dt.date(2026, 12, 14))
        assert np
        assert any(d.date == dt.date(
            2026, 12, 15) and d.session and "30min 乳酸阈值跑" in d.session.name for d in np.days)
    monkeypatch.setattr("app.api.coach.get_settings", lambda: s)
    monkeypatch.setattr("app.db.session.get_settings", lambda: s)
    eng = create_engine(
        f"sqlite:///{tmp_path / 'api_test.db'}", connect_args={"check_same_thread": False}
    )
    SQLModel.metadata.create_all(eng)
    fastapi_app.dependency_overrides[get_session] = lambda: (yield from [Session(eng)])
    try:
        with TestClient(fastapi_app) as client:
            r1 = client.get("/api/coach/benchmarks")
            assert r1.status_code == 200 and "auto_derived" in r1.json()
            assert len(r1.json()["recommended_tests"]) >= 1
            r2 = client.post(
                "/api/coach/benchmarks/schedule-test",
                json={"test_key": "flexibility_mobility_test"},
            )
            assert r2.status_code == 200 and r2.json()["test_key"] == "flexibility_mobility_test"
    finally:
        fastapi_app.dependency_overrides.clear()
