"""合并测试组 2：调度器、故障登记/恢复/注入、消息子系统、阶段三接口、运行时配置与冲突接线。"""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.adapters.garmin import DATASETS, GarminAdapter
from app.adapters.llm import LlmAdapter, LlmRuntimeConfig, _parse_json
from app.api.ops import get_runtime_config, health, update_runtime_config
from app.config import Settings, get_settings
from app.db import models as _models  # noqa: F401
from app.db.migrate import backup_and_upgrade
from app.db.models import (
    BaselineRow,
    DailyReportRow,
    FaultRecoveryTaskRow,
    MessageRow,
    StandardDailyRow,
    TrainingSessionRow,
    WeeklyReportRow,
)
from app.db.session import get_session
from app.domain.quality import grade
from app.domain.risk import RiskInput, blocks_generate, evaluate
from app.errors import AppError
from app.main import app
from app.orchestrator import scheduler as sched
from app.schemas.api import LlmConfigUpdate, SystemConfigUpdateRequest
from app.schemas.domain import (
    DailyReport,
    RawDailyRef,
    RiskAssessment,
    StandardDaily,
    TrainingSession,
)
from app.schemas.enums import (
    DataState,
    ErrorCode,
    MessageCategory,
    MessageImportance,
    NotifyStatus,
    PriorityLevel,
    QualityLevel,
    SessionStatus,
    Sport,
    StrategyChangeType,
    StrategyStatus,
)
from app.services import notify_service, plan_service, recovery_service, strategy_service
from app.services.coach_service import build_today_plan
from app.services.local_evening_sync import run_local_evening_sync
from app.services.plan12w_service import generate_plan12w, update_plan12w_schedule
from app.services.report_service import detect_day_conflicts, generate_daily
from app.storage.config_store import effective_llm_config, save_llm_config
from app.storage.standard_store import upsert_standard
from app.storage.strategy_store import StrategyVersionStore
from tests.conftest import make_settings

D = dt.date(2026, 10, 14)
DAY_SCHED = dt.date(2026, 11, 7)
TZ = ZoneInfo("Asia/Shanghai")
CRON_NOW = dt.datetime(2026, 10, 27, 14, 0, tzinfo=TZ)


def _cfg(**kw) -> Settings:
    return Settings(_env_file=None, validate_min_replay_match=0.80, **kw)  # type: ignore[call-arg]


def _seed_strategy_history(session: Session, *, n: int = 30) -> None:
    for metric, mean, std, p10, p90 in (
        ("hrv_last_night_avg", 60, 5, 52, 68),
        ("resting_heart_rate", 52, 3, 48, 56),
        ("sleep_duration_sec", 25200, 3600, 18000, 32400),
    ):
        session.add(
            BaselineRow(
                metric=metric, version=1, window_days=28, mean=mean, std=std,
                p10=p10, p90=p90, mature=True,
            )
        )
    base = dt.date(2026, 1, 1)
    for i in range(n):
        day = base + dt.timedelta(days=i)
        session.add(
            StandardDailyRow(
                date=day, resting_heart_rate=52, sleep_duration_sec=25200, hrv_last_night_avg=60,
            )
        )
        session.add(
            DailyReportRow(date=day, payload={"risk": {"level": "normal", "triggered_rules": []}})
        )
    session.commit()


def _seed_draft_session(session: Session, day: dt.date = D) -> str:
    ts = TrainingSession(
        id=f"session-{day.isoformat()}", date=day, sport=Sport.RUNNING, name="轻松跑",
        main=[{"name": "主项", "duration_sec": 1800, "hr_zone": 2}], status=SessionStatus.DRAFT,
    )
    session.add(
        TrainingSessionRow(
            id=ts.id, date=ts.date, sport=ts.sport.value, name=ts.name,
            payload=ts.model_dump(mode="json"), status=ts.status.value,
        )
    )
    session.commit()
    return ts.id


# ============================================================
# 1. 日流水线下游步骤失败登记 Fault
# ============================================================
def _fake_report(*_a, **_k):
    risk = RiskAssessment(
        date=DAY_SCHED, priority=PriorityLevel.PROGRESS, data_state=DataState.LOAD_ONLY,
        triggered_rules=[], reasons=[], rule_version="test",
        decided_at=dt.datetime(2026, 11, 7, 7, 30),
    )
    return SimpleNamespace(risk=risk, daily=StandardDaily(date=DAY_SCHED))


def _patch_downstream(monkeypatch, *, report=None, analysis=None, plan=None,
                      dingtalk=None, upload=None):
    monkeypatch.setattr(sched, "generate_report", report or _fake_report, raising=False)
    monkeypatch.setattr(sched, "analyze_daily", analysis or (lambda *a, **k: {"summary": "ok"}))
    monkeypatch.setattr(sched, "build_today_plan", plan or (lambda *a, **k: None))
    monkeypatch.setattr(sched, "push_daily_report", dingtalk or (lambda *a, **k: "skipped"))
    monkeypatch.setattr(sched, "upload_session", upload or (lambda *a, **k: None))


def _faults(session: Session) -> list[FaultRecoveryTaskRow]:
    return list(session.exec(select(FaultRecoveryTaskRow)).all())


