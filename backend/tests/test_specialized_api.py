"""/api/v1/specialized/* 9 端点契约、版本响应头、个人策略叠加与 409/422 护栏验证。"""

from __future__ import annotations

import json
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine, select
from sqlmodel.pool import StaticPool

from app.db.models import AthleteProfileRow
from app.db.session import get_session
from app.main import app


@pytest.fixture
def specialized_client() -> Iterator[tuple[TestClient, Session]]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as sess:
        sess.add(
            AthleteProfileRow(
                id=1,
                age=32,
                max_hr=182,
                rest_hr=50,
                personal_policy_json=json.dumps(
                    {
                        "night_shift_day0_max_min": 45,
                        "strength_cutoff_time": "19:30",
                        "home_no_cardio_machines": True,
                        "outdoor_min_temp_c": 5.0,
                    }
                ),
            )
        )
        sess.commit()

        def _override_session() -> Iterator[Session]:
            yield sess

        app.dependency_overrides[get_session] = _override_session
        try:
            with TestClient(app) as client:
                yield client, sess
        finally:
            app.dependency_overrides.clear()


def _assert_spec_headers(resp) -> None:
    assert resp.headers.get("X-Specialized-Engine-Version") == "1.1.0"
    assert resp.headers.get("X-Core-Engine-Compat") == "3.1.0"


def test_all_9_specialized_endpoints_and_host_invariants(
    specialized_client: tuple[TestClient, Session],
) -> None:
    client, _ = specialized_client

    # 1. running/vdot-paces
    r1 = client.post("/api/v1/specialized/running/vdot-paces", json={"vdot": 50.0})
    assert r1.status_code == 200
    _assert_spec_headers(r1)
    assert r1.json()["effective_vdot"] == 50.0

    # 2. running/plan-generate (验证 no-P0 & male 上下文注入)
    r2 = client.post(
        "/api/v1/specialized/running/plan-generate",
        json={
            "goal_distance": "marathon",
            "available_days_per_week": 6,
            "weekly_distance_km": 85.0,
            "vdot": 48.0,
            "max_long_run_tolerant_hours": 2.5,
            "total_weeks": 18,
        },
    )
    assert r2.status_code == 200
    _assert_spec_headers(r2)
    assert r2.json()["methodology"] == "hansons_full"
    assert all("P0" not in str(a) for a in r2.json().get("advisories", []))

    # 3. strength/spst-vbt-eval
    r3 = client.post(
        "/api/v1/specialized/strength/spst-vbt-eval",
        json={
            "peak_force_n": 3000.0,
            "force_at_200ms_n": 1300.0,
            "first_rep_vel_mps": 0.80,
            "mean_concentric_vel_mps": 0.70,
            "vbt_goal": "power",
            "torso_flexion_deg": 50.0,
            "external_load_kg": 100.0,
            "body_mass_kg": 75.0,
        },
    )
    assert r3.status_code == 200
    _assert_spec_headers(r3)
    assert r3.json()["vbt_should_stop"] is True
    assert "FLEXION_RELAXATION_ALERT" in r3.json()["alert_codes"]

    # 4. strength/barbell-nlp
    r4 = client.post(
        "/api/v1/specialized/strength/barbell-nlp",
        json={"exercise": "squat", "working_weight_kg": 100.0, "sets": 3, "reps_per_set": 5},
    )
    assert r4.status_code == 200
    _assert_spec_headers(r4)
    assert r4.json()["next_weight_kg"] == 102.5

    # 5. strength/bodyweight-step
    r5 = client.post(
        "/api/v1/specialized/strength/bodyweight-step",
        json={
            "chain": "pushup",
            "target_step": 6,
            "parc": {
                "pain_free": True,
                "form_perfect": True,
                "rom_full": True,
                "regularity_rate": 0.95,
            },
        },
    )
    assert r5.status_code == 200
    _assert_spec_headers(r5)
    assert r5.json()["can_upgrade"] is True

    # 6. strength/yayog-plan
    r6 = client.post(
        "/api/v1/specialized/strength/yayog-plan",
        json={"week_number": 8, "edition": "2.0", "tier": "master_class"},
    )
    assert r6.status_code == 200
    _assert_spec_headers(r6)
    assert r6.json()["periodization_mode"] == "DUP_5D"

    # 7. hiit/profile-and-prescribe (个人策略 home_no_cardio_machines=True 自动路由至居家无器械)
    r7 = client.post(
        "/api/v1/specialized/hiit/profile-and-prescribe",
        json={
            "profile": {"six_min_run_distance_m": 1500.0},
            "modality": "power_bike",
            "hiit_type": "Type_1",
            "weapon": "SHORT_HIIT",
            "work_sec": 30,
            "intensity_pct_mas": 105.0,
            "relief_sec": 30,
        },
    )
    assert r7.status_code == 200
    _assert_spec_headers(r7)
    assert r7.json()["modality"] == "home_no_equipment"
    assert r7.json()["hr_anchor_allowed"] is False

    # 8. mobility/diagnose-and-prescribe (客观伤病/久坐路由，无主观打卡表)
    r8 = client.post(
        "/api/v1/specialized/mobility/diagnose-and-prescribe",
        json={
            "injury_id": "plantar_fasciitis",
            "hours_since_injury": 120.0,
            "sedentary_minutes_today": 60,
        },
    )
    assert r8.status_code == 200
    _assert_spec_headers(r8)
    assert r8.json()["allow_stretching"] is True
    assert r8.json()["sedentary_anterior_debt_min"] == 8.0

    # 9. catalogs/{domain}
    r9 = client.get("/api/v1/specialized/catalogs/strength?q=bulgarian&limit=5")
    assert r9.status_code == 200
    _assert_spec_headers(r9)
    assert r9.json()["total"] >= 1


