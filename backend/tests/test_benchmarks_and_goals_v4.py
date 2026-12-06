"""v4.0 基准测试 API、五项实测目标与跑力模态隔离回归测试。"""

from __future__ import annotations

import datetime as dt

import pytest
from sqlmodel import Session, SQLModel, create_engine

from app.api.coach import create_benchmark, get_benchmarks
from app.config import Settings
from app.db.models import TrainingSessionRow
from app.schemas.api import BenchmarkCreateRequest
from app.schemas.domain import StandardDaily, TrainingLoad
from app.services.reports.goal_progress import load_goal_progress
from app.services.training_service import _build_activity
from app.storage.config_store import effective_training_profile
from app.storage.derived_store import upsert_load
from app.storage.standard_store import upsert_standard

D = dt.date(2026, 12, 6)


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


@pytest.fixture()
def settings(tmp_path):
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        raw_data_dir=tmp_path / "raw",
        db_path=tmp_path / "t.db",
        audit_dir=tmp_path / "audit",
    )


def test_benchmark_api_syncs_lthr_and_pullup_stage(session, settings):
    create_benchmark(
        BenchmarkCreateRequest(
            test_date=D,
            category="aerobic",
            metric_key="lthr_bpm",
            value=166.0,
            unit="bpm",
        ),
        session=session,
    )
    create_benchmark(
        BenchmarkCreateRequest(
            test_date=D,
            category="pullup",
            metric_key="pullup_stage",
            value=2.0,
            unit="stage",
        ),
        session=session,
    )
    prof = effective_training_profile(session, settings)
    assert prof.lthr_bpm == 166
    assert prof.pullup_stage == 2

    listed = get_benchmarks(category=None, limit=50, session=session)
    assert len(listed.items) == 2
    assert listed.latest_by_metric["lthr_bpm"] == 166.0


def test_five_measured_goals_ignore_draft_sessions(session):
    for i in range(14):
        day = D - dt.timedelta(days=i)
        upsert_standard(
            session,
            StandardDaily(
                date=day,
                resting_heart_rate=51,
                weight_kg=71.0 if i < 7 else 72.0,
            ),
        )
        upsert_load(
            session,
            TrainingLoad(
                date=day,
                by_sport={"running": 50.0, "strength_training": 20.0},
                combined=70.0,
                method="mixed_hrss_iwvl_v3",
                hrss_load=50.0,
                iwvl_load=12000.0,
                effective_hard_sets={"CHEST": 3.0, "QUADS": 3.0},
                aerobic_efficiency=1.25 if i < 7 else 1.20,
            ),
        )
    # 故意插入一条极夸张的计划草稿（Z3=999min，负荷=99999kg），验证目标进展绝不读计划草稿
    session.add(
        TrainingSessionRow(
            id="draft-1",
            date=D,
            sport="strength",
            name="未执行草稿",
            payload={
                "main": [{"hr_zone": 3, "duration_sec": 999 * 60}],
                "strength": [{"sets": 10, "reps": 10, "load_kg": 999}],
            },
            status="draft",
        )
    )
    session.commit()

    gp = load_goal_progress(session, D - dt.timedelta(days=6), D)
    assert list(gp) == ["cardio", "fatLossMuscle", "flexibility", "muscleEndurance", "maxStrength"]
    assert round(sum(gp[k]["weight"] for k in gp), 6) == 1.0
    assert gp["cardio"]["policy_version"] == "season-1.0.0"
    assert gp["cardio"]["metric"] == "aerobic_efficiency"
    assert gp["cardio"]["value"] == pytest.approx(1.25, rel=1e-3)
    assert gp["fatLossMuscle"]["value"] == pytest.approx(71.0, rel=1e-3)
    assert gp["muscleEndurance"]["value"] == pytest.approx(42.0, rel=1e-3)  # 7 days * 6.0 sets
    assert gp["maxStrength"]["metric"] == "strength_iwvl"
    assert gp["maxStrength"]["value"] == pytest.approx(7 * 12000.0, rel=1e-3)


def test_training_service_hides_running_dynamics_on_indoor_cardio(tmp_path, monkeypatch):
    from app.services import training_service as ts
    from app.storage.activity_source import ActivityRef, FitMessages

    records = [
        {
            "t": t,
            "heart_rate": 140 if t < 1500 else 148,
            "speed": 3.0,
            "cadence": 88,
            "distance": float(t * 3),
        }
        for t in range(3000)
    ]
    monkeypatch.setattr(
        "app.storage.activity_source.load_fit_messages",
        lambda *_a, **_kw: FitMessages(by_type={"record": records}, source="fit_jsonl"),
    )

    indoor = _build_activity(
        tmp_path,
        ActivityRef(
            activity_id="a-in",
            activity_type="indoor_cardio",
            name="室内跳绳",
            start_local=None,
            start_utc=None,
            duration_sec=3000,
            payload={},
        ),
    )
    assert indoor["running_dynamics"] is None

    outdoor = _build_activity(
        tmp_path,
        ActivityRef(
            activity_id="a-run",
            activity_type="running",
            name="户外节奏跑",
            start_local=None,
            start_utc=None,
            duration_sec=3000,
            payload={},
        ),
    )
    assert outdoor["running_dynamics"] is not None
    assert outdoor["running_dynamics"]["ef"] > 0
    assert ts.template_of("indoor_cardio") == "indoor_cardio"