@pytest.mark.parametrize(
    ("step", "exc", "auto_upload", "expect_err_type", "expect_msg"),
    [
        ("analysis", RuntimeError("llm 502"), False, "RuntimeError", "llm 502"),
        ("dingtalk", ConnectionError("webhook timeout"), False, "ConnectionError", "webhook"),
        ("upload", RuntimeError("garmin 500"), True, "RuntimeError", "garmin 500"),
        ("report", ValueError("bad Z1"), False, "ValueError", "bad Z1"),
    ],
)
def test_downstream_step_failure_records_fault_without_blocking(
    db_session, monkeypatch, step, exc, auto_upload, expect_err_type, expect_msg
) -> None:
    called: list[str] = []

    def _boom(*_a, **_k):
        raise exc

    kw: dict = {step: _boom}
    if step == "upload":
        kw["plan"] = lambda *a, **k: SimpleNamespace(id="s-1")
    elif step == "analysis":
        kw["plan"] = lambda *a, **k: called.append("plan")
    elif step == "report":
        kw["analysis"] = lambda *a, **k: called.append("analysis") or {"summary": "ok"}
        kw["dingtalk"] = lambda *a, **k: called.append("dingtalk") or "skipped"

    _patch_downstream(monkeypatch, **kw)
    cfg = SimpleNamespace(auto_upload_daily_plan=True) if auto_upload else SimpleNamespace()
    out: dict = {"date": DAY_SCHED.isoformat(), "steps": {}}
    sched._run_downstream(db_session, DAY_SCHED, cfg, out, SimpleNamespace(errors={}))

    assert out["steps"][step].startswith("failed:")
    assert "dingtalk" in out["steps"]
    if step == "analysis":
        assert called == ["plan"]
    if step == "report":
        assert called == ["analysis", "dingtalk"]

    fs = _faults(db_session)
    assert len(fs) == 1
    f = fs[0]
    assert f.severity == "general" and f.needs_user_confirm is False
    assert f.impact_scope == f"{step}@{DAY_SCHED.isoformat()}"
    assert expect_err_type in f.fix_measures and expect_msg in f.fix_measures
    queried = recovery_service.list_faults(db_session)
    assert len(queried) == 1 and queried[0].final_result == "reported"


def test_downstream_default_no_upload_multi_fault_and_resilience(db_session, monkeypatch) -> None:
    # 全成功：0 Fault
    _patch_downstream(monkeypatch)
    out: dict = {"date": DAY_SCHED.isoformat(), "steps": {}}
    sched._run_downstream(db_session, DAY_SCHED, SimpleNamespace(), out, SimpleNamespace(errors={}))
    assert _faults(db_session) == []

    # 默认不自动上传
    uploaded: list[str] = []
    _patch_downstream(
        monkeypatch,
        plan=lambda *a, **k: SimpleNamespace(id="s-1"),
        upload=lambda *a, **k: uploaded.append("u"),
    )
    out2: dict = {"date": DAY_SCHED.isoformat(), "steps": {}}
    sched._run_downstream(
        db_session, DAY_SCHED, SimpleNamespace(), out2, SimpleNamespace(errors={})
    )
    assert uploaded == [] and out2["steps"]["upload"] == "awaiting_confirm"

    # 多步失败各自登记
    def _boom(*_a, **_k):
        raise RuntimeError("x")

    _patch_downstream(monkeypatch, analysis=_boom, dingtalk=_boom)
    sched._run_downstream(
        db_session, DAY_SCHED, SimpleNamespace(), {"date": DAY_SCHED.isoformat(), "steps": {}},
        SimpleNamespace(errors={}),
    )
    scopes = [f.impact_scope for f in _faults(db_session)]
    assert len(scopes) == 2 and any("analysis" in s for s in scopes)
    assert any("dingtalk" in s for s in scopes)

    # report_fault 本身失败不崩流水线
    monkeypatch.setattr(sched, "report_fault", lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("fault table unavailable")
    ))
    _patch_downstream(monkeypatch, analysis=_boom)
    out3: dict = {"date": DAY_SCHED.isoformat(), "steps": {}}
    sched._run_downstream(
        db_session, DAY_SCHED, SimpleNamespace(), out3, SimpleNamespace(errors={})
    )
    assert out3["steps"]["analysis"].startswith("failed:") and "dingtalk" in out3["steps"]


# ============================================================
# 2. Cron 星期语义与周任务滚动排课
# ============================================================
@pytest.mark.parametrize(
    ("expr", "expected_day"),
    [
        ("0 9 * * 1", "Monday"), ("0 9 * * 0", "Sunday"), ("0 9 * * 7", "Sunday"),
        ("0 9 * * 6", "Saturday"), ("0 9 * * 1,3", "Wednesday"),
    ],
)
def test_crontab_weekday_semantics(expr: str, expected_day: str) -> None:
    nxt = sched._crontab_trigger(expr, "Asia/Shanghai").get_next_fire_time(None, CRON_NOW)
    assert nxt is not None and nxt.astimezone(TZ).strftime("%A") == expected_day


def test_crontab_wildcard_defaults_and_invalid_syntax() -> None:
    nxt = sched._crontab_trigger("30 7 * * *", "Asia/Shanghai").get_next_fire_time(None, CRON_NOW)
    local = nxt.astimezone(TZ)
    assert (local.hour, local.minute) == (7, 30) and local.date() == dt.date(2026, 10, 28)

    for bad in ("30 7 * * *  # 每日 07:30", "0 9 * * 1-5"):
        with pytest.raises(ValueError):
            sched._crontab_trigger(bad, "Asia/Shanghai")

    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.weekly_job_cron == "0 0 * * 1"
    w_nxt = sched._crontab_trigger(s.weekly_job_cron, s.sched_tz).get_next_fire_time(None, CRON_NOW)
    w_local = w_nxt.astimezone(TZ)
    assert w_local.strftime("%A") == "Monday" and (w_local.hour, w_local.minute) == (0, 0)


