"""Phase 3 单元测试：历史运动能力回溯评估 + 双层滚动 12 周计划 + 周课表同步课程库。"""

from __future__ import annotations

import datetime as dt
import json

from pydantic import SecretStr
from sqlmodel import Session, SQLModel, create_engine

from app.config import Settings
from app.db.models import DailyReportRow, TrainingLoadRow
from app.domain.capability import summarize_history
from app.domain.plan_rules import check_plan, has_hard_block
from app.schemas.domain import StandardDaily, TrainingSession, WeekPlanDay
from app.schemas.enums import SessionStatus, Sport
from app.services.capability_service import assess_athlete_capability
from app.services.plan12w_service import generate_plan12w
from app.services.plan_service import latest_weekly_plan, sync_weekly_plan_to_garmin
from app.storage.standard_store import upsert_standard

TODAY = dt.date(2026, 12, 3)


def _settings(tmp_path, **kw) -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        raw_data_dir=tmp_path / "raw",
        db_path=tmp_path / "db" / "health.db",
        audit_dir=tmp_path / "audit",
        garmin_tokenstore=tmp_path / "tokens",
        **kw,
    )


def _seed_history(session: Session, settings: Settings, days: int = 35) -> None:
    act_dir = settings.raw_data_dir / "garmin" / "activities"
    act_dir.mkdir(parents=True, exist_ok=True)

    for i in range(days):
        d = TODAY - dt.timedelta(days=i)
        upsert_standard(
            session,
            StandardDaily(
                date=d,
                resting_heart_rate=52,
                hrv_last_night_avg=58.0,
                hrv_status="BALANCED",
                sleep_duration_sec=int(7.5 * 3600),
                sleep_score=80,
                body_battery_morning=78,
                weight_kg=70.0,
            ),
        )
        load_val = 45.0 if i % 2 == 0 else 0.0
        session.add(
            TrainingLoadRow(
                date=d,
                by_sport={"running": load_val} if load_val else {},
                combined=load_val,
                method="mixed_banister_strength_v2",
            )
        )
        if i % 4 == 0:
            acts = [
                {
                    "activityId": 10000 + i,
                    "activityType": {"typeKey": "running"},
                    "duration": 2700,
                    "distance": 7500,
                    "averageHR": 144,
                }
            ]
            (act_dir / f"{d.isoformat()}.json").write_text(
                json.dumps(acts), encoding="utf-8"
            )
        elif i % 4 == 2:
            acts = [
                {
                    "activityId": 20000 + i,
                    "activityType": {"typeKey": "strength_training"},
                    "duration": 2400,
                    "summarizedExerciseSets": [
                        {"category": "SQUAT", "subCategory": "GOBLET_SQUAT", "sets": 3}
                    ],
                }
            ]
            (act_dir / f"{d.isoformat()}.json").write_text(
                json.dumps(acts), encoding="utf-8"
            )
    session.commit()


def test_summarize_history_excludes_activity_ids_and_computes_peaks():
    dailies = [
        StandardDaily(date=TODAY - dt.timedelta(days=i), resting_heart_rate=50 + (i % 3))
        for i in range(30)
    ]
    acts = {
        TODAY - dt.timedelta(days=2): [
            {
                "activityId": "secret-id-123",
                "activityType": {"typeKey": "running"},
                "duration": 3000,
                "distance": 9000,
                "averageHR": 146,
            }
        ],
        TODAY - dt.timedelta(days=120): [
            {
                "activityId": "old-peak-999",
                "activityType": {"typeKey": "running"},
                "duration": 4200,
                "distance": 14000,
                "averageHR": 152,
            }
        ],
    }
    loads = {TODAY - dt.timedelta(days=2): 60.0}
    summary = summarize_history(dailies, acts, loads, as_of=TODAY)
    dumped = json.dumps(summary)
    assert "secret-id-123" not in dumped
    assert "old-peak-999" not in dumped
    assert summary["recent"]["running"]["count"] == 1
    assert summary["all_time_peaks"]["longest_run_km"] == 14.0


def test_assess_capability_uses_reasoning_llm_and_falls_back(tmp_path, monkeypatch):
    """v4.2：去除 AI 回溯评估，始终基于 Garmin 实测生成确定性快照且不调用大模型。"""
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    s = _settings(tmp_path, llm_api_key=SecretStr("sk-test"))

    with Session(engine) as sess:
        _seed_history(sess, s)

        def fail_if_called(*_a, **_kw):
            raise AssertionError("deterministic capability snapshot must not call LLM")

        monkeypatch.setattr("app.adapters.llm.LlmAdapter.chat_json", fail_if_called)
        prof = assess_athlete_capability(sess, s, as_of=TODAY)
        assert prof.model_used == "deterministic_v42"
        assert prof.ai_assessment["source"] == "deterministic_v42"
        assert prof.id.startswith("snapshot-")
        load_v3 = prof.metrics_summary["load_v3"]
        assert "muscle_weekly_sets_8w" in load_v3
        assert "season_weights" in load_v3

        prof2 = assess_athlete_capability(sess, s, as_of=TODAY)
        assert prof2.model_used == "deterministic_v42"
        assert prof2.version == 1


