"""v4.5 12+1 周真实滚动、蓝图动态排课、夜班门禁、确认锁定与每日计划传导契约测试。"""

from __future__ import annotations

import datetime as dt

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import Settings
from app.db.models import DailyPlanProposalRow, DailyReportRow, TrainingSessionRow
from app.domain.plan12w_templates import WeekSchedulingSignals, build_week_days_with_outcome
from app.domain.strength_templates import build_strength_session
from app.domain.training_profile import TrainingProfile
from app.errors import AppError
from app.main import app
from app.schemas.domain import DailyReport, DataQualityReport, RiskAssessment, StandardDaily
from app.schemas.enums import DataState, ErrorCode, PriorityLevel, QualityGrade, QualityLevel, Sport
from app.services.daily_coach_service import generate_daily_proposal
from app.services.plan12w_service import (
    generate_plan12w,
    latest_confirmed_weekly_plan,
    update_plan12w_schedule,
)
from app.services.plan_service import (
    confirm_weekly_plan,
    generate_weekly_plan,
    latest_weekly_plan,
    sync_weekly_plan_to_garmin,
    unlock_weekly_plan,
)
from app.storage.standard_store import upsert_standard


def _settings(tmp_path) -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        raw_data_dir=tmp_path / "raw",
        db_path=tmp_path / "db" / "health.db",
        audit_dir=tmp_path / "audit",
        garmin_tokenstore=tmp_path / "tokens",
    )


def _make_session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    return Session(engine)


# ============================================================
# 1. 真实 13 周滚动周期 + 保护已确认周 + 夜班声明继承 & 门禁
# ============================================================
def test_true_13_week_rolling_and_night_shift_gate(tmp_path):
    s = _settings(tmp_path)
    w1 = dt.date(2026, 10, 5)
    w2 = w1 + dt.timedelta(days=7)
    w3 = w1 + dt.timedelta(days=14)
    night_w1 = w1 + dt.timedelta(days=2)

    with _make_session() as sess:
        # 初始生成：勾选 W1 夜班但未「确定」锁定 -> W1 也不出课表
        p0 = generate_plan12w(
            sess,
            s,
            start_date=w1,
            night_shift_days=[night_w1],
            no_night_shift_weeks=[],
            confirmed_schedule_weeks=[],
        )
        assert p0.start_date == w1
        assert latest_weekly_plan(sess, w1) is None
        assert latest_weekly_plan(sess, w2) is None

        # 锁定 W1 后滚动：只出 W1，W2 未声明仍不出
        p1 = generate_plan12w(
            sess,
            s,
            start_date=w1,
            night_shift_days=[night_w1],
            no_night_shift_weeks=[],
            confirmed_schedule_weeks=[w1],
        )
        assert p1.start_date == w1
        assert latest_weekly_plan(sess, w1) is not None
        assert latest_weekly_plan(sess, w2) is None

        # 确认 W1，并开启第 2 周滚动（勾选并锁定 W2 无夜班）
        confirm_weekly_plan(sess, w1, s)
        p1_v2 = generate_plan12w(
            sess,
            s,
            start_date=w1,
            night_shift_days=None,
            no_night_shift_weeks=[w2],
            confirmed_schedule_weeks=[w1, w2],
        )
        assert p1_v2.start_date == w1
        # 已确认的 W1 绝不被新草稿覆盖
        w1_latest = latest_weekly_plan(sess, w1)
        assert w1_latest is not None and w1_latest.status == "confirmed"
        # W2 已声明并锁定无夜班 -> 生成 W2
        assert latest_weekly_plan(sess, w2) is not None

        # 滚动到第 3 周（w3）：仍延续 cycle start = w1（不重置为 W1！），
        # 且因 W3 未勾选夜班也未标记本周无夜班 -> 不出 W3 计划
        p_roll3 = generate_plan12w(
            sess,
            s,
            start_date=w3,
            night_shift_days=None,
            no_night_shift_weeks=None,
        )
        assert p_roll3.start_date == w1
        assert night_w1 in p_roll3.night_shift_days
        assert w2 in p_roll3.no_night_shift_weeks
        assert latest_weekly_plan(sess, w3) is None

        # 静默勾选 W3 无夜班但尚未点击「确定」锁定 -> 单周与滚动均被门禁拦住
        update_plan12w_schedule(
            sess,
            s,
            anchor_date=w3,
            night_shift_days=[],
            no_night_shift_weeks=[w3],
            confirmed_schedule_weeks=[],
        )
        with pytest.raises(AppError) as ei:
            generate_weekly_plan(sess, w3, s)
        assert ei.value.code == ErrorCode.VALIDATION

        # 点击「确定」锁定 W3 后即可生成（与 12 周滚动共用同一引擎）
        update_plan12w_schedule(
            sess,
            s,
            anchor_date=w3,
            night_shift_days=[],
            no_night_shift_weeks=[w3],
            confirmed_schedule_weeks=[w3],
        )
        w3_plan = generate_weekly_plan(sess, w3, s)
        assert w3_plan is not None
        assert len(w3_plan.days) == 7