def test_run_weekly_job_generates_w1_report_and_rolls_w2_w3(tmp_path: Path, monkeypatch) -> None:
    s = make_settings(tmp_path)
    eng = create_engine("sqlite://")
    SQLModel.metadata.create_all(eng)
    w1, w2, w3 = dt.date(2026, 10, 5), dt.date(2026, 10, 12), dt.date(2026, 10, 19)
    w2_night = w2 + dt.timedelta(days=1)

    with Session(eng) as sess:
        generate_plan12w(
            sess, s, start_date=w1, night_shift_days=[w1 + dt.timedelta(days=2)],
            no_night_shift_weeks=[], confirmed_schedule_weeks=[w1],
        )
        plan_service.confirm_weekly_plan(sess, w1, s)
        update_plan12w_schedule(
            sess, s, anchor_date=w1, night_shift_days=[w1 + dt.timedelta(days=2), w2_night],
            no_night_shift_weeks=[w3], confirmed_schedule_weeks=[w1, w2, w3],
        )
        assert plan_service.latest_weekly_plan(sess, w2) is None
        assert plan_service.latest_weekly_plan(sess, w3) is None

    @contextmanager
    def _scope():
        with Session(eng) as sess:
            yield sess

    monkeypatch.setattr(sched, "get_settings", lambda: s)
    monkeypatch.setattr(sched, "session_scope", _scope)

    out = sched.run_weekly_job(today=w2)
    assert out["week_start"] == w2.isoformat()
    assert out["steps"]["weekly_review"] == w1.isoformat()
    assert out["steps"]["plan12w_roll"] == w1.isoformat()
    assert out["steps"]["weekly_plan"].startswith("v")
    assert out["steps"]["next_weekly_plan"].startswith("v")

    with Session(eng) as sess:
        assert sess.exec(select(WeeklyReportRow).where(WeeklyReportRow.week_start == w1)).first()
        w1_p = plan_service.latest_weekly_plan(sess, w1)
        w2_p = plan_service.latest_weekly_plan(sess, w2)
        w3_p = plan_service.latest_weekly_plan(sess, w3)
        assert w1_p is not None and w1_p.status == "confirmed"
        assert w2_p is not None and len(w2_p.days) == 7
        assert any(d.date == w2_night and d.is_night_shift for d in w2_p.days)
        assert w3_p is not None and len(w3_p.days) == 7


# ============================================================
# 3. 排期加固与默认不排期
# ============================================================
def test_schedule_guard_merge_delete_and_upload_modes(
    db_session, test_settings, monkeypatch
) -> None:
    # scheduled_on 合并 calendar + upcoming 并去重
    monkeypatch.setattr(
        GarminAdapter, "get_scheduled_workouts",
        lambda self, y, m: [
            {"itemType": "workout", "id": 111, "workoutId": 900, "date": D.isoformat()},
            {"itemType": "workout", "id": 222, "workoutId": 901, "date": "2026-10-20"},
            {"itemType": "weight", "id": 333, "date": D.isoformat()},
        ],
    )
    monkeypatch.setattr(
        GarminAdapter, "upcoming_schedules",
        lambda self: [
            {"scheduledWorkoutId": 444, "workoutId": 902, "scheduleDate": D.isoformat()},
            {"scheduledWorkoutId": 111, "workoutId": 900, "scheduleDate": D.isoformat()},
        ],
    )
    got = plan_service.scheduled_on(test_settings, D)
    assert sorted(it.get("id") or it.get("scheduledWorkoutId") for it in got) == [111, 444]

    # delete_workout 先取消对应排期再删除课程
    calls: list[tuple[str, int]] = []
    monkeypatch.setattr(
        GarminAdapter, "upcoming_schedules",
        lambda self: [
            {"scheduledWorkoutId": 555, "workoutId": 777, "scheduleDate": D.isoformat()},
            {"scheduledWorkoutId": 556, "workoutId": 888, "scheduleDate": D.isoformat()},
        ],
    )
    monkeypatch.setattr(GarminAdapter, "get_scheduled_workouts", lambda self, y, m: [])
    monkeypatch.setattr(
        GarminAdapter, "unschedule_workout", lambda self, sid: calls.append(("unschedule", sid))
    )
    monkeypatch.setattr(
        GarminAdapter, "client",
        lambda self: SimpleNamespace(delete_workout=lambda wid: calls.append(("delete", int(wid)))),
    )
    GarminAdapter(test_settings).delete_workout(777)
    assert calls == [("unschedule", 555), ("delete", 777)]

    # upload_session 默认不排期，schedule=True 才排期
    scheduled: list[tuple[int, dt.date]] = []
    monkeypatch.setattr(GarminAdapter, "upload_workout", lambda self, p: 1001)
    monkeypatch.setattr(
        GarminAdapter, "schedule_workout",
        lambda self, wid, day: scheduled.append((wid, day)) or 2002,
    )
    sid1 = _seed_draft_session(db_session, D)
    r1 = plan_service.upload_session(db_session, sid1, test_settings)
    assert r1.status == "uploaded" and r1.garmin_workout_id == 1001
    assert r1.garmin_scheduled_id is None and scheduled == []

    sid2 = _seed_draft_session(db_session, D + dt.timedelta(days=1))
    r2 = plan_service.upload_session(db_session, sid2, test_settings, schedule=True)
    assert r2.status == "scheduled" and r2.garmin_scheduled_id == 2002
    assert scheduled == [(1001, D + dt.timedelta(days=1))]


