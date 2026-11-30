"""Tredict 401/403 门控熔断、心率完整性核查与钉钉告警回归测试（2026-11-30）。"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from app.adapters.tredict import TredictAdapter
from app.config import Settings
from app.db.models import AuditEventRow, MessageRow
from app.errors import AppError
from app.services.tredict_sync_service import run_tredict_sync


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        raw_data_dir=tmp_path / "raw",
        db_path=tmp_path / "db" / "t.db",
        audit_dir=tmp_path / "audit",
        garmin_tokenstore=tmp_path / "tokens",
        tredict_token="tok-test",
        dingtalk_webhook="https://oapi.dingtalk.com/robot/send?access_token=fake",
    )


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


class _ProbeTredict:
    """支持 check_health_access 的测试替身。"""

    def __init__(self, *, health_access: dict, cloud=None, health=None):
        self._ha = health_access
        self.cloud = list(cloud or [])
        self.health = health or {"hrv": {}, "sleep": {}, "bodyvalues": []}
        self.upload_calls: list = []
        self.health_fetched = False
        self.list_fetched = False

    def check_health_access(self) -> dict:
        return dict(self._ha)

    def fetch_activity_list(self, *, extended: bool = False):
        self.list_fetched = True
        return list(self.cloud)

    def upload_activity(self, aid, fit_bytes, *, name="", notes=""):
        self.upload_calls.append((aid, fit_bytes, name, notes))
        return {"ok": True, "status": 201, "exists": False, "text": ""}

    def fetch_health(self):
        self.health_fetched = True
        return self.health

    def post_batch(self, url, key, records):
        return {"ok": len(records), "fail": 0, "errors": []}


def _write_act_and_fit(raw_root: Path, aid: str, gmt: str, avg_hr: float | None = 136.0) -> None:
    d = raw_root / "garmin" / "activities"
    d.mkdir(parents=True, exist_ok=True)
    act = {
        "activityId": aid,
        "activityName": f"跑步-{aid}",
        "startTimeGMT": gmt,
        "startTimeLocal": gmt,
        "activityType": {"typeKey": "running"},
        "duration": 2585,
    }
    if avg_hr is not None:
        act["averageHR"] = avg_hr
    (d / "2026-11-29.json").write_text(json.dumps([act], ensure_ascii=False), encoding="utf-8")
    fd = raw_root / "garmin" / "fit"
    fd.mkdir(parents=True, exist_ok=True)
    (fd / f"{aid}.fit").write_bytes(b"FIT-OK")


# ============================================================
# 1. TredictAdapter: check_health_access / _fetch_series_all / delete_activity
# ============================================================
def test_adapter_check_health_access_classifies_200_401_403(settings, monkeypatch):
    adapter = TredictAdapter(settings)

    def _fake(status: int, text: str = ""):
        return lambda *a, **kw: httpx.Response(status, text=text)

    monkeypatch.setattr(adapter, "_request", _fake(200, '{"hrv":{}}'))
    assert adapter.check_health_access()["kind"] == "ok"

    monkeypatch.setattr(adapter, "_request", _fake(401, "Please log into the Tredict web app"))
    r401 = adapter.check_health_access()
    assert r401["ok"] is False
    assert r401["kind"] == "token_inactive"
    assert "log into" in r401["detail"]

    monkeypatch.setattr(adapter, "_request", _fake(403, '{"error":"HEALTH_CONSENT_REQUIRED"}'))
    r403 = adapter.check_health_access()
    assert r403["ok"] is False
    assert r403["kind"] == "consent_required"
    assert "HEALTH_CONSENT_REQUIRED" in r403["detail"]


def test_adapter_fetch_series_all_preserves_error_body(settings, monkeypatch):
    adapter = TredictAdapter(settings)
    monkeypatch.setattr(
        adapter,
        "_request",
        lambda *a, **kw: httpx.Response(403, text='{"error":"HEALTH_CONSENT_REQUIRED"}'),
    )
    with pytest.raises(AppError) as ei:
        adapter._fetch_series_all("https://www.tredict.com/api/oauth/v2/hrv", "hrv")
    assert "403" in str(ei.value)
    assert "HEALTH_CONSENT_REQUIRED" in str(ei.value)


def test_adapter_delete_activity_calls_delete(settings, monkeypatch):
    adapter = TredictAdapter(settings)
    called = {}

    def _fake(method, url, **kw):
        called["method"] = method
        called["url"] = url
        return httpx.Response(200, text="ok")

    monkeypatch.setattr(adapter, "_request", _fake)
    r = adapter.delete_activity("tid-123")
    assert r["ok"] is True
    assert called["method"] == "DELETE"
    assert called["url"].endswith("/activity/tid-123")


# ============================================================
# 2. 前置门控：403 / 401 时熔断活动上传 + 推钉钉 + 同日去重
# ============================================================
@pytest.mark.parametrize(
    "kind,status,expect_tip",
    [
        ("consent_required", 403, "隐私同意"),
        ("token_inactive", 401, "休眠"),
    ],
)
def test_preflight_gate_blocks_upload_and_sends_dingtalk(
    session, settings, monkeypatch, kind, status, expect_tip
):
    _write_act_and_fit(Path(settings.raw_data_dir), "667422120", "2026-11-29 09:08:23", 136.0)
    fake_t = _ProbeTredict(
        health_access={"ok": False, "status": status, "kind": kind, "detail": "blocked"}
    )
    dt_mock = MagicMock()
    monkeypatch.setattr("app.services.tredict_alerts.DingTalkClient.send_markdown", dt_mock)

    day = dt.date(2026, 11, 29)
    res = run_tredict_sync(
        session, settings, tredict=fake_t, fit_fetcher=lambda aid: None, today=day
    )

    assert res["ok"] is False
    assert fake_t.upload_calls == []
    assert fake_t.health_fetched is False
    assert fake_t.list_fetched is False
    assert dt_mock.call_count == 1
    assert expect_tip in dt_mock.call_args[0][1]

    msgs = session.exec(select(MessageRow)).all()
    assert len(msgs) == 1
    assert expect_tip in msgs[0].body
    assert len(session.exec(select(AuditEventRow)).all()) == 1

    # 同日再次触发：消息中心与钉钉均去重不重复刷屏
    run_tredict_sync(
        session, settings, tredict=fake_t, fit_fetcher=lambda aid: None, today=day
    )
    assert dt_mock.call_count == 1
    assert len(session.exec(select(MessageRow)).all()) == 1


# ============================================================
# 3. 云端心率完整性核查：本地有 avgHR、云端缺 heartrate → 判错并推钉钉
# ============================================================
def test_verify_detects_missing_cloud_hr_and_alerts(session, settings, monkeypatch):
    _write_act_and_fit(Path(settings.raw_data_dir), "667422120", "2026-11-29 09:08:23", 136.0)
    cloud_no_hr = [
        {
            "id": "e1djJY1a4Xjqz48c6EXzCt",
            "date": "2026-11-29T09:08:23.000Z",
            "sportType": "running",
            "subSportType": "generic",
            "summary": {"duration": 2585.0},  # 无 heartrate
        }
    ]
    fake_t = _ProbeTredict(
        health_access={"ok": True, "status": 200, "kind": "ok", "detail": ""},
        cloud=cloud_no_hr,
    )
    dt_mock = MagicMock()
    monkeypatch.setattr("app.services.tredict_alerts.DingTalkClient.send_markdown", dt_mock)

    res = run_tredict_sync(
        session,
        settings,
        tredict=fake_t,
        fit_fetcher=lambda aid: None,
        today=dt.date(2026, 11, 29),
    )

    assert res["ok"] is False
    assert len(res["verify"]["missing_hr"]) == 1
    assert res["verify"]["missing_hr"][0]["activity_id"] == "667422120"
    assert res["verify"]["missing_hr"][0]["local_avg_hr"] == 136.0
    assert dt_mock.call_count == 1
    assert "缺失心率" in dt_mock.call_args[0][1]


def test_verify_passes_when_cloud_hr_present(session, settings, monkeypatch):
    _write_act_and_fit(Path(settings.raw_data_dir), "667422120", "2026-11-29 09:08:23", 136.0)
    cloud_ok = [
        {
            "id": "e1djJY1a4Xjqz48c6EXzCt",
            "date": "2026-11-29T09:08:23.000Z",
            "sportType": "running",
            "subSportType": "generic",
            "summary": {"duration": 2585.0, "heartrate": 136},
        }
    ]
    fake_t = _ProbeTredict(
        health_access={"ok": True, "status": 200, "kind": "ok", "detail": ""},
        cloud=cloud_ok,
    )
    dt_mock = MagicMock()
    monkeypatch.setattr("app.services.tredict_alerts.DingTalkClient.send_markdown", dt_mock)

    res = run_tredict_sync(
        session,
        settings,
        tredict=fake_t,
        fit_fetcher=lambda aid: None,
        today=dt.date(2026, 11, 29),
    )

    assert res["ok"] is True
    assert res["verify"]["missing_hr"] == []
    assert dt_mock.call_count == 0
