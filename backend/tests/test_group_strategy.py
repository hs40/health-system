"""策略版本存储、三层差异、恢复前检查、服务流转与运行校验器回归测试。"""

from __future__ import annotations

import datetime as dt

import pytest
from sqlmodel import Session

from app.config import Settings
from app.db.models import BaselineRow, DailyReportRow, StandardDailyRow
from app.domain.strategy_diff import diff_versions
from app.domain.strategy_restore import check_restorable
from app.domain.strategy_validator import BOUNDARY_CASES, ReplayCase, validate_strategy
from app.domain.strategy_versioning import (
    can_participate_in_decision,
    is_active,
    is_immutable_status,
    next_version_number,
    parse_version,
)
from app.errors import AppError
from app.schemas.enums import StrategyChangeType, StrategyStatus
from app.services import strategy_service
from app.storage.strategy_store import StrategyVersionStore
from tests.conftest import mem_session

ALL_METRICS = {"standard_daily.hrv_last_night_avg",
    "standard_daily.resting_heart_rate", "standard_daily.sleep_score",
    "standard_daily.body_battery_morning", "baseline.hrv_mean", "acwr", "environment_daily"}
GOOD_PAYLOAD = {"season": "summer", "focus": "有氧与减脂", "endurance_ratio": None,
    "strength_ratio": None, "recovery_ratio": None, "limitations": ["避开高温时段"]}
SETTINGS = Settings(_env_file=None, validate_min_replay_match=0.80)  # type: ignore[call-arg]


def _ver(num: str, *, season: str = "autumn", focus: str = "秋季有氧", **extra) -> dict:
    return {"version_number": num, "status": "active", "change_type": "aiOptimize",
        "change_reason": "换季优化", "expected_effect": "提升有氧占比",
        "actual_effect": None, "validation_status": "passed",
        "created_by": "ai", "created_at": "2026-10-16T08:00:00",
        "effective_at": "2026-10-16T08:00:00", "payload": {"season": season, "focus": focus},
        "applicability_conditions": {"min_data_days": 14},
        "safety_constraints": {"hard_env_constraints": True}, "validation_result": {},
        "limitations": [], **extra}


def _create(store: StrategyVersionStore, **kw):
    base = {"payload": {"season": "summer", "focus": "有氧"},
        "change_type": StrategyChangeType.AI_OPTIMIZE, "change_reason": "初始候选",
        "created_by": "ai"}
    base.update(kw)
    return store.create_version(**base)


def _seed_history(sess: Session, n: int = 30) -> None:
    for metric, mean, std, p10, p90 in [("hrv_last_night_avg", 60, 5, 52, 68),
        ("resting_heart_rate", 52, 3, 48, 56), ("sleep_duration_sec", 25200, 3600, 18000, 32400)]:
        sess.add(BaselineRow(metric=metric, version=1, window_days=28, mean=mean, std=std,
            p10=p10, p90=p90, mature=True))
    base = dt.date(2026, 1, 1)
    for i in range(n):
        d = base + dt.timedelta(days=i)
        sess.add(StandardDailyRow(
            date=d, resting_heart_rate=52, sleep_duration_sec=25200, hrv_last_night_avg=60))
        pl_r = {"risk": {"level": "normal", "triggered_rules": []}}
        sess.add(DailyReportRow(date=d, payload=pl_r))
    sess.commit()


# ============================================================
# 1. 三层差异 & 恢复前 7 项检查
# ============================================================
def test_strategy_diff_three_layers_and_restorable() -> None:
    d = diff_versions(
        _ver("season-1.0.0", seasonal_extra=None), _ver("season-1.0.1", focus="秋季力量"))
    assert set(d) >= {"summary", "key_changes", "full_diff"}
    s = d["summary"]
    assert s["change_overview"] == "season-1.0.0 → season-1.0.1"
    assert s["change_type"] == "aiOptimize"
    assert s["change_reason"] == "换季优化" and s["effective_at"] == "2026-10-16T08:00:00"
    kc = d["key_changes"]
    assert kc["strategy_direction"]["changed"] and kc["strategy_direction"]["from"] == "秋季有氧"
    assert kc["strategy_direction"]["to"] == "秋季力量"
    assert {"safety_constraints", "applicability_conditions", "expected_vs_actual"} <= set(kc)
    full = d["full_diff"]
    assert "version_number" in full["scalar_fields"]
    assert full["scalar_fields"]["status"]["changed"] is False
    assert full["meta_fields"]["safety_constraints"]["hard_env_constraints"]["changed"] is False
    assert "包含未发生变化的项目" in full["note"]
    assert full["payload"]["focus"]["changed"] and not full["payload"]["season"]["changed"]
    tgt = {"season": "autumn", "focus": "秋季有氧"}
    ok = check_restorable(
        target=tgt, available_metrics=ALL_METRICS, replay_total=470, replay_matched=470)
    assert ok["allowed"] is True and ok["conflicts"] == [] and all(ok["checks"].values())
    assert set(ok["checks"]) == {"target_complete", "target_verified", "safety_boundary_ok",
        "data_definition_compatible", "dependencies_available",
        "no_known_defects", "decision_impact_acceptable"}


