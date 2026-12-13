"""自动客观基准推导、柔韧度频次自动评级与测试课排课闭环单测。"""

from __future__ import annotations

import datetime as dt
import json

from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

from app.config import Settings
from app.domain.strength.assessment import (
    build_recommended_test_workouts,
    evaluate_field_benchmarks,
)
from app.main import app as fastapi_app
from app.schemas.api import WeeklyPlan
from app.schemas.domain import WeekPlanDay
from app.services.benchmark_service import (
    auto_derive_benchmarks,
    schedule_benchmark_test_workout,
)
from app.services.plan_service import latest_weekly_plan, save_weekly_plan


def _settings(tmp_path) -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        raw_data_dir=tmp_path / "raw",
        db_path=tmp_path / "db" / "health.db",
        audit_dir=tmp_path / "audit",
        garmin_tokenstore=tmp_path / "tokens",
    )


def test_auto_derive_benchmarks_and_recommended_tests(tmp_path):
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    s = _settings(tmp_path)
    today = dt.date.today()

    act_dir = s.raw_data_dir / "garmin" / "activities"
    act_dir.mkdir(parents=True, exist_ok=True)
    # 1) 写一条包含高强度持续跑与一条俯卧撑/平板力量活动，但不写柔韧活动
    run_day = today - dt.timedelta(days=3)
    (act_dir / f"{run_day.isoformat()}.json").write_text(
        json.dumps(
            [
                {
                    "activityId": 9001,
                    "activityName": "阈值测试跑",
                    "activityType": {"typeKey": "running"},
                    "duration": 1800,
                    "distance": 6000,
                    "averageHR": 162,
                    "vO2MaxValue": 48.0,
                }
            ]
        ),
        encoding="utf-8",
    )
    str_day = today - dt.timedelta(days=5)
    (act_dir / f"{str_day.isoformat()}.json").write_text(
        json.dumps(
            [
                {
                    "activityId": 9002,
                    "activityName": "上肢力量",
                    "activityType": {"typeKey": "strength_training"},
                    "duration": 2400,
                    "summarizedExerciseSets": [
                        {"category": "PUSH_UP", "subCategory": "PUSH_UP", "sets": 3, "reps": 75},
                        {
                            "category": "PLANK",
                            "subCategory": "PLANK",
                            "sets": 2,
                            "duration": 180000,
                        },
                    ],
                }
            ]
        ),
        encoding="utf-8",
    )

    with Session(engine) as sess:
        derived = auto_derive_benchmarks(sess, s.raw_data_dir, settings=s, as_of=today)
        assert derived["lthr_bpm"]["value"] == 162.0
        assert derived["lthr_bpm"]["source"] == "auto_derived"
        assert derived["vo2max_field"]["value"] == 48.0
        assert derived["pushups_reps"]["value"] == 25.0
        assert derived["plank_sec"]["value"] == 90.0
        assert derived["flexibility_sessions_4w"]["value"] == 0.0
        assert derived["flexibility_sessions_4w"]["source"] == "missing"

        recs = build_recommended_test_workouts(derived)
        rec_keys = {r["test_key"] for r in recs}
        # LTHR/VO2max/俯卧撑/平板均已自动推导，只缺柔韧度
        assert "flexibility_mobility_test" in rec_keys
        assert "lthr_30min_test" not in rec_keys
        assert "muscular_endurance_test" not in rec_keys


def test_flexibility_auto_grade_and_schedule_avoids_night_shift(tmp_path):
    ev = evaluate_field_benchmarks(
        {"flexibility_sessions_4w": 6, "flexibility_min_weekly": 28.0},
        age=40,
        sex="male",
    )
    assert ev["flexibility"]["grade"] == "good"
    assert ev["flexibility"]["sessions_4w"] == 6

    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    s = _settings(tmp_path)
    today = dt.date.today()
    monday = today - dt.timedelta(days=today.weekday())

    with Session(engine) as sess:
        # 构造本周计划，把今天和明天标记为夜班（或今天是夜班），验证调度避开夜班次日
        days = []
        for i in range(7):
            d = monday + dt.timedelta(days=i)
            days.append(WeekPlanDay(date=d, weekday=i, is_night_shift=(d == today)))
        save_weekly_plan(sess, WeeklyPlan(week_start=monday, days=days, status="draft", version=1))

        res = schedule_benchmark_test_workout(sess, s, test_key="lthr_30min_test")
        scheduled = dt.date.fromisoformat(res["scheduled_date"])
        assert scheduled != today
        assert scheduled != today + dt.timedelta(days=1)

        updated = latest_weekly_plan(sess, dt.date.fromisoformat(res["week_start"]))
        assert updated is not None
        matched = [d for d in updated.days if d.date == scheduled]
        assert matched and matched[0].session is not None
        assert "30min 乳酸阈值跑" in matched[0].session.name


def test_schedule_benchmark_rolls_to_next_week_when_sunday_is_night_shift(tmp_path):
    """周日为夜班时，自动顺延至下周并避开下周一夜班次日，落到下周二。"""
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    s = _settings(tmp_path)
    sunday = dt.date(2026, 12, 13)
    monday = sunday - dt.timedelta(days=sunday.weekday())

    with Session(engine) as sess:
        days = [
            WeekPlanDay(
                date=monday + dt.timedelta(days=i),
                weekday=i,
                is_night_shift=(monday + dt.timedelta(days=i) == sunday),
            )
            for i in range(7)
        ]
        save_weekly_plan(sess, WeeklyPlan(week_start=monday, days=days, status="draft", version=1))

        res = schedule_benchmark_test_workout(
            sess, s, test_key="lthr_30min_test", today=sunday
        )
        assert res["week_start"] == "2026-12-14"
        assert res["scheduled_date"] == "2026-12-15"
        next_plan = latest_weekly_plan(sess, dt.date(2026, 12, 14))
        assert next_plan is not None
        tue = next(d for d in next_plan.days if d.date == dt.date(2026, 12, 15))
        assert tue.session is not None
        assert "30min 乳酸阈值跑" in tue.session.name


def test_benchmarks_api_returns_auto_derived_and_schedules(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    monkeypatch.setattr("app.api.coach.get_settings", lambda: s)
    monkeypatch.setattr("app.db.session.get_settings", lambda: s)

    from app.db.session import get_session

    engine = create_engine(
        f"sqlite:///{tmp_path / 'api_test.db'}",
        connect_args={"check_same_thread": False},
    )
    SQLModel.metadata.create_all(engine)

    def _override_session():
        with Session(engine) as sess:
            yield sess

    fastapi_app.dependency_overrides[get_session] = _override_session
    try:
        with TestClient(fastapi_app) as client:
            r = client.get("/api/coach/benchmarks")
            assert r.status_code == 200
            body = r.json()
            assert "auto_derived" in body
            assert "recommended_tests" in body
            assert len(body["recommended_tests"]) >= 1

            r2 = client.post(
                "/api/coach/benchmarks/schedule-test",
                json={"test_key": "flexibility_mobility_test"},
            )
            assert r2.status_code == 200
            assert r2.json()["test_key"] == "flexibility_mobility_test"
    finally:
        fastapi_app.dependency_overrides.clear()
