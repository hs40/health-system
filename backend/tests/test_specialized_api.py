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
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app as app_pkg

    monkeypatch.setenv("APP_VERSION", "v5.0.4")
    assert app_pkg.resolve_version() == "5.0.4"

    client, _ = specialized_client
    r = client.get("/api/ops/health")
    assert r.status_code == 200
    body = r.json()
    assert body["version"] == app_pkg.__version__
    names = {d["name"]: d for d in body["deps"]}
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


def test_v502_specialized_core_gates_409_and_catalog_aliases(
    specialized_client: tuple[TestClient, Session],
) -> None:
    """全部 6 个专项端点接入核心 P1/夜班 409 拦截、HIIT 24h力量/室内透传与 §5 词库别名。"""
    import datetime as dt

    from app.db.models import StandardDailyRow, TrainingLoadRow, WeeklyPlanRow
    from app.schemas.api import WeeklyPlan
    from app.schemas.domain import TrainingSession, WeekPlanDay
    from app.schemas.enums import Sport

    client, sess = specialized_client
    today = dt.date.today()

    # 1. 验证 §5 5个别名与 injuries_37 同时返回 injuries + sports
    for alias in ("running_vdot", "strength_300", "stretches_135", "injuries_37", "areas_14"):
        r_cat = client.get(f"/api/v1/specialized/catalogs/{alias}?limit=3")
        assert r_cat.status_code == 200
        if alias == "injuries_37":
            body = r_cat.json()
            assert body["injuries_total"] == 37
            assert body["sports_total"] == 37
            assert len(body["sports"]) == 3

    # 2. 注入明日力量计划 + 今日低温实测 -> HIIT running 切室内 + CR-06 降级 <=105%
    tomorrow = today + dt.timedelta(days=1)
    tom_mon = tomorrow - dt.timedelta(days=tomorrow.weekday())
    days = [
        WeekPlanDay(
            date=tom_mon + dt.timedelta(days=i),
            weekday=i,
            session=(
                TrainingSession(
                    id=f"s-str-{tomorrow.isoformat()}",
                    date=tomorrow,
                    sport=Sport.STRENGTH,
                    name="下肢力量",
                    duration_min=45,
                )
                if (tom_mon + dt.timedelta(days=i)) == tomorrow
                else None
            ),
        )
        for i in range(7)
    ]
    sess.add(
        WeeklyPlanRow(
            week_start=tom_mon,
            payload=WeeklyPlan(week_start=tom_mon, days=days).model_dump(mode="json"),
            status="confirmed",
            version=1,
        )
    )
    sess.add(
        TrainingLoadRow(
            date=today,
            combined=20.0,
            aerobic_hrss=20.0,
            activity_temp_c=2.0,
            activity_temp_source="garmin_activity_weather",
        )
    )
    sess.commit()

    r_hiit = client.post(
        "/api/v1/specialized/hiit/profile-and-prescribe",
        json={
            "profile": {"mas_mps": 4.5, "map_w": 300.0},
            "modality": "running",
            "hiit_type": "Type_4",
            "weapon": "SIT",
            "work_sec": 30,
            "intensity_pct_mas": 150.0,
        },
    )
    assert r_hiit.status_code == 200
    h_body = r_hiit.json()
    assert h_body["modality"] == "home_no_equipment"
    assert h_body["hiit_type"] == "Type_1"
    assert h_body["intensity_pct_mas"] <= 105.0

    # 3. 注入昨日夜班（strength_forbidden=True 但非 P1）-> 4 个力量端点返回 409
    yest = today - dt.timedelta(days=1)
    yest_mon = yest - dt.timedelta(days=yest.weekday())
    days_ns = [
        WeekPlanDay(
            date=yest_mon + dt.timedelta(days=i),
            weekday=i,
            is_night_shift=((yest_mon + dt.timedelta(days=i)) == yest),
        )
        for i in range(7)
    ]
    sess.add(
        WeeklyPlanRow(
            week_start=yest_mon,
            payload=WeeklyPlan(week_start=yest_mon, days=days_ns).model_dump(mode="json"),
            status="confirmed",
            version=2,
        )
    )
    sess.commit()
    for str_url, str_payload in (
        (
            "/api/v1/specialized/strength/spst-vbt-eval",
            {"peak_force_n": 2500.0, "force_at_200ms_n": 1100.0},
        ),
        (
            "/api/v1/specialized/strength/barbell-nlp",
            {"exercise": "squat", "working_weight_kg": 80.0},
        ),
        (
            "/api/v1/specialized/strength/bodyweight-step",
            {
                "chain": "pushup",
                "target_step": 4,
                "parc": {
                    "pain_free": True,
                    "form_perfect": True,
                    "rom_full": True,
                    "regularity_rate": 1.0,
                },
            },
        ),
        (
            "/api/v1/specialized/strength/yayog-plan",
            {"week_number": 2, "edition": "2.0", "tier": "basic"},
        ),
    ):
        r_ns = client.post(str_url, json=str_payload)
        assert r_ns.status_code == 409
        assert r_ns.json()["guardrail_code"] == "CORE-ARBITRATION-GATE"

    # 4. 注入今日红灯（sleep=3.5h, bb=20 -> P1/REST）
    #    - 4 个力量端点 + 1 个 HIIT 端点必须返回 409 (CORE-ARBITRATION-GATE)
    #    - 跑步专项端点返回 200 且全周清零 0.0 km + 7 天全为 OFF
    #    - 拉伸放松（MOBILITY）allow_stretching=True 放行 200；GR-02 禁拉，GR-03 409
    sess.add(
        StandardDailyRow(
            date=today,
            resting_heart_rate=66,
            hrv_last_night_avg=28.0,
            sleep_duration_sec=int(3.5 * 3600),
            sleep_score=30,
            body_battery_morning=20,
        )
    )
    sess.commit()

    gate_cases = [
        (
            "/api/v1/specialized/strength/spst-vbt-eval",
            {"peak_force_n": 2500.0, "force_at_200ms_n": 1100.0},
        ),
        (
            "/api/v1/specialized/strength/barbell-nlp",
            {"exercise": "squat", "working_weight_kg": 80.0},
        ),
        (
            "/api/v1/specialized/strength/bodyweight-step",
            {
                "chain": "pushup",
                "target_step": 4,
                "parc": {
                    "pain_free": True,
                    "form_perfect": True,
                    "rom_full": True,
                    "regularity_rate": 1.0,
                },
            },
        ),
        (
            "/api/v1/specialized/strength/yayog-plan",
            {"week_number": 2, "edition": "2.0", "tier": "basic"},
        ),
        (
            "/api/v1/specialized/hiit/profile-and-prescribe",
            {"profile": {"mas_mps": 4.2}, "work_sec": 30, "intensity_pct_mas": 110.0},
        ),
    ]
    for url, payload in gate_cases:
        resp = client.post(url, json=payload)
        assert resp.status_code == 409, f"{url} expected 409, got {resp.status_code}"
        assert resp.json()["guardrail_code"] == "CORE-ARBITRATION-GATE"

    r_run_p1 = client.post(
        "/api/v1/specialized/running/plan-generate",
        json={
            "goal_distance": "marathon",
            "available_days_per_week": 5,
            "weekly_distance_km": 65.0,
            "total_weeks": 18,
            "vdot": 50.0,
        },
    )
    assert r_run_p1.status_code == 200
    run_body = r_run_p1.json()
    assert run_body["sample_weeks"][0]["weekly_distance_km"] == 0.0
    assert len(run_body["sample_weeks"][0]["sessions"]) == 7
    assert all(
        s["run_type"] == "OFF" and s["distance_km"] == 0.0
        for s in run_body["sample_weeks"][0]["sessions"]
    )

    r_mob_ok = client.post(
        "/api/v1/specialized/mobility/diagnose-and-prescribe",
        json={"injury_id": "plantar_fasciitis", "hours_since_injury": 120.0},
    )
    assert r_mob_ok.status_code == 200
    assert r_mob_ok.json()["allow_stretching"] is True

    r_mob_gr02 = client.post(
        "/api/v1/specialized/mobility/diagnose-and-prescribe",
        json={"injury_id": "plantar_fasciitis", "hours_since_injury": 48.0},
    )
    assert r_mob_gr02.status_code == 200
    assert r_mob_gr02.json()["allow_stretching"] is False
    assert r_mob_gr02.json()["guardrail_triggered"] == "GR-02"

    r_mob_gr03 = client.post(
        "/api/v1/specialized/mobility/diagnose-and-prescribe",
        json={
            "injury_id": "plantar_fasciitis",
            "hours_since_injury": 120.0,
            "nerve_or_pinch_red_flag": True,
        },
    )
    assert r_mob_gr03.status_code == 409
    assert r_mob_gr03.json()["guardrail_code"] == "GR-03"