@pytest.mark.parametrize("auto_upload", [True, False])
def test_daily_job_upload_behavior(db_session, monkeypatch, auto_upload: bool) -> None:
    captured: dict = {"called": False}

    @contextmanager
    def _scope():
        yield db_session

    monkeypatch.setattr(sched, "session_scope", _scope)
    monkeypatch.setattr(
        sched, "_sync_daily", lambda *a, **k: SimpleNamespace(status="ok", errors={})
    )
    monkeypatch.setattr(
        sched, "_get_standard",
        lambda _s, d: StandardDaily(
            date=d,
            sleep_start_ts=dt.datetime.combine(d, dt.time(0, 30)),
            sleep_end_ts=dt.datetime.combine(d, dt.time(7, 0)),
        ),
    )
    monkeypatch.setattr(
        sched, "generate_report",
        lambda *a, **k: SimpleNamespace(
            risk=SimpleNamespace(priority=SimpleNamespace(value="P4"),
                                 data_state=SimpleNamespace(value="A"))
        ),
    )
    monkeypatch.setattr(sched, "analyze_daily", lambda *a, **k: {"summary": "ok"})
    monkeypatch.setattr(sched, "build_today_plan", lambda *a, **k: SimpleNamespace(id="s-1"))

    def _upload(*_a, **kw):
        captured["called"], captured["schedule"] = True, kw.get("schedule", "<missing>")
        return SimpleNamespace(status="uploaded", garmin_workout_id=1)

    monkeypatch.setattr(sched, "upload_session", _upload)
    base = sched.get_settings()
    monkeypatch.setattr(
        sched,
        "get_settings",
        lambda: base.model_copy(update={"auto_upload_daily_plan": auto_upload}),
    )
    out = sched.run_daily_job(D)
    if auto_upload:
        assert out["steps"]["upload"] == "uploaded" and captured["schedule"] is False
    else:
        assert out["steps"]["upload"] == "awaiting_confirm" and captured["called"] is False


# ============================================================
# 4. 故障恢复状态机（§19.6 共 10 项）
# ============================================================
@pytest.mark.parametrize(
    ("kind", "severity", "need_confirm"),
    [
        ("generalTech", "general", False),
        ("safety", "major", True),
        ("dataTrust", "major", True),
        ("decision", "major", True),
        ("strategyDependency", "major", True),
    ],
)
def test_fault_classification(db_session, kind: str, severity: str, need_confirm: bool) -> None:
    task = recovery_service.report_fault(db_session, kind=kind, impact_scope="scope")
    assert task.severity == severity and task.needs_user_confirm is need_confirm


def test_fault_recovery_general_and_precheck_failure(db_session) -> None:
    s = _cfg()
    # 无策略 → 校验失败阻断恢复 & 一般故障自动恢复失败保留暂停
    t_major = recovery_service.report_fault(db_session, kind="safety")
    out_m = recovery_service.run_precheck(db_session, s, t_major.fault_id)
    assert out_m.precheck_status == "failed" and out_m.final_result == "precheckFailed"
    assert out_m.residual_risk
    with pytest.raises(AppError) as ei:
        recovery_service.confirm_recovery(db_session, s, t_major.fault_id)
    assert ei.value.code == ErrorCode.VALIDATION

    t_gen = recovery_service.report_fault(db_session, kind="generalTech")
    out_g = recovery_service.auto_recover_general(db_session, s, t_gen.fault_id)
    assert out_g.final_result == "autoRecoverFailed" and out_g.precheck_status == "failed"
    assert out_g.recovery_executed_at is None

    # 查询与按严重级筛选
    assert len(recovery_service.list_faults(db_session)) == 2
    assert len(recovery_service.list_faults(db_session, severity="major")) == 1
    assert recovery_service.get_fault(db_session, t_gen.fault_id).fault_id == t_gen.fault_id
    assert recovery_service.get_fault(db_session, "nope") is None


def test_fault_recovery_full_lifecycle_with_active_strategy(db_session) -> None:
    s = _cfg()
    _seed_strategy_history(db_session)
    strategy_service.ensure_initial_version(db_session, s)
    assert recovery_service.optimize_allowed(db_session, s)[0] is True

    # 一般故障自动恢复成功
    t_gen = recovery_service.report_fault(db_session, kind="generalTech")
    out_g = recovery_service.auto_recover_general(db_session, s, t_gen.fault_id)
    assert out_g.precheck_status == "passed" and out_g.final_result == "autoRecovered"
    assert out_g.recovery_executed_at is not None

    # 重大故障不可自动恢复、阻断优化；仅 precheck 不构成同意
    t_maj = recovery_service.report_fault(db_session, kind="dataTrust")
    with pytest.raises(AppError) as ei:
        recovery_service.auto_recover_general(db_session, s, t_maj.fault_id)
    assert ei.value.code == ErrorCode.RECOVERY_NEED_CONFIRM

    allowed, reason = recovery_service.optimize_allowed(db_session, s)
    assert allowed is False and "待用户确认" in reason

    pre = recovery_service.run_precheck(db_session, s, t_maj.fault_id)
    assert pre.precheck_status == "passed" and pre.precheck_report["passed"] is True
    assert len(pre.precheck_report["steps"]) == 10
    checks = {c["key"]: c for c in pre.precheck_report["detail"]["checks"]}
    assert len(checks) == 11
    assert {"load", "params", "range", "deps", "replay", "no_mix", "version_ref", "audit"} <= set(
        checks
    )
    assert all(checks[k]["passed"] is True for k in ("replay", "safety", "constraint"))
    assert pre.user_confirmed is False
    assert recovery_service.optimize_allowed(db_session, s)[0] is False

    # 用户确认后恢复优化并记录确认人/时间/结果
    conf = recovery_service.confirm_recovery(db_session, s, t_maj.fault_id, confirmed_by="alice")
    assert conf.user_confirmed is True and conf.user_confirmed_at is not None
    assert conf.recovery_executed_at is not None and "alice" in conf.final_result
    assert recovery_service.optimize_allowed(db_session, s)[0] is True