def test_generate_plan12w_rolls_with_night_shifts_and_adherence(tmp_path):
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    s = _settings(tmp_path)  # 无 LLM key：直接验证本地确定性周期 + 周细表

    with Session(engine) as sess:
        _seed_history(sess, s)
        monday = TODAY - dt.timedelta(days=TODAY.weekday())
        night1 = monday + dt.timedelta(days=1)
        # 模拟最近两周有 2 次缺练 → 触发平稳起步（4练）
        for offset in (1, 2):
            sess.add(
                DailyReportRow(
                    date=monday - dt.timedelta(days=offset),
                    payload={"yesterday_completion": {"status": "missed"}},
                    version=1,
                )
            )
        sess.commit()

        plan = generate_plan12w(
            sess,
            s,
            start_date=monday,
            night_shift_days=[night1],
            no_night_shift_weeks=[monday + dt.timedelta(days=7)],
            confirmed_schedule_weeks=[monday, monday + dt.timedelta(days=7)],
            roll_from_previous=True,
            use_llm=False,
        )
        assert len(plan.weeks) == 13
        assert plan.weeks[-1].phase == "transition"
        assert plan.goal_priorities[0] == "cardio"
        from app.domain.season_policy import get_season_policy

        expected_weights = dict(get_season_policy(monday).goal_weights)
        assert plan.goal_weights == expected_weights
        assert plan.capability_ref is not None

        # W1 与 W2 精细周计划均已落库；夜班当日（Day 0）不强休，下夜班次日避开高强度、无硬阻断
        w1 = latest_weekly_plan(sess, monday)
        w2 = latest_weekly_plan(sess, monday + dt.timedelta(days=7))
        assert w1 is not None and w2 is not None
        assert len(w1.days) == 7
        night_day = next(d for d in w1.days if d.date == night1)
        assert night_day.is_night_shift is True
        assert night_day.session is not None
        post_night_day = next(d for d in w1.days if d.date == night1 + dt.timedelta(days=1))
        if post_night_day.session is not None:
            assert post_night_day.session.target_hr_zone in ("Z1", "Z2", None)
        assert not has_hard_block(check_plan(w1.days, goal_weights=plan.goal_weights))
        # 验证训练时长均在 40-60min 之间
        for d in w1.days:
            if d.session is not None:
                assert 40 <= (d.session.duration_min or 0) <= 60