# ============================================================
# 2. 目标负荷系数多档梯度（跑步解除封顶 + 力量 4 档平滑）
# ============================================================
def test_load_factor_multi_tier_running_and_strength():
    mon = dt.date(2026, 10, 12)  # 秋季，5 练
    prof = TrainingProfile()

    run_totals = {}
    for idx, lf in ((0, 1.00), (1, 1.10), (2, 1.20), (10, 1.30)):
        res = build_week_days_with_outcome(
            mon,
            phase="build" if idx >= 2 else "base",
            night_shift_days=set(),
            sessions_target=5,
            profile=prof,
            week_index=idx + 1,
            load_factor=lf,
        )
        run_mins = [
            d.session.duration_min or 0
            for d in res.days
            if d.session and d.session.sport == Sport.RUNNING
        ]
        run_totals[lf] = sum(run_mins)
    assert run_totals[1.00] < run_totals[1.10] < run_totals[1.20] <= run_totals[1.30]

    # 力量 4 档：0.85 / 1.00 / 1.15 / 1.25 总组数/时长严格递增，且 target_hr_zone is None
    str_stats = {}
    for lf in (0.85, 1.00, 1.15, 1.25):
        ts = build_strength_session(mon, "build", prof, session_variant="A", load_factor=lf)
        assert ts.target_hr_zone is None
        total_sets = sum(st.sets for st in (ts.strength or []))
        total_reps = sum(st.sets * st.reps for st in (ts.strength or []))
        str_stats[lf] = (ts.duration_min or 0, total_sets, total_reps)
    assert str_stats[0.85][0] < str_stats[1.00][0] < str_stats[1.15][0] < str_stats[1.25][0]
    assert str_stats[0.85][1] < str_stats[1.00][1] < str_stats[1.15][1] < str_stats[1.25][1]


# ============================================================
# 3. 蓝图信号接入：ACWR/TSB 降载回写、EF 解耦、e1RM 吸附、肌群短板、慢性恢复、不整周切室内
# ============================================================
def test_blueprint_signals_drive_scheduling(tmp_path):
    mon = dt.date(2026, 10, 12)
    prof = TrainingProfile()

    # 3a) ACWR >= 1.35 且 TSB < -22 -> build 切 deload，系数降载并产出明确原因
    res_fat = build_week_days_with_outcome(
        mon,
        phase="build",
        sessions_target=5,
        profile=prof,
        week_index=6,
        load_factor=1.15,
        signals=WeekSchedulingSignals(acwr=1.35, tsb=-22.0),
    )
    assert res_fat.effective_phase == "deload"
    assert res_fat.effective_load_factor == pytest.approx(0.95)
    assert any("ACWR" in r for r in res_fat.adaptation_reasons)

    # 3b) 室外解耦 > 8% -> 暂停 Z4/Z5 间歇
    res_dec = build_week_days_with_outcome(
        mon,
        phase="build",
        sessions_target=5,
        profile=prof,
        week_index=6,
        load_factor=1.10,
        signals=WeekSchedulingSignals(outdoor_decoupling_pct=9.4),
    )
    assert any("解耦率" in r for r in res_dec.adaptation_reasons)
    run_zones = [
        d.session.target_hr_zone
        for d in res_dec.days
        if d.session and d.session.sport == Sport.RUNNING
    ]
    assert all(z in ("Z1", "Z2") for z in run_zones)

    # 3c) e1RM 吸附 + 肌群短板 +1 组
    ts_base = build_strength_session(mon, "build", prof, session_variant="A", load_factor=1.0)
    ts_sig = build_strength_session(
        mon,
        "build",
        prof,
        session_variant="A",
        load_factor=1.0,
        e1rm_map={"CHEST/DUMBBELL_BENCH_PRESS": 25.0},  # 25 * 0.74 / 2 = 9.25 -> snap 9.5 kg
        weak_muscles={"CHEST", "TRICEPS"},
    )
    bench_set = next(st for st in (ts_sig.strength or []) if "卧推" in st.exercise)
    assert bench_set.load_kg == 9.5
    assert sum(st.sets for st in (ts_sig.strength or [])) > sum(
        st.sets for st in (ts_base.strength or [])
    )

    # 3d) 整周降雪测试已在 test_weekly 验证；这里额外验证 12w 宏观回写 ACWR 降载
    s = _settings(tmp_path)
    with _make_session() as sess:
        from app.db.models import TrainingLoadRow

        for off in range(30):
            d = mon - dt.timedelta(days=off)
            load = 120.0 if off < 5 else 20.0
            sess.add(TrainingLoadRow(date=d, by_sport={"running": load}, combined=load))
        sess.commit()

        p12 = generate_plan12w(
            sess,
            s,
            start_date=mon,
            no_night_shift_weeks=[mon],
            confirmed_schedule_weeks=[mon],
        )
        assert p12.weeks[0].target_load_factor < 1.00
        assert "ACWR" in (p12.weeks[0].adaptation_note or "")


