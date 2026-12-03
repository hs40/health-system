"""Phase 1 单元测试：运行时配置、通用 LLM 兼容、晚间本地刷新、Tredict 旁路开关与平滑迁移。"""

from __future__ import annotations

import datetime as dt
import sqlite3
from contextlib import contextmanager
from types import SimpleNamespace

from alembic import command
from alembic.config import Config
from pydantic import SecretStr
from sqlmodel import Session, SQLModel, create_engine

from app.adapters.llm import LlmAdapter, LlmRuntimeConfig, _parse_json
from app.api.ops import get_runtime_config, health, update_runtime_config
from app.config import Settings
from app.db.migrate import backup_and_upgrade
from app.db.models import DailyReportRow
from app.domain.quality import grade
from app.domain.risk import RiskInput, evaluate
from app.orchestrator import scheduler as sched
from app.schemas.api import LlmConfigUpdate, SystemConfigUpdateRequest
from app.schemas.domain import DailyReport
from app.schemas.enums import PriorityLevel, QualityLevel
from app.services.coach_service import build_today_plan
from app.services.local_evening_sync import run_local_evening_sync
from app.storage.config_store import (
    effective_llm_config,
    is_tredict_sync_enabled,
    save_llm_config,
    set_tredict_sync_enabled,
)


def _mem_session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    return Session(engine)


def _settings(tmp_path, **kw) -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        raw_data_dir=tmp_path / "raw",
        db_path=tmp_path / "db" / "health.db",
        audit_dir=tmp_path / "audit",
        garmin_tokenstore=tmp_path / "tokens",
        **kw,
    )


def test_parse_json_strips_think_block():
    raw = "<think>\n思考过程 {ignored}\n</think>\n```json\n{\"ok\": true, \"n\": 2}\n```"
    assert _parse_json(raw) == {"ok": True, "n": 2}


def test_llm_adapter_falls_back_when_response_format_rejected(tmp_path):
    calls: list[dict] = []

    class _FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs)
            if "response_format" in kwargs:
                raise RuntimeError("Error code: 400 - response_format json_object is unsupported")
            msg = SimpleNamespace(
                content='<think>reason</think>{"sport": "running", "ok": true}'
            )
            return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    adapter = LlmAdapter(
        _settings(tmp_path),
        runtime=LlmRuntimeConfig(
            provider="custom",
            base_url="https://example.com/v1",
            api_key="sk-test-key",
            model_daily="claude-sonnet",
            model_reasoning="claude-opus",
        ),
    )
    adapter._client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()))

    out = adapter.chat_json([{"role": "user", "content": "hi"}], required_keys=("ok",))
    assert out == {"sport": "running", "ok": True}
    assert len(calls) == 2
    assert "response_format" in calls[0]
    assert "response_format" not in calls[1]


def test_llm_adapter_reasoning_model_skips_response_format_and_temperature(tmp_path):
    calls: list[dict] = []

    class _FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs)
            msg = SimpleNamespace(content='{"summary": "ok"}')
            return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    adapter = LlmAdapter(_settings(tmp_path, llm_api_key=SecretStr("sk-123")))
    adapter._client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()))
    out = adapter.chat_json(
        [{"role": "user", "content": "hi"}],
        model="deepseek-reasoner",
        required_keys=("summary",),
    )
    assert out == {"summary": "ok"}
    assert len(calls) == 1
    assert "response_format" not in calls[0]
    assert "temperature" not in calls[0]


def test_config_store_masks_key_and_preserves_existing(tmp_path, monkeypatch):
    s = _settings(tmp_path, llm_api_key=SecretStr("sk-env-123456"))
    monkeypatch.setattr("app.api.ops.get_settings", lambda: s)

    with _mem_session() as sess:
        save_llm_config(
            sess,
            provider="gemini",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
            model_daily="gemini-2.5-flash",
            model_reasoning="gemini-2.5-pro",
            api_key="sk-db-secret-9999",
        )
        view = get_runtime_config(sess)
        assert view.llm.provider == "gemini"
        assert view.llm.has_api_key is True
        assert view.llm.api_key_masked == "sk-***9999"
        assert "9999" not in (view.llm.api_key_masked or "")[:-4]

        # 不传新 api_key 时保留旧密钥
        update_runtime_config(
            SystemConfigUpdateRequest(
                llm=LlmConfigUpdate(
                    provider="deepseek",
                    base_url="https://api.deepseek.com/v1",
                    model_daily="deepseek-chat",
                    model_reasoning="deepseek-reasoner",
                    api_key="",
                ),
                tredict_sync_enabled=False,
                hr_max_bpm=182,
                hr_rest_bpm=50,
            ),
            sess,
        )
        cfg = effective_llm_config(sess, s)
        assert cfg.api_key == "sk-db-secret-9999"
        assert is_tredict_sync_enabled(sess, s) is False
        h = health(sess)
        tredict_dep = next(d for d in h.deps if d.name == "tredict")
        assert tredict_dep.ok is True
        assert "disabled" in (tredict_dep.detail or "")