def test_specialized_guardrail_structured_409_and_422_errors(
    specialized_client: tuple[TestClient, Session],
) -> None:
    client, _ = specialized_client

    # Pydantic model_validator 内触发 GuardrailViolationError -> 422 结构化 JSON
    bad_bp = client.post(
        "/api/v1/specialized/strength/barbell-nlp",
        json={"exercise": "bench_press", "working_weight_kg": 60.0, "thumbless_grip": True},
    )
    assert bad_bp.status_code == 422
    _assert_spec_headers(bad_bp)
    assert bad_bp.json()["guardrail_code"] == "BP_01"
    assert bad_bp.json()["severity"] == "HARD_BLOCK"

    bad_hiit_hr = client.post(
        "/api/v1/specialized/hiit/profile-and-prescribe",
        json={
            "profile": {"mas_mps": 4.2},
            "work_sec": 30,
            "intensity_pct_mas": 110.0,
            "intensity_anchor": "HR",
        },
    )
    assert bad_hiit_hr.status_code == 422
    assert bad_hiit_hr.json()["guardrail_code"] == "HIIT-SHORT-NO-HR"

    # 运行时护栏触发 GuardrailViolationError -> 409 结构化 JSON
    bad_flight = client.post(
        "/api/v1/specialized/hiit/profile-and-prescribe",
        json={
            "profile": {"mas_mps": 4.2},
            "hiit_type": "Type_5",
            "hours_since_long_flight": 8.0,
        },
    )
    assert bad_flight.status_code == 409
    _assert_spec_headers(bad_flight)
    assert bad_flight.json()["guardrail_code"] == "HIIT-FLIGHT-24H"

    bad_nerve = client.post(
        "/api/v1/specialized/mobility/diagnose-and-prescribe",
        json={"nerve_or_pinch_red_flag": True},
    )
    assert bad_nerve.status_code == 409
    assert bad_nerve.json()["guardrail_code"] == "GR-03"


def test_v1_specialized_host_context_fail_safe_on_error(
    specialized_client: tuple[TestClient, Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.api.v1_specialized as mod

    client, _ = specialized_client

    def _boom(*_a, **_kw):
        raise RuntimeError("simulated db telemetry failure")

    monkeypatch.setattr(mod, "evaluate_day_for_host", _boom)
    r = client.post(
        "/api/v1/specialized/running/plan-generate",
        json={
            "goal_distance": "marathon",
            "available_days_per_week": 6,
            "weekly_distance_km": 100.0,
            "vdot": 48.0,
            "max_long_run_tolerant_hours": 2.5,
            "total_weeks": 18,
        },
    )
    assert r.status_code == 200
    body = r.json()
    # 降级时保守缩放至 0.75x，而非静默 100 km
    assert body["sample_weeks"][0]["weekly_distance_km"] < 85.0


def test_ops_health_reports_sse_and_knowledge_deps(
    specialized_client: tuple[TestClient, Session],
) -> None:
    client, _ = specialized_client
    r = client.get("/api/ops/health")
    assert r.status_code == 200
    names = {d["name"]: d for d in r.json()["deps"]}
    assert "sse" in names and names["sse"]["ok"] is True
    assert "vl_calibration" in names
    assert "knowledge_fts" in names


def test_scheduler_shadow_audit_records_audit_event(tmp_path) -> None:
    import datetime as dt

    from app.db.models import AuditEventRow
    from app.orchestrator.scheduler import _record_shadow_audit
    from tests.conftest import make_settings, mem_session

    settings = make_settings(tmp_path)
    with mem_session() as sess:
        res = _record_shadow_audit(sess, dt.date(2026, 12, 14), settings)
        assert res["purpose"] == "daily_sse_shadow_audit"
        rows = list(sess.exec(select(AuditEventRow)).all())
        assert len(rows) == 1
        assert rows[0].detail["host_priority"] == res["host_priority"]