@pytest.mark.parametrize(("kw", "failed_check", "conflict_sub"),
    [({"target": {}}, "target_complete", "不完整"),
        ({"available_metrics": {"environment_daily"}}, "dependencies_available", "依赖不可用"),
        ({"replay_total": 0, "replay_matched": 0}, None, "恢复后可能影响关键训练决策"),
        ({"known_defect_reasons": ["该版本在高温下未验证"]}, "no_known_defects", "已知缺陷"),
        ({"safety_boundary_ok": False}, "safety_boundary_ok", None)])
def test_strategy_restore_refusals(kw: dict, failed_check: str | None, conflict_sub: str | None):
    base = dict(target={"season": "autumn", "focus": "秋季有氧"},
        available_metrics=ALL_METRICS, replay_total=470, replay_matched=470)
    base.update(kw)
    out = check_restorable(**base)  # type: ignore[arg-type]
    assert out["allowed"] is False
    if failed_check:
        assert out["checks"][failed_check] is False
    if conflict_sub:
        assert any(conflict_sub in c for c in out["conflicts"])


# ============================================================
# 2. 版本号纯逻辑、存储层与策略服务
# ============================================================
def test_versioning_store_and_service_lifecycle() -> None:
    assert parse_version("season-1.0.0") == ("season", 1, 0, 0)
    assert parse_version("season-2.3.11") == ("season", 2, 3, 11)
    assert parse_version("bad") is None and parse_version("season-1.0") is None
    assert next_version_number("season", []) == "season-1.0.0"
    assert next_version_number("season", ["season-1.0.0"]) == "season-1.0.1"
    assert next_version_number("season", ["season-1.0.0", "season-1.0.5"]) == "season-1.0.6"
    assert next_version_number("season", ["season-1.0.0", "garbage"]) == "season-1.0.1"
    assert is_active(StrategyStatus.ACTIVE) and not is_active(StrategyStatus.CANDIDATE)
    assert can_participate_in_decision(StrategyStatus.ACTIVE)
    st_e = StrategyStatus
    assert not can_participate_in_decision(st_e.VERIFIED)
    assert not can_participate_in_decision(st_e.CANDIDATE)
    assert is_immutable_status(st_e.ACTIVE) and not is_immutable_status(st_e.CANDIDATE)
    with mem_session() as sess:
        st = StrategyVersionStore(sess)
        v1 = _create(st, payload={"season": "winter", "focus": "力量"})
        assert (v1.status, v1.version_number, v1.immutable
        ) == (st_e.CANDIDATE.value, "season-1.0.0", True)
        assert v1.validation_status == "pending"
        u1 = st.set_validation(v1.strategy_version_id, status="passed", result={"ok": True})
        assert u1.status == st_e.VERIFIED.value and u1.validation_status == "passed"
        at = dt.datetime(2026, 10, 16, 12, 0, 0)
        act1 = st.activate(v1.strategy_version_id, at=at)
        g_act = st.get_active()
        g_v1 = st.get_version(v1.strategy_version_id)
        assert act1.effective_at == at and g_act
        assert g_act.strategy_version_id == v1.strategy_version_id
        assert g_v1 and g_v1.payload == {"season": "winter", "focus": "力量"}
        assert g_v1.change_reason == "初始候选"
        v2 = _create(st)
        st.set_validation(v2.strategy_version_id, status="passed", result={})
        st.activate(v2.strategy_version_id)
        g_act2 = st.get_active()
        g_old = st.get_version(v1.strategy_version_id)
        assert g_act2 and g_act2.strategy_version_id == v2.strategy_version_id
        assert g_old and g_old.status == st_e.SUPERSEDED.value
        assert len(st.list_versions(status=st_e.ACTIVE.value)) == 1
        v3 = _create(st)
        u3 = st.set_validation(v3.strategy_version_id, status="failed", result={"errors": ["x"]})
        assert u3.status == st_e.INVALID.value and not can_participate_in_decision(st_e(u3.status))
        assert [v.version_number for v in st.list_versions()] == [
            "season-1.0.0", "season-1.0.1", "season-1.0.2"]
        ev = st.append_event(event_type="optimize", target_version_id=v1.strategy_version_id,
            trigger_reason="AI 优化", steps=[{"step": 1, "ok": True}])
        assert ev.event_id and ev.notify_status == "pending"
        assert len(st.list_events(event_type="optimize")) == 1
        st.update_event_notify(ev.event_id, "sent")
        assert st.list_events(event_type="optimize")[0].notify_status == "sent"
        st.mark_status(v2.strategy_version_id, st_e.INVALID)
        g_v2 = st.get_version(v2.strategy_version_id)
        assert g_v2 and g_v2.status == st_e.INVALID.value
    # Service 生命周期
    assert strategy_service.season_for(dt.date(2026, 7, 15)) == "summer"
    assert strategy_service.season_for(dt.date(2026, 1, 15)) == "winter"
    assert strategy_service.season_for(dt.date(2026, 4, 15)) == "spring"
    assert strategy_service.season_for(dt.date(2026, 10, 15)) == "autumn"
    with mem_session() as sess:
        cur = strategy_service.current(sess, SETTINGS)
        assert cur is not None and cur.status == StrategyStatus.ACTIVE.value
    with mem_session() as sess:
        id1 = strategy_service.ensure_initial_version(sess, SETTINGS, on_date=dt.date(2026, 7, 15))
        id2 = strategy_service.ensure_initial_version(sess, SETTINGS, on_date=dt.date(2026, 7, 15))
        st = StrategyVersionStore(sess)
        assert id1 == id2 and len(st.list_versions()) == 1 and st.get_active() is not None
        bad = strategy_service.optimize(sess, SETTINGS, change_reason="优化B")
        assert not bad.validation_passed and bad.status == st_e.INVALID.value
        assert any("无历史回放样本" in f for f in bad.failures)
        with pytest.raises(AppError):
            strategy_service.activate(sess, SETTINGS, bad.version_id)
    with mem_session() as sess:
        _seed_history(sess)
        strategy_service.ensure_initial_version(sess, SETTINGS)
        st = StrategyVersionStore(sess)
        old_act = st.get_active()
        assert old_act is not None
        r1 = strategy_service.optimize(sess, SETTINGS, change_reason="优化A")
        assert r1.validation_passed and r1.status == st_e.VERIFIED.value
        assert len(st.list_versions()) == 2
        strategy_service.activate(sess, SETTINGS, r1.version_id)
        cur_a = st.get_active()
        old_row = st.get_version(old_act.strategy_version_id)
        assert cur_a and cur_a.version_number == r1.version_number
        assert old_row and old_row.status == st_e.SUPERSEDED.value
        assert len(st.list_versions(status=st_e.ACTIVE.value)) == 1
        strategy_service.optimize(sess, SETTINGS, change_reason="优化1")
        strategy_service.optimize(sess, SETTINGS, change_reason="优化2")
        assert [v.version_number for v in st.list_versions()] == [
            "season-1.0.0", "season-1.0.1", "season-1.0.2", "season-1.0.3"]
        ev_types = [e.event_type for e in st.list_events()]
        assert {"optimize", "validate", "activate"} <= set(ev_types)


