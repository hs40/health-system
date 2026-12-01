"""Tredict 镜像全量对账、自生成数据拉取与容器内三路校验回归测试（2026-11-30）。"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import Settings
from app.db.models import MessageRow, TredictActivityRow, TredictGeneratedRow
from app.schemas.domain import StandardDaily
from app.services.cloud_verify_service import verify_post_sync
from app.services.sync_status import get_full_sync_status
from app.services.tredict_mirror import reconcile_cloud_mirror, sync_tredict_generated
from app.services.tredict_sync_service import run_tredict_sync
from app.storage.activity_source import ActivityRef
from app.storage.standard_store import upsert_standard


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


# ============================================================
# 1. R-4：镜像表全量对账（增新 / 改元数据 / 删僵尸 / 回填匹配）
# ============================================================
def test_reconcile_cloud_mirror_inserts_updates_deletes_and_matches(session):
    # 预先放入 1 条僵尸已删行 + 1 条未匹配旧行
    session.add(
        TredictActivityRow(
            tredict_id="stale-deleted",
            utc_datetime=dt.datetime(2026, 11, 20, 9, 0, 0),
            local_date=dt.date(2026, 11, 20),
            sport_type="running",
            title="旧记录",
            matched_garmin_id=None,
            match_confidence="none",
        )
    )
    session.add(
        TredictActivityRow(
            tredict_id="tid-keep",
            utc_datetime=dt.datetime(2026, 11, 26, 9, 28, 2),
            local_date=dt.date(2026, 11, 26),
            sport_type="running",
            sub_sport_type="generic",
            title="旧标题",
            duration_sec=3180,
            duration_total_sec=3180,
            matched_garmin_id=None,
            match_confidence="none",
            payload_sha256="detail-sha-preserved",
        )
    )
    session.commit()

    cloud = [
        {
            "id": "tid-keep",
            "date": "2026-11-26T09:28:02.000Z",
            "sportType": "running",
            "subSportType": "generic",
            "title": "新标题 轻松跑",
            "summary": {"duration": 3180, "durationTotal": 3180, "heartrate": 132},
        },
        {
            "id": "tid-new",
            "date": "2026-11-29T09:08:23.000Z",
            "sportType": "running",
            "subSportType": "generic",
            "title": "阈值跑",
            "summary": {"duration": 2585, "durationTotal": 2585, "heartrate": 136},
        },
    ]
    activities = {
        "666311044": ActivityRef(
            activity_id="666311044",
            activity_type="running",
            name="轻松跑",
            start_local=dt.datetime(2026, 11, 26, 17, 28, 2),
            start_utc=dt.datetime(2026, 11, 26, 9, 28, 2),
            duration_sec=3180,
            payload={"averageHR": 132},
        ),
        "667422120": ActivityRef(
            activity_id="667422120",
            activity_type="running",
            name="阈值跑",
            start_local=dt.datetime(2026, 11, 29, 17, 8, 23),
            start_utc=dt.datetime(2026, 11, 29, 9, 8, 23),
            duration_sec=2585,
            payload={"averageHR": 136},
        ),
    }

    stats = reconcile_cloud_mirror(session, cloud, activities)
    session.commit()

    assert stats == {"inserted": 1, "updated": 1, "deleted": 1, "matched": 2, "unmatched": 0}
    assert session.get(TredictActivityRow, "stale-deleted") is None
    kept = session.get(TredictActivityRow, "tid-keep")
    assert kept is not None
    # 既有契约：不覆盖已有行的快照字段，但回填 matched_garmin_id
    assert kept.title == "旧标题"
    assert kept.matched_garmin_id == "666311044"
    assert kept.payload_sha256 == "detail-sha-preserved"
    added = session.get(TredictActivityRow, "tid-new")
    assert added is not None and added.matched_garmin_id == "667422120"


# ============================================================
# 2. R-5：tredict_generated 增量拉取与幂等
# ============================================================
def test_sync_tredict_generated_upserts_and_is_idempotent(session):
    class _GenTredict:
        def fetch_efforts(self, *, since, until):
            return {"20261129": [[70], [3]]}

        def fetch_capacity(self):
            return {"running": [{"timestamp": "2026-09-01T13:41:46.000Z", "hrMax": 170}]}

        def fetch_zones(self):
            return {"running": {"heartrate": {"2026-09-01T13:41:46.000Z": [120, 140]}}}

    t = _GenTredict()
    s1 = sync_tredict_generated(session, t, dt.date(2026, 11, 30))
    assert s1["effort"]["insert"] == 1
    assert s1["capacity"]["insert"] == 1
    assert s1["zones"]["insert"] == 1
    assert s1["errors"] == []

    s2 = sync_tredict_generated(session, t, dt.date(2026, 11, 30))
    assert s2["effort"]["same"] == 1
    assert s2["capacity"]["same"] == 1
    assert s2["zones"]["same"] == 1
    assert len(session.exec(select(TredictGeneratedRow)).all()) == 3


# ============================================================
# 3. R-6：三路校验落盘 + 运维台可读 + 差异触发钉钉告警
# ============================================================
def _write_day_health(raw_root: Path, day: str, *, weight_g: float, max_hr: int) -> None:
    g = raw_root / "garmin"
    for sub in ("daily_summary", "weight", "hrv", "sleep"):
        (g / sub).mkdir(parents=True, exist_ok=True)
    (g / "daily_summary" / f"{day}.json").write_text(
        json.dumps(
            {
                "restingHeartRate": 50,
                "minHeartRate": 46,
                "maxHeartRate": max_hr,
                "totalSteps": 8500,
            }
        ),
        encoding="utf-8",
    )
    (g / "weight" / f"{day}.json").write_text(
        json.dumps(
            {
                "weight": weight_g,
                "timestampGMT": int(
                    dt.datetime.fromisoformat(f"{day}T01:00:00+00:00").timestamp() * 1000
                ),
            }
        ),
        encoding="utf-8",
    )


def test_verify_post_sync_detects_weight_and_hr_drift_and_writes_report(session, settings):
    day = dt.date(2026, 11, 28)
    today = dt.date(2026, 11, 30)
    _write_day_health(Path(settings.raw_data_dir), day.isoformat(), weight_g=68900, max_hr=148)
    upsert_standard(
        session,
        StandardDaily(
            date=day,
            resting_heart_rate=50,
            min_heart_rate=46,
            max_heart_rate=148,
            steps=8500,
            weight_kg=68.9,
        ),
    )

    # 云端少了体重且 hrMaxDynamic 停留在早晨值 83
    cloud_health = {
        "hrv": {},
        "sleep": {},
        "bodyvalues": [
            {
                "timestamp": "2026-11-28T22:00:00.000Z",
                "bodyHeightInCentimeter": 170,
                "restingHeartrate": 50,
                "hrRestDynamic": 46,
                "hrMaxDynamic": 83,
            }
        ],
    }
    report = verify_post_sync(
        session,
        settings,
        cloud_health=cloud_health,
        activity_verify={"only_garmin": [], "missing_hr": []},
        mirror_stats={"inserted": 0, "updated": 0, "deleted": 0, "matched": 0, "unmatched": 0},
        today=today,
    )
    assert report["health_diff"] == 2  # weightInKilograms + hrMaxDynamic
    assert report["db_diff"] == 0
    assert report["diff"] == 2
    assert (Path(settings.audit_dir) / "cloud-verify-2026-11-30.json").exists()

    # 运维台 sync-status 能直接读取该报告
    status = get_full_sync_status(session, settings)
    assert status["last_verification"]["diff"] == 2
    assert status["last_verification"]["report"] == "cloud-verify-2026-11-30.json"


def test_run_tredict_sync_runs_health_refresher_before_upload_and_alerts_on_verify_diff(
    session, settings, monkeypatch
):
    order: list[str] = []
    day = dt.date(2026, 11, 28)
    today = dt.date(2026, 11, 30)

    def _health_refresher(d: dt.date) -> dict:
        order.append("health_refresh")
        _write_day_health(Path(settings.raw_data_dir), day.isoformat(), weight_g=68900, max_hr=148)
        upsert_standard(
            session,
            StandardDaily(
                date=day,
                resting_heart_rate=50,
                steps=8500,
                weight_kg=68.9,
            ),
        )
        return {
            "refreshed_days": [day.isoformat()],
            "weight_updated": [day.isoformat()],
            "errors": [],
        }

    class _DriftTredict:
        """模拟云端拒绝合并导致 post 后仍有差异，触发三路校验红灯与钉钉告警。"""

        def check_health_access(self):
            return {"ok": True, "status": 200, "kind": "ok", "detail": ""}

        def fetch_activity_list(self, *, extended=False):
            return []

        def fetch_health(self):
            order.append("fetch_health")
            return {
                "hrv": {},
                "sleep": {},
                "bodyvalues": [
                    {
                        "timestamp": "2026-11-28T22:00:00.000Z",
                        "bodyHeightInCentimeter": 170,
                        "restingHeartrate": 50,
                        "hrRestDynamic": 46,
                        "hrMaxDynamic": 83,
                    }
                ],
            }

        def post_batch(self, url, key, records):
            order.append(f"post:{key}")
            return {"ok": len(records), "fail": 0, "errors": []}

    dt_mock = MagicMock()
    monkeypatch.setattr("app.services.tredict_alerts.DingTalkClient.send_markdown", dt_mock)

    res = run_tredict_sync(
        session,
        settings,
        garmin=object(),
        tredict=_DriftTredict(),
        fit_fetcher=lambda aid: None,
        today=today,
        health_refresher=_health_refresher,
    )

    assert order[0] == "health_refresh"
    assert "post:bodyvalues" in order
    assert res["ok"] is False
    assert res["cloud_verify"]["health_diff"] == 2
    assert dt_mock.call_count == 1
    assert "健康数据三路校验存在 2 处差异" in dt_mock.call_args[0][1]
    assert len(session.exec(select(MessageRow)).all()) == 1