# ============================================================
# 5. 故障注入（上传超时 / 回读 / 同步失败 / 损坏 / LLM）
# ============================================================
def test_fault_injection_upload_and_reconcile(db_session, test_settings, monkeypatch) -> None:
    from app.services import plan_upload

    # 超时 → unknown → 不盲目重发
    sid1 = _seed_draft_session(db_session, D)
    calls = {"n": 0}

    def _timeout(self, _p):
        calls["n"] += 1
        raise AppError(ErrorCode.EXTERNAL_TIMEOUT, "请求超时")

    monkeypatch.setattr(GarminAdapter, "upload_workout", _timeout)
    assert plan_service.upload_session(db_session, sid1, test_settings).status == "unknown"
    second = plan_service.upload_session(db_session, sid1, test_settings)
    assert second.status == "unknown" and calls["n"] == 1 and "回读" in (second.message or "")

    # 非超时失败 → failed，可重试
    sid2 = _seed_draft_session(db_session, D + dt.timedelta(days=1))
    calls2 = {"n": 0}

    def _val_err(self, _p):
        calls2["n"] += 1
        raise AppError(ErrorCode.VALIDATION, "参数非法")

    monkeypatch.setattr(GarminAdapter, "upload_workout", _val_err)
    assert plan_service.upload_session(db_session, sid2, test_settings).status == "failed"
    assert plan_service.upload_session(db_session, sid2, test_settings).status == "failed"
    assert calls2["n"] == 2

    # 回读核对：命中 vs 未命中
    monkeypatch.setattr(
        plan_upload,
        "scheduled_on",
        lambda _s, _d: [
            {
                "itemType": "workout",
                "workoutId": 123,
                "id": 456,
                "title": f"{D.strftime('%m%d')}-轻松跑",
            }
        ],
    )
    assert plan_service.reconcile_unknown(db_session, sid1, test_settings).status == "scheduled"
    assert db_session.get(TrainingSessionRow, sid1).garmin_workout_id == 123

    monkeypatch.setattr(plan_upload, "scheduled_on", lambda _s, _d: [])
    res_nf = plan_service.reconcile_unknown(db_session, sid2, test_settings)
    assert res_nf.status == "failed" and "可安全重传" in (res_nf.message or "")


def test_fault_injection_garmin_sync_and_corrupt_raw(test_settings, monkeypatch) -> None:
    monkeypatch.setattr(GarminAdapter, "client", lambda self: SimpleNamespace())
    monkeypatch.setattr(
        GarminAdapter, "_fetch",
        lambda self, g, ds, d: {} if ds == "spo2" else {"dataset": ds},
    )
    res_part = GarminAdapter(test_settings).sync_day(D)
    assert res_part.status == "partial" and res_part.missing == ["spo2"]
    assert "spo2" not in res_part.written

    def _net_err(self, g, ds, d):
        raise RuntimeError("网络中断")

    monkeypatch.setattr(GarminAdapter, "_fetch", _net_err)
    res_fail = GarminAdapter(test_settings).sync_day(D)
    assert res_fail.status == "failed" and len(res_fail.errors) == len(DATASETS)

    # 损坏 JSON → DATA_CORRUPT (500)
    adapter = GarminAdapter(test_settings)
    for ds, bad_txt in (("daily_summary", "{ bad"), ("sleep", "]]broken[[")):
        p = adapter._raw_path(ds, D)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(bad_txt, encoding="utf-8")
    with pytest.raises(AppError) as ei1:
        adapter.read_raw("daily_summary", D)
    assert ei1.value.code == ErrorCode.DATA_CORRUPT and ei1.value.http_status == 500
    with pytest.raises(AppError) as ei2:
        adapter.standardize(D)
    assert ei2.value.code == ErrorCode.DATA_CORRUPT


@pytest.mark.parametrize(
    ("content", "exc", "req_keys", "expect_code"),
    [
        (None, RuntimeError("connection reset"), (), ErrorCode.EXTERNAL_UNKNOWN),
        ("抱歉，无法完成", None, (), ErrorCode.LLM_INVALID_OUTPUT),
        ('{"summary": "ok"}', None, ("summary", "over_under"), ErrorCode.LLM_INVALID_OUTPUT),
        ('```json\n{"summary": "ok", "over_under": "无"}\n```', None,
         ("summary", "over_under"), None),
    ],
)
def test_fault_injection_llm_chat_json(
    monkeypatch, content, exc, req_keys, expect_code
) -> None:
    def _create(**_kw):
        if exc is not None:
            raise exc
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
        )

    fake = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_create)))
    monkeypatch.setattr(LlmAdapter, "_get_client", lambda self: fake)
    adapter = LlmAdapter(Settings(_env_file=None))  # type: ignore[call-arg]
    if expect_code is not None:
        with pytest.raises(AppError) as ei:
            adapter.chat_json([{"role": "user", "content": "hi"}], required_keys=req_keys)
        assert ei.value.code == expect_code
    else:
        assert adapter.chat_json([{"role": "user", "content": "hi"}], required_keys=req_keys)[
            "summary"
        ] == "ok"