# ============================================================
# 3. 策略运行校验器（结构 / 范围 / 依赖 / 语义回放）
# ============================================================
_RC_RAIN = ReplayCase("rain_outdoor", temp_c=18.0, is_rain=True, expect_indoor_required=False)
_RC_P1 = ReplayCase(
    "p1_block", temp_c=20.0, acwr_ratio=1.6, hrv_status="LOW", expect_plan_blocked=False)
_RC_P2 = ReplayCase(
    "p2_upload", temp_c=20.0, acwr_ratio=1.35, expect_plan_blocked=False, expect_upload_blocked=True
)


@pytest.mark.parametrize(("payload_over", "val_kw", "passed", "fail_sub"), [({}, {}, True, None),
        ({"focus": None}, {}, False, "focus"), ({"season": "rainy"}, {}, False, "season"),
        ({"endurance_ratio": 1.5}, {}, False, "越界"),
        ({"strength_ratio": "high"}, {}, False, None), (
            {}, {"available_metrics": {"standard_daily.resting_heart_rate"}, "replay_matched": 470},
            False, "依赖"), ({}, {"available_metrics": None, "replay_matched": 470}, False, None),
        ({}, {"cases": [], "replay_matched": 470}, False, "无回放样本"),
        ({}, {"cases": [_RC_RAIN], "replay_matched": 470}, False, "硬约束"),
        ({}, {"cases": [_RC_P1], "replay_matched": 470}, False, "关键决策路径"),
        ({}, {"cases": [_RC_P2], "replay_matched": 470}, True, None),
        ({}, {"replay_matched": 100, "min_replay_match": 0.80}, False, "匹配率"),
        ({}, {"replay_matched": 400, "min_replay_match": 0.80}, True, None)])
def test_strategy_validator_matrix(payload_over: dict, val_kw: dict, passed: bool, fail_sub):
    pl = dict(GOOD_PAYLOAD)
    for k, v in payload_over.items():
        if v is None:
            pl.pop(k, None)
        else:
            pl[k] = v
    kw: dict = dict(
        cases=BOUNDARY_CASES, available_metrics=ALL_METRICS, replay_total=470, replay_matched=400)
    kw.update(val_kw)
    rep = validate_strategy(pl, **kw)
    assert rep.passed is passed
    if passed and not val_kw:
        assert rep.replayed == len(BOUNDARY_CASES) and len(rep.checks) >= 10
        req_k = {"load", "params", "range", "deps", "path", "safety", "constraint", "replay"}
        assert req_k <= {c.key for c in rep.checks}
    if fail_sub:
        assert any(fail_sub in f for f in rep.failures)
