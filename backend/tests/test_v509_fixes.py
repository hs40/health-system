"""v5.0.9 全仓收口与防呆门禁回归测试。"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.adapters.llm import LlmAdapter
from app.adapters.weather import LocationInfo, WeatherAdapter
from app.api.strategy import router as strategy_router
from app.config import get_settings
from app.db.models import TrainingSessionRow
from app.db.session import get_session
from app.schemas.domain import TrainingSession
from app.schemas.enums import SessionStatus, Sport, StrategyChangeType, StrategyStatus
from app.services import intraday_wellness_service, plan_upload
from app.services.benchmark_auto_service import activity_date_of
from app.services.environment_service import _daily_date
from app.storage.strategy_store import StrategyVersionStore
from sse.readiness import ReadinessContext, assess_readiness
from sse.schemas import DailyTelemetry, DataTier, WellnessInput
from sse_specialized._catalog_loader import load_catalog, verify_catalog_sha256
from sse_specialized.running.schemas import VdotCalcRequest
from sse_specialized.running.vdot_engine import compute_vdot_profile, lookup_vdot_entry


def test_readiness_t2_requires_hrv_baseline() -> None:
    """P1-1：存在裸 HRV 但无稳定 HRV 基线时必须降级 T1；有基线时升为 T2。"""
    tel = DailyTelemetry(
        telemetry_date=dt.date(2026, 12, 20),
        rmssd_ms=65.0,
        rhr_bpm=52.0,
        sleep_score=80.0,
        wellness=WellnessInput(
            fatigue_1_to_7=2.0,
            stress_1_to_7=2.0,
            soreness_1_to_7=2.0,
            sleep_quality_1_to_7=6.0,
        ),
    )
    ctx_no_base = ReadinessContext(has_wearable_load=True, ln_rmssd_baseline_mean=None)
    st_no_base = assess_readiness(tel, ctx_no_base)
    assert st_no_base.data_tier is DataTier.TIER_1_WEARABLE

    ctx_with_base = ReadinessContext(
        has_wearable_load=True,
        ln_rmssd_baseline_mean=4.1,
        ln_rmssd_baseline_std=0.15,
    )
    st_with_base = assess_readiness(tel, ctx_with_base)
    assert st_with_base.data_tier is DataTier.TIER_2_FULL


def test_weather_resolve_training_location_global_fallback(test_settings, monkeypatch) -> None:
    """P1-2：国内查询返回空时，resolve_training_location 自动以 range_code=None 全球兜底。"""
    adapter = WeatherAdapter(test_settings)
    tokyo = LocationInfo(
        location_id="101010100-jp",
        name="Tokyo",
        lat="35.68",
        lon="139.76",
        adm1="Tokyo",
        adm2="Tokyo",
    )
    calls: list[tuple[str, int, str | None]] = []

    def fake_lookup(
        location: str, *, adm: str = "", number: int = 3, range_code: str | None = "cn"
    ):
        del adm
        calls.append((location, number, range_code))
        if range_code == "cn":
            return []
        return [tokyo]

    monkeypatch.setattr(adapter, "lookup_city", fake_lookup)
    resolved = adapter.resolve_training_location("Tokyo")
    assert resolved == tokyo
    assert calls == [("Tokyo", 3, "cn"), ("Tokyo", 3, None)]


def test_activity_date_of_naive_gmt_converts_from_utc() -> None:
    """P1-3：无时区后缀的 startTimeGMT 按 UTC 解析后再转目标时区，不依赖宿主机 OS 时区。"""
    d = activity_date_of(
        {"startTimeGMT": "2026-12-20 18:30:00"},
        fallback=dt.date(2026, 1, 1),
    )
    assert d == dt.date(2026, 12, 21)

    d_utc = activity_date_of(
        {"startTimeGMT": "2026-12-20 18:30:00"},
        fallback=dt.date(2026, 1, 1),
        tz_name="UTC",
    )
    assert d_utc == dt.date(2026, 12, 20)


def test_environment_daily_date_naive_iso_preserves_target_tz() -> None:
    """P1-3：无偏移 ISO 预报时间按目标时区解释，跨 UTC/Asia/Shanghai 环境结果一致。"""
    item = {"forecastStartTime": "2026-12-20T00:30:00"}
    assert _daily_date(item, SimpleNamespace(sched_tz="Asia/Shanghai")) == dt.date(2026, 12, 20)
    assert _daily_date(item, SimpleNamespace(sched_tz="UTC")) == dt.date(2026, 12, 20)
    # 带 Z 后缀的 UTC 时间仍正确换算至东八区
    assert _daily_date(
        {"forecastStartTime": "2026-12-20T18:30:00Z"},
        SimpleNamespace(sched_tz="Asia/Shanghai"),
    ) == dt.date(2026, 12, 21)


def test_reconcile_unknown_does_not_bind_unrelated_garmin_workout(
    db_session, test_settings, monkeypatch
) -> None:
    """P2-A1：当天 Garmin 仅有无关课程时，reconcile_unknown 不得误绑并标记 UPLOADED。"""
    day = dt.date(2026, 12, 20)
    ts = TrainingSession(
        id="sess-run-01",
        date=day,
        sport=Sport.RUNNING,
        name="轻松有氧跑",
        duration_min=45,
        status=SessionStatus.DRAFT,
    )
    row = TrainingSessionRow(
        id=ts.id,
        date=day,
        sport=ts.sport.value,
        name=ts.name,
        status=SessionStatus.DRAFT.value,
        payload=ts.model_dump(mode="json"),
    )
    db_session.add(row)
    db_session.commit()

    monkeypatch.setattr(
        plan_upload,
        "scheduled_on",
        lambda _settings, _day: [
            {"id": 99001, "workoutId": 88001, "title": "1220-无关力量课", "date": day.isoformat()}
        ],
    )
    res = plan_upload.reconcile_unknown(db_session, ts.id, test_settings)
    assert res.status == "failed"
    refreshed = db_session.get(TrainingSessionRow, ts.id)
    assert refreshed is not None
    assert refreshed.status == SessionStatus.DRAFT.value
    assert refreshed.garmin_workout_id is None
    assert refreshed.garmin_scheduled_id is None

    # 若存在匹配课表名，则精准绑定
    monkeypatch.setattr(
        plan_upload,
        "scheduled_on",
        lambda _settings, _day: [
            {"id": 99001, "workoutId": 88001, "title": "1220-无关力量课", "date": day.isoformat()},
            {"id": 99002, "workoutId": 88002, "title": "1220-轻松有氧跑", "date": day.isoformat()},
        ],
    )
    res_ok = plan_upload.reconcile_unknown(db_session, ts.id, test_settings)
    assert res_ok.status == "scheduled"
    assert res_ok.garmin_workout_id == 88002
    assert res_ok.garmin_scheduled_id == 99002


def test_intraday_wellness_corrupted_cache_regenerates_from_zip(
    tmp_path: Path, monkeypatch
) -> None:
    """P2-A2：损坏的派生 JSON 缓存自动记录警告并从 ZIP 重新解析覆盖落盘。"""
    day = dt.date(2026, 12, 20)
    zip_path = tmp_path / f"{day.isoformat()}.zip"
    zip_path.write_bytes(b"fake-zip-bytes")
    derived_dir = tmp_path / "derived"
    derived_dir.mkdir(parents=True, exist_ok=True)
    out_path = derived_dir / f"{day.isoformat()}.json"
    out_path.write_text("{corrupted-json", encoding="utf-8")

    regenerated = {"date": day.isoformat(), "total_points": 120, "completeness": "partial"}
    monkeypatch.setattr(
        intraday_wellness_service,
        "parse_wellness_zip",
        lambda _raw, date_str: regenerated,
    )

    result = intraday_wellness_service.extract_and_save_wellness_zip(zip_path, derived_dir, day)
    assert result == regenerated
    assert json.loads(out_path.read_text(encoding="utf-8")) == regenerated


def test_llm_400_non_format_error_does_not_blindly_retry(test_settings) -> None:
    """P2-A3：非 response_format 类 400 错误（如模型不存在/超 token）直接透出，不盲目降级重试。"""
    adapter = LlmAdapter(test_settings)
    client = MagicMock()
    client.chat.completions.create.side_effect = RuntimeError(
        "Error code: 400 - model 'non-existent-model' does not exist"
    )

    with pytest.raises(RuntimeError, match="does not exist"):
        adapter._create_json_completion(
            client,
            "non-existent-model",
            [{"role": "user", "content": "hi"}],
            temperature=0.2,
            max_tokens=200,
        )
    assert client.chat.completions.create.call_count == 1

    # 明确不支持 json_object 的 400 才触发纯文本降级重试
    client2 = MagicMock()
    sentinel = object()
    client2.chat.completions.create.side_effect = [
        RuntimeError("Error code: 400 - response_format json_object is not supported"),
        sentinel,
    ]
    res = adapter._create_json_completion(
        client2,
        "deepseek-chat",
        [{"role": "user", "content": "hi"}],
        temperature=0.2,
        max_tokens=200,
    )
    assert res is sentinel
    assert client2.chat.completions.create.call_count == 2


def test_vdot_fractional_interpolates_marathon_str_and_altitude_note() -> None:
    """P2-D1/D2：小数 VDOT 同步重算 marathon_str；海拔提示文案与 E/M/T/I 放慢范围一致。"""
    entry = lookup_vdot_entry(50.5)
    assert entry["marathon_str"] == "3:09:20"

    profile = compute_vdot_profile(VdotCalcRequest(vdot=50.5, altitude_m=1800))
    assert profile.marathon_str == "3:09:20"
    assert "E/M/T/I" in profile.environment_adjustment_note


def test_strategy_current_respects_type_query_param(tmp_path: Path, test_settings) -> None:
    """P2-C2：GET /api/strategy/current 透传 type 参数，不再静默丢弃。"""
    from sqlmodel import Session, SQLModel, create_engine

    engine = create_engine(
        f"sqlite:///{tmp_path / 'strategy_test.db'}",
        connect_args={"check_same_thread": False},
    )
    SQLModel.metadata.create_all(engine)

    with Session(engine) as sess:
        store = StrategyVersionStore(sess)
        goal_row = store.create_version(
            payload={
                "season": "winter",
                "focus": "10K 专项备赛",
                "endurance_ratio": 0.65,
                "strength_ratio": 0.25,
                "recovery_ratio": 0.10,
                "weather_rules": {},
                "long_term_priority": ["10K PB"],
                "limitations": [],
            },
            change_type=StrategyChangeType.AI_OPTIMIZE,
            change_reason="创建 goal 类型策略",
            created_by="test",
            evidence_summary="test",
            expected_effect="test",
            safety_constraints={},
            limitations=[],
            status=StrategyStatus.CANDIDATE,
            strategy_type="goal",
            prefix="goal",
        )
        store.set_validation(goal_row.strategy_version_id, status="passed", result={"ok": True})
        store.activate(goal_row.strategy_version_id)

    def _override_session():
        with Session(engine) as s:
            yield s

    app = FastAPI()
    app.include_router(strategy_router, prefix="/api")
    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[get_settings] = lambda: test_settings
    client = TestClient(app)

    r_goal = client.get("/api/strategy/current?type=goal")
    assert r_goal.status_code == 200
    assert r_goal.json()["strategy_type"] == "goal"
    assert r_goal.json()["payload"]["focus"] == "10K 专项备赛"

    r_default = client.get("/api/strategy/current")
    assert r_default.status_code == 200
    assert r_default.json()["strategy_type"] == test_settings.strategy_type


def test_strength_catalog_unified_readonly_sha256_boundary() -> None:
    """P2-D4 边界记录：strength_exercises_unified.json 保持规格只读且 SHA-256 校验通过。"""
    assert verify_catalog_sha256("strength_exercises_unified.json")
    data = load_catalog("strength_exercises_unified.json")
    assert data["count"] == len(data["exercises"]) == 327
    assert all("safety_flags" in ex for ex in data["exercises"])