# ============================================================
# 6. 消息子系统（§19.7 共 12 项）
# ============================================================
def test_messages_subsystem_full_contract(db_session) -> None:
    # 空列表
    assert notify_service.list_messages(db_session) == ([], 0)

    store = StrategyVersionStore(db_session)
    vid = store.create_version(
        payload={"season": "summer", "focus": "夏季有氧"},
        change_type=StrategyChangeType.AI_OPTIMIZE, change_reason="AI 优化", created_by="system",
    ).strategy_version_id
    store.activate(vid)
    ev = store.append_event(event_type="rollback", current_version_id=vid, target_version_id=vid)

    # 策略变化发消息、含必填字段、关联版本与事件、正常级别 vs 失败/需确认高重要级
    m1 = notify_service.notify_strategy_change(
        db_session, change_type="aiOptimize", version_number="season-1.0.0",
        version_id=vid, event_id=ev.event_id, reason="提升夏季有氧比例",
        key_changes="endurance_ratio 0.5→0.6",
    )
    assert m1.send_status == NotifyStatus.SENT.value
    assert m1.category == MessageCategory.STRATEGY_VERSION
    assert m1.importance == MessageImportance.NORMAL
    assert m1.title and m1.at is not None and m1.link
    assert m1.ref_type == "strategy_version" and m1.ref_id == vid
    for tok in ("事件类型", "相关策略版本", "变更原因", "关键变化概况", "执行结果"):
        assert tok in m1.body

    m2 = notify_service.notify_strategy_change(
        db_session, change_type="autoRollback", version_number="v2", version_id=vid,
        has_failure=True, needs_user_confirm=True,
    )
    assert m2.importance == MessageImportance.HIGH and "等待用户确认" in m2.body

    # 列表查看与标记已读不改策略状态；已读 ≠ 已解决
    assert len(notify_service.list_messages(db_session)[0]) == 2
    assert store.get_version(vid).status == StrategyStatus.ACTIVE.value
    r_read = notify_service.mark_read(db_session, m1.message_id)
    assert r_read.is_read is True and r_read.is_resolved is False
    assert store.get_version(vid).status == StrategyStatus.ACTIVE.value
    assert notify_service.mark_resolved(db_session, m1.message_id).is_resolved is True

    # 发送失败记录 + 未读统计 + 类别/关键词过滤
    db_session.add(
        MessageRow(
            message_id="m-fail", category=MessageCategory.RISK.value,
            importance=MessageImportance.HIGH.value, title="风险提示 B", body="",
            send_status=NotifyStatus.FAILED.value,
        )
    )
    db_session.commit()
    items, unread = notify_service.list_messages(db_session)
    assert len(items) == 3 and unread == 2
    assert any(m.send_status == NotifyStatus.FAILED.value for m in items)
    by_cat, _ = notify_service.list_messages(db_session, category=MessageCategory.RISK.value)
    assert len(by_cat) == 1 and by_cat[0].title == "风险提示 B"
    by_q, _ = notify_service.list_messages(db_session, q="策略")
    assert len(by_q) >= 1 and all("策略" in (m.title + m.body) for m in by_q)

    notify_service.mark_all_read(db_session)
    assert notify_service.list_messages(db_session)[1] == 0

    # 删除消息不删除底层策略事件审计
    assert notify_service.delete_messages(db_session, [m1.message_id, m2.message_id, "m-fail"]) == 3
    assert notify_service.list_messages(db_session)[0] == []
    assert len(store.list_events(event_type="rollback")) == 1


# ============================================================
# 7. 阶段三 HTTP 接口端到端（策略 / 消息 / 故障）
# ============================================================
@pytest.fixture()
def stage3_client() -> Iterator[tuple[TestClient, object]]:
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False},
                        poolclass=StaticPool)
    SQLModel.metadata.create_all(eng)

    def _override_session() -> Iterator[Session]:
        with Session(eng) as s:
            yield s

    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[get_settings] = lambda: _cfg()
    with TestClient(app) as c:
        yield c, eng
    app.dependency_overrides.clear()


def test_stage3_api_no_history_and_error_paths(stage3_client) -> None:
    c, _ = stage3_client
    cur = c.get("/api/strategy/current")
    assert cur.status_code == 200 and cur.json()["status"] == "active"
    assert cur.json()["version_number"] == "season-1.0.0"

    vs = c.get("/api/strategy/versions").json()["versions"]
    assert len(vs) == 1
    vid = vs[0]["strategy_version_id"]
    assert c.get(f"/api/strategy/versions/{vid}").json()["strategy_version_id"] == vid
    assert c.get("/api/strategy/versions?change_type=autoRollback").json()["versions"] == []

    nf = c.get("/api/strategy/versions/nope")
    assert nf.status_code == 404 and nf.json()["error"]["code"] == "E_NOT_FOUND"
    assert c.post(f"/api/strategy/{vid}/validate").json()["status"] == "invalid"
    assert len(c.get("/api/strategy/events").json()["events"]) >= 1
    assert c.get("/api/messages").json() == {"items": [], "unread_count": 0}
    assert c.post("/api/messages/nope/read").status_code == 404

    # 无历史恢复 → 409 冲突
    res_409 = c.post(f"/api/strategy/{vid}/restore", json={"reason": "尝试恢复"})
    assert res_409.status_code == 409 and res_409.json()["error"]["detail"]["conflicts"]

    # 未校验直接确认故障 → 400；不存在 precheck → 404
    fid = c.post("/api/ops/faults", json={"kind": "safety"}).json()["fault_id"]
    assert c.post(f"/api/ops/faults/{fid}/confirm").status_code == 400
    assert c.get("/api/ops/faults/nope/precheck").status_code == 404