# ============================================================
# 4. 确认锁定 + 二次解锁（保留 confirmed）+ 传导每日计划 + 同步佳明门禁 + /evaluate 删除
# ============================================================
def test_confirm_unlock_and_daily_propagation_lifecycle(tmp_path):
    s = _settings(tmp_path)
    today = dt.date.today()
    ws = today - dt.timedelta(days=today.weekday())

    with _make_session() as sess:
        # 写入当日完整标准生理数据与日报壳，供每日教练生成今日计划
        for off in range(1, 20):
            upsert_standard(
                sess,
                StandardDaily(
                    date=today - dt.timedelta(days=off),
                    resting_heart_rate=52,
                    hrv_last_night_avg=60.0,
                    hrv_status="BALANCED",
                    sleep_duration_sec=int(7.5 * 3600),
                    sleep_score=82,
                    body_battery_morning=80,
                ),
            )
        upsert_standard(
            sess,
            StandardDaily(
                date=today,
                resting_heart_rate=52,
                hrv_last_night_avg=61.0,
                hrv_status="BALANCED",
                sleep_duration_sec=int(7.5 * 3600),
                sleep_score=84,
                body_battery_morning=82,
            ),
        )
        sess.add(
            DailyReportRow(
                date=today,
                payload=DailyReport(
                    date=today,
                    quality=DataQualityReport(
                        date=today,
                        level=QualityLevel.ADJUSTMENT,
                        grade=QualityGrade.OK,
                    ),
                    risk=RiskAssessment(
                        date=today,
                        priority=PriorityLevel.MAINTAIN,
                        data_state=DataState.FULL,
                        rule_version="1.2.0",
                        decided_at=dt.datetime.now(),
                    ),
                ).model_dump(mode="json"),
                version=1,
            )
        )
        sess.commit()

        # 生成本周草稿：未确认前，每日教练不得读取草稿；草稿禁止同步佳明
        draft = generate_weekly_plan(sess, ws, s, no_night_shift=True)
        assert draft.status == "draft"
        assert latest_confirmed_weekly_plan(sess, ws) is None

        prop_before = generate_daily_proposal(sess, today, s, use_llm=False)
        assert prop_before.original_session is None

        with pytest.raises(AppError) as ei:
            sync_weekly_plan_to_garmin(sess, ws, s)
        assert ei.value.code == ErrorCode.VALIDATION

        # 确认本周最终计划 -> 立即传导刷新今日每日计划
        confirmed = confirm_weekly_plan(sess, ws, s)
        assert confirmed.status == "confirmed"
        assert confirmed.propagation_note is not None

        today_entry = next(d for d in confirmed.days if d.date == today)
        latest_prop = sess.exec(
            select(DailyPlanProposalRow)
            .where(
                DailyPlanProposalRow.date == today,
                DailyPlanProposalRow.status != "superseded",
            )
            .order_by(DailyPlanProposalRow.created_at.desc())  # type: ignore[attr-defined]
        ).first()
        assert latest_prop is not None
        if today_entry.session is not None:
            assert latest_prop.original_session is not None
            assert latest_prop.original_session["name"] == today_entry.session.name
            ts_row = sess.get(TrainingSessionRow, f"session-{today.isoformat()}")
            assert ts_row is not None

        # 解锁修改：追加草稿版本，但数据库保留原 confirmed 版本供每日计划继续读取
        unlocked = unlock_weekly_plan(sess, ws, s)
        assert unlocked.status == "draft"
        assert unlocked.version == confirmed.version + 1
        assert unlocked.has_confirmed_version is True
        still_confirmed = latest_confirmed_weekly_plan(sess, ws)
        assert still_confirmed is not None and still_confirmed.version == confirmed.version

        # 确认 /api/plan/weekly/{ws}/evaluate 已删除
        client = TestClient(app)
        resp = client.post(f"/api/plan/weekly/{ws.isoformat()}/evaluate")
        assert resp.status_code in (404, 405)