def test_tredict_sync_job_skips_when_disabled(tmp_path, monkeypatch):
    with _mem_session() as sess:
        s = _settings(tmp_path)
        set_tredict_sync_enabled(sess, False)

        @contextmanager
        def _scope():
            yield sess

        monkeypatch.setattr(sched, "session_scope", _scope)
        monkeypatch.setattr(sched, "get_settings", lambda: s)
        monkeypatch.setattr(
            sched,
            "run_tredict_sync",
            lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not run")),
        )

        res = sched.run_tredict_sync_job()
        assert res["ok"] is True
        assert res["skipped"] is True


def test_local_evening_sync_runs_without_tredict(tmp_path):
    s = _settings(tmp_path)
    day = dt.date(2026, 12, 1)

    class _FakeGarmin:
        def __init__(self):
            self.synced: list[tuple[dt.date, list[str]]] = []

        def sync_day(self, d, *, datasets=None):
            self.synced.append((d, list(datasets or [])))
            return SimpleNamespace(written=["activities"], skipped=[], errors={})

        def refresh_day(self, d, *, datasets=None, **_kw):
            return (
                SimpleNamespace(
                    written=[],
                    superseded=[],
                    skipped=list(datasets or []),
                    missing=[],
                    errors={},
                ),
                {},
            )

        def standardize(self, d):
            from app.schemas.domain import StandardDaily

            return StandardDaily(date=d)

    with _mem_session() as sess:
        out = run_local_evening_sync(sess, s, garmin=_FakeGarmin(), today=day)
        assert out["ok"] is True
        assert out["load_updated"] is True
        assert out["today_refresh"]["refreshed"] is True


def test_scheduler_registers_local_evening_sync():
    s = sched.build_scheduler()
    assert s.get_job("local_evening_sync") is not None


def test_build_today_plan_attaches_today_plan_id_to_daily_report(tmp_path):
    day = dt.date(2026, 10, 14)
    quality = grade(day, QualityLevel.ADJUSTMENT, {"resting_heart_rate"})
    risk = evaluate(RiskInput(on_date=day, acwr_ratio=1.6, hrv_status="LOW"))
    assert risk.priority is PriorityLevel.REST
    rep = DailyReport(date=day, quality=quality, risk=risk, version=1)

    with _mem_session() as sess:
        sess.add(DailyReportRow(date=day, payload=rep.model_dump(mode="json"), version=1))
        sess.commit()

        ts = build_today_plan(sess, day, _settings(tmp_path))
        assert ts is not None
        row = sess.get(DailyReportRow, 1)
        assert row is not None
        assert row.payload["today_plan_id"] == ts.id


def test_backup_and_upgrade_migrates_legacy_db_and_creates_backup(tmp_path):
    from pathlib import Path

    backend_dir = Path(__file__).resolve().parents[1]
    db = tmp_path / "health.db"
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "app" / "db" / "migrations"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db}")

    # 模拟旧库在上一版 head (d4e6f8a1b3c5) 并删掉 alembic_version（等价旧 create_all）
    command.upgrade(cfg, "d4e6f8a1b3c5")
    conn = sqlite3.connect(db)
    try:
        conn.execute("DROP TABLE alembic_version")
        conn.commit()
    finally:
        conn.close()

    res = backup_and_upgrade(db)
    assert res["migrated"] is True
    assert res["stamped_from"] == "d4e6f8a1b3c5"
    assert res["backup"] is not None
    assert Path(res["backup"]).exists()

    # 幂等再次运行
    res2 = backup_and_upgrade(db)
    assert res2["already_head"] is True
    assert res2["migrated"] is False


def test_reasoning_model_bumps_max_tokens_to_prevent_json_truncation(tmp_path):
    from app.adapters.llm import LlmAdapter, LlmRuntimeConfig

    captured: dict = {}

    class _FakeCompletions:
        def create(self, **kwargs):
            captured.update(kwargs)
            msg = SimpleNamespace(content='{"ok": true}')
            return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="stop")])

    class _FakeClient:
        def __init__(self):
            self.chat = SimpleNamespace(completions=_FakeCompletions())

    adapter = LlmAdapter(
        _settings(tmp_path),
        runtime=LlmRuntimeConfig(api_key="sk-test", model_reasoning="deepseek-reasoner"),
    )
    adapter._client = _FakeClient()
    out = adapter.chat_json(
        [{"role": "user", "content": "hi"}],
        model="deepseek-reasoner",
        max_tokens=2000,
    )
    assert out == {"ok": True}
    assert captured["max_tokens"] >= 8192
    assert "response_format" not in captured
    assert "temperature" not in captured