def test_stage3_api_seeded_flows(stage3_client) -> None:
    c, eng = stage3_client
    with Session(eng) as s:
        _seed_strategy_history(s)
    c.get("/api/strategy/current")

    # 优化 + 三层 diff
    opt = c.post(
        "/api/strategy/optimize",
        json={"payload": {"season": "summer", "focus": "高温适应"}, "change_reason": "接口优化"},
    )
    assert opt.status_code == 200 and opt.json()["version_number"] == "season-1.0.1"
    assert opt.json()["status"] == "verified"

    vs = c.get("/api/strategy/versions").json()["versions"]
    diff = c.get(
        f"/api/strategy/diff?from_id={vs[0]['strategy_version_id']}"
        f"&to_id={vs[-1]['strategy_version_id']}"
    ).json()
    assert {"summary", "key_changes", "full_diff"} <= set(diff)
    assert "包含未发生变化的项目" in diff["full_diff"]["note"] and diff["full_diff"]["payload"]

    # 恢复 → 产生消息 → 已读 → 解决 → 删除
    vid = vs[0]["strategy_version_id"]
    assert c.post(f"/api/strategy/{vid}/restore", json={"reason": "手动恢复"}).status_code == 200
    msgs = c.get("/api/messages").json()
    assert msgs["unread_count"] == 1 and msgs["items"][0]["is_read"] is False
    mid = msgs["items"][0]["message_id"]
    assert c.post(f"/api/messages/{mid}/read").json()["is_read"] is True
    assert c.post(f"/api/messages/{mid}/resolve").json()["is_resolved"] is True
    assert c.request("DELETE", "/api/messages", json={"ids": [mid]}).json()["deleted"] == 1
    assert c.get("/api/messages").json()["items"] == []

    # 故障登记 → 列表 → 校验通过 → 确认恢复
    f = c.post(
        "/api/ops/faults",
        json={"kind": "safety", "impact_scope": "安全策略", "fix_measures": "已修复"},
    ).json()
    assert f["severity"] == "major"
    fid = f["fault_id"]
    assert len(c.get("/api/ops/faults").json()["faults"]) == 1
    assert c.get(f"/api/ops/faults/{fid}/precheck").json()["fault"]["precheck_status"] == "passed"
    assert c.post(f"/api/ops/faults/{fid}/confirm").json()["user_confirmed"] is True


# ============================================================
# 8. 运行时配置、通用 LLM 兼容、晚间本地刷新与平滑迁移
# ============================================================
def test_llm_think_strip_fallback_and_reasoning_params(tmp_path: Path) -> None:
    assert _parse_json('<think>\n思考 {ignored}\n</think>\n```json\n{"ok": true, "n": 2}\n```') == {
        "ok": True, "n": 2
    }

    # response_format 被拒时回退重试
    calls: list[dict] = []

    def _create_fallback(**kw):
        calls.append(kw)
        if "response_format" in kw:
            raise RuntimeError("Error code: 400 - response_format json_object is unsupported")
        msg = SimpleNamespace(content='<think>r</think>{"sport": "running", "ok": true}')
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    adapter = LlmAdapter(
        make_settings(tmp_path),
        runtime=LlmRuntimeConfig(
            provider="custom", base_url="https://example.com/v1", api_key="sk-test-key",
            model_daily="claude-sonnet", model_reasoning="claude-opus",
        ),
    )
    adapter._client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=_create_fallback))
    )
    assert adapter.chat_json([{"role": "user", "content": "hi"}], required_keys=("ok",)) == {
        "sport": "running", "ok": True
    }
    assert len(calls) == 2 and "response_format" in calls[0] and "response_format" not in calls[1]

    # reasoning 模型跳过 response_format / temperature，且拉高 max_tokens >= 8192
    captured: dict = {}

    def _create_reason(**kw):
        captured.clear()
        captured.update(kw)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content='{"summary": "ok"}'),
                                     finish_reason="stop")]
        )

    adapter2 = LlmAdapter(
        make_settings(tmp_path, llm_api_key=SecretStr("sk-123")),
        runtime=LlmRuntimeConfig(api_key="sk-123", model_reasoning="deepseek-reasoner"),
    )
    adapter2._client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=_create_reason))
    )
    out = adapter2.chat_json(
        [{"role": "user", "content": "hi"}],
        model="deepseek-reasoner", max_tokens=2000, required_keys=("summary",),
    )
    assert out == {"summary": "ok"} and captured["max_tokens"] >= 8192
    assert "response_format" not in captured and "temperature" not in captured