def test_plan12w_4_to_5_sessions_and_anti_insomnia_guardrails(tmp_path):
    """验证默认每周 4–5 练、三模块覆盖、防失眠护栏与分目标组休。"""
    from app.domain.plan12w_templates import build_week_days_template
    from app.domain.training_profile import DEFAULT_GOAL_WEIGHTS

    monday = dt.date(2026, 11, 30)  # 冬季（11月30日为秋季，12月1日冬季 -> 按 week_start 为秋季）

    def _counts(days):
        r = sum(
            1
            for d in days
            if d.session and d.session.sport in (Sport.RUNNING, Sport.INDOOR_CARDIO)
        )
        s = sum(1 for d in days if d.session and d.session.sport == Sport.STRENGTH)
        m = sum(1 for d in days if d.session and d.session.sport == Sport.MOBILITY)
        return r, s, m

    def _check_strength_guardrails(days):
        for d in days:
            if d.session and d.session.sport == Sport.STRENGTH:
                assert d.session.rationale and "19:30" in d.session.rationale
                assert d.session.target_hr_zone is None
                for st in d.session.strength or []:
                    assert 60 <= st.rest_sec <= 240
                    if st.load_kg is not None and "抗旋" not in st.exercise:
                        assert st.rest_sec >= 90

    def _max_streak(days) -> int:
        best = cur = 0
        for d in days:
            if d.session is not None:
                cur += 1
                best = max(best, cur)
            else:
                cur = 0
        return best

    # 0 夜班 5 练常规周（秋/春/夏 3跑+2力+2休）
    d0 = build_week_days_template(monday, phase="base", night_shift_days=set(), sessions_target=5)
    assert _counts(d0) == (3, 2, 0)
    assert not has_hard_block(check_plan(d0, goal_weights=DEFAULT_GOAL_WEIGHTS))
    _check_strength_guardrails(d0)

    # 4 练起步周（2跑+2力+3休）
    d4 = build_week_days_template(monday, phase="base", night_shift_days=set(), sessions_target=4)
    assert _counts(d4) == (2, 2, 0)
    assert not has_hard_block(check_plan(d4, goal_weights=DEFAULT_GOAL_WEIGHTS))
    _check_strength_guardrails(d4)

    # 1 夜班周：Day 0 不强休，保持 3跑+2力，下夜班次日避开高强度、无硬阻断
    d1 = build_week_days_template(
        monday, phase="build", night_shift_days={"2026-12-02"}, sessions_target=5
    )
    assert _counts(d1) == (3, 2, 0)
    assert not has_hard_block(check_plan(d1, goal_weights=DEFAULT_GOAL_WEIGHTS))

    # 2 夜班周：Day 0 不强休，同样保持 3跑+2力，两个下夜班次日均无 Z3+ 课，无硬阻断
    d2 = build_week_days_template(
        monday, phase="peak", night_shift_days={"2026-12-01", "2026-12-04"}, sessions_target=5
    )
    assert _counts(d2) == (3, 2, 0)
    assert not has_hard_block(check_plan(d2, goal_weights=DEFAULT_GOAL_WEIGHTS))

    # 减量评估周：2跑+1力+1柔韧（4练，3天休息）
    d_deload = build_week_days_template(
        monday, phase="deload", night_shift_days=set(), sessions_target=5
    )
    assert _counts(d_deload) == (2, 1, 1)
    assert not has_hard_block(check_plan(d_deload, goal_weights=DEFAULT_GOAL_WEIGHTS))
    _check_strength_guardrails(d_deload)

    # 冬季周（2026-12-07）：严格遵循冬季增肌权重与「练2休1+练2休2」
    winter_mon = dt.date(2026, 12, 7)
    w4 = build_week_days_template(
        winter_mon, phase="base", night_shift_days=set(), sessions_target=4
    )
    assert _counts(w4) == (1, 3, 0)
    assert _max_streak(w4) <= 2
    _check_strength_guardrails(w4)

    w5 = build_week_days_template(
        winter_mon, phase="build", night_shift_days=set(), sessions_target=5
    )
    assert _counts(w5) == (2, 3, 0)
    _check_strength_guardrails(w5)


def test_sync_weekly_plan_to_garmin_library_only(tmp_path, monkeypatch):
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    s = _settings(tmp_path)
    monday = dt.date(2026, 12, 7)
    uploaded: list[str] = []

    class _FakeGarmin:
        def __init__(self, _s):
            pass

        def upload_workout(self, payload):
            uploaded.append(payload["workoutName"])
            return 100 + len(uploaded)

        def update_workout(self, wid, payload):
            return wid

        def schedule_workout(self, _wid, _day):
            raise AssertionError("不得排进手表日历")

        def delete_workout(self, _wid):
            raise AssertionError("不得自动删除旧课程")

    monkeypatch.setattr("app.services.plan_upload.GarminAdapter", _FakeGarmin)

    with Session(engine) as sess:
        from app.schemas.api import WeeklyPlan
        from app.services.plan_service import confirm_weekly_plan, save_weekly_plan

        days = [
            WeekPlanDay(
                date=monday + dt.timedelta(days=i),
                weekday=i,
                session=(
                    TrainingSession(
                        id=f"s-{i}",
                        date=monday + dt.timedelta(days=i),
                        sport=Sport.RUNNING if i == 0 else Sport.MOBILITY,
                        name="有氧跑" if i == 0 else "全身拉伸",
                        duration_min=45,
                        target_hr_zone="Z2" if i == 0 else "Z1",
                        status=SessionStatus.DRAFT,
                    )
                    if i in (0, 2)
                    else None
                ),
            )
            for i in range(7)
        ]
        save_weekly_plan(sess, WeeklyPlan(week_start=monday, days=days), "draft")
        confirm_weekly_plan(sess, monday, s)
        res = sync_weekly_plan_to_garmin(sess, monday, s)
        assert res.synced_count == 2
        assert uploaded == ["1207-有氧跑", "1209-全身拉伸"]


def test_plan12w_item_parses_legacy_row_without_season():
    from app.schemas.api import Plan12Week, Plan12WeekItem

    item = Plan12WeekItem(
        week_index=1,
        week_start=dt.date(2026, 10, 12),
        week_end=dt.date(2026, 10, 18),
        phase="base",
        focus="有氧基础",
        target_load_factor=1.0,
    )
    assert item.season == ""
    assert item.season_focus == ""
    plan = Plan12Week(start_date=dt.date(2026, 10, 12), weeks=[item])
    assert len(plan.weeks) == 1