def test_runtime_config_evening_sync_plan_link_and_migrate(
    db_session, tmp_path: Path, monkeypatch
) -> None:
    s = make_settings(tmp_path, llm_api_key=SecretStr("sk-env-123456"))
    monkeypatch.setattr("app.api.ops.get_settings", lambda: s)

    # 密钥脱敏 + 空密钥更新保留旧值
    save_llm_config(
        db_session, provider="gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        model_daily="gemini-2.5-flash", model_reasoning="gemini-2.5-pro",
        api_key="sk-db-secret-9999",
    )
    view = get_runtime_config(db_session)
    assert view.llm.provider == "gemini" and view.llm.has_api_key is True
    assert view.llm.api_key_masked == "sk-***9999"
    assert "9999" not in (view.llm.api_key_masked or "")[:-4]

    update_runtime_config(
        SystemConfigUpdateRequest(
            llm=LlmConfigUpdate(
                provider="deepseek", base_url="https://api.deepseek.com/v1",
                model_daily="deepseek-chat", model_reasoning="deepseek-reasoner", api_key="",
            ),
            hr_max_bpm=182, hr_rest_bpm=50,
        ),
        db_session,
    )
    assert effective_llm_config(db_session, s).api_key == "sk-db-secret-9999"
    assert health(db_session).status in ("ok", "degraded")

    # 晚间本地同步 + 调度器注册
    class _FakeGarmin:
        def sync_day(self, d, *, datasets=None):
            return SimpleNamespace(written=["activities"], skipped=[], errors={})

        def refresh_day(self, d, *, datasets=None, **_kw):
            return SimpleNamespace(
                written=[], superseded=[], skipped=list(datasets or []), missing=[], errors={}
            ), {}

        def standardize(self, d):
            return StandardDaily(date=d)

    out = run_local_evening_sync(db_session, s, garmin=_FakeGarmin(), today=dt.date(2026, 12, 1))
    assert out["ok"] is True and out["load_updated"] is True
    assert out["today_refresh"]["refreshed"] is True
    assert sched.build_scheduler().get_job("local_evening_sync") is not None

    # build_today_plan 回填 today_plan_id 到日报 payload
    rep = DailyReport(
        date=D,
        quality=grade(D, QualityLevel.ADJUSTMENT, {"resting_heart_rate"}),
        risk=evaluate(RiskInput(on_date=D, acwr_ratio=1.6, hrv_status="LOW")),
        version=1,
    )
    assert rep.risk.priority is PriorityLevel.REST
    db_session.add(DailyReportRow(date=D, payload=rep.model_dump(mode="json"), version=1))
    db_session.commit()
    ts = build_today_plan(db_session, D, s)
    assert ts is not None
    row = db_session.exec(select(DailyReportRow).where(DailyReportRow.date == D)).first()
    assert row is not None and row.payload["today_plan_id"] == ts.id

    # backup_and_upgrade 存量库无 alembic_version 自动备份并 stamp，二次运行幂等
    backend_dir = Path(__file__).resolve().parents[1]
    db = tmp_path / "health.db"
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "app" / "db" / "migrations"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db}")
    command.upgrade(cfg, "head")
    with sqlite3.connect(db) as conn:
        conn.execute("DROP TABLE alembic_version")
    res = backup_and_upgrade(db)
    assert res["stamped"] == "head" and res["backup"] and Path(res["backup"]).exists()
    res2 = backup_and_upgrade(db)
    assert res2["already_head"] is True and res2["migrated"] is False


# ============================================================
# 9. 多源冲突接线与降级
# ============================================================
def test_conflict_wiring_and_degrade(db_session, test_settings) -> None:
    def _ref(source: str, day: dt.date) -> RawDailyRef:
        return RawDailyRef(
            source=source, dataset="daily_summary", date=day,
            path=f"{source}/daily_summary/{day.isoformat()}.json",
            fetched_at=dt.datetime.combine(day, dt.time(7, 0)),
        )

    assert detect_day_conflicts(
        StandardDaily(date=D, resting_heart_rate=50, source_refs=[_ref("garmin", D)])
    ) == []
    with pytest.raises(NotImplementedError):
        detect_day_conflicts(
            StandardDaily(
                date=D, resting_heart_rate=50,
                source_refs=[_ref("garmin", D), _ref("other_source", D)],
            )
        )

    # 冲突写入证据但不产生独立规则、也不抵消 P1 危险信号
    a1 = evaluate(RiskInput(on_date=D, conflicts=["resting_heart_rate"]))
    assert a1.evidence["conflicts"] == ["resting_heart_rate"] and a1.triggered_rules == []
    a2 = evaluate(RiskInput(
        on_date=D, acwr_ratio=1.6, hrv_status="LOW",
        sleep_score=85, body_battery_morning=85, conflicts=["resting_heart_rate"],
    ))
    assert a2.priority is PriorityLevel.REST and blocks_generate(a2) is True

    # 日报生成遇到多源 NotImplementedError 时降级到 limitations
    d20 = dt.date(2026, 10, 20)
    for day in (d20 - dt.timedelta(days=1), d20):
        upsert_standard(
            db_session,
            StandardDaily(
                date=day, resting_heart_rate=50, max_heart_rate=180, hrv_last_night_avg=60.0,
                sleep_duration_sec=8 * 3600, steps=8000, body_battery_wake=70,
                source_refs=[_ref("garmin", day), _ref("other_source", day)]
                if day == d20 else [_ref("garmin", day)],
            ),
        )
    db_session.commit()
    rep = generate_daily(db_session, d20, test_settings)
    assert any("多源冲突检测未接入" in item for item in rep.limitations)
    assert rep.quality.conflicts == []
