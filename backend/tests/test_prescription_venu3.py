"""Phase 2 单元测试：佳明 Venu 3 课程协议（间歇 RepeatGroupDTO / 精确 bpm / 拉伸 / 原位更新）。"""

from __future__ import annotations

import datetime as dt

from sqlmodel import Session, SQLModel, create_engine

from app.config import Settings
from app.db.models import TrainingSessionRow
from app.domain.prescription import estimate_duration_sec, to_garmin_workout
from app.schemas.domain import StrengthSet, TrainingSession
from app.schemas.enums import SessionStatus, Sport
from app.services.plan_upload import upload_session

D = dt.date(2026, 12, 4)


def test_garmin_workout_supports_repeat_group_and_custom_bpm():
    ts = TrainingSession(
        id="s-iv",
        date=D,
        sport=Sport.RUNNING,
        name="5×5min @140~152 间歇跑",
        target_hr_zone="Z3",
        warmup=[{"name": "热身慢跑", "duration_sec": 300}],
        main=[
            {
                "repeat": 5,
                "steps": [
                    {
                        "kind": "interval",
                        "name": "间歇快跑",
                        "duration_sec": 300,
                        "hr_low": 140,
                        "hr_high": 152,
                    },
                    {"kind": "recovery", "name": "慢跑恢复", "duration_sec": 120, "hr_zone": 2},
                ],
            }
        ],
        cooldown=[{"name": "拉伸冷身", "duration_sec": 300}],
    )
    assert estimate_duration_sec(ts) == 300 + 5 * (300 + 120) + 300
    w = to_garmin_workout(ts)
    steps = w["workoutSegments"][0]["workoutSteps"]
    assert len(steps) == 3
    rep = steps[1]
    assert rep["type"] == "RepeatGroupDTO"
    assert rep["numberOfIterations"] == 5
    fast_step = rep["workoutSteps"][0]
    assert fast_step["targetType"]["workoutTargetTypeKey"] == "heart.rate.zone"
    assert fast_step["targetValueOne"] == 140.0
    assert fast_step["targetValueTwo"] == 152.0
    assert "zoneNumber" not in fast_step


def test_garmin_workout_supports_mobility_and_strength_sets():
    mob = TrainingSession(
        id="s-mob",
        date=D,
        sport=Sport.MOBILITY,
        name="全身柔韧拉伸",
        duration_min=40,
        main=[{"name": "髋胸椎柔韧拉伸", "duration_sec": 1800}],
    )
    wm = to_garmin_workout(mob)
    assert wm["sportType"]["sportTypeKey"] == "cardio_training"

    str_ts = TrainingSession(
        id="s-str",
        date=D,
        sport=Sport.STRENGTH,
        name="哑铃全身力量",
        duration_min=45,
        strength=[
            StrengthSet(exercise="高脚杯深蹲", sets=3, reps=10, load_kg=9.5, rest_sec=60),
        ],
    )
    ws = to_garmin_workout(str_ts)
    assert ws["sportType"]["sportTypeId"] == 5
    assert "9.5kg" in ws["workoutSegments"][0]["workoutSteps"][0]["description"]


def test_upload_session_force_update_keeps_library_only_and_updates_in_place(tmp_path, monkeypatch):
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    calls: list[tuple[str, object]] = []

    class _FakeGarmin:
        def __init__(self, _settings):
            pass

        def upload_workout(self, payload):
            calls.append(("upload", payload["workoutName"]))
            return 777

        def update_workout(self, wid, payload):
            calls.append(("update", (wid, payload["workoutName"])))
            return wid

        def delete_workout(self, _wid):
            raise AssertionError("绝不允许自动删除旧课程")

        def schedule_workout(self, _wid, _day):
            raise AssertionError("测试阶段绝不允许排进手表日历")

    monkeypatch.setattr("app.services.plan_upload.GarminAdapter", _FakeGarmin)
    settings = Settings(
        _env_file=None,
        raw_data_dir=tmp_path / "raw",
        db_path=tmp_path / "t.db",
        audit_dir=tmp_path / "audit",
    )

    with Session(engine) as sess:
        ts = TrainingSession(
            id=f"session-{D.isoformat()}",
            date=D,
            sport=Sport.RUNNING,
            name="轻松跑",
            duration_min=30,
            status=SessionStatus.CONFIRMED,
        )
        sess.add(
            TrainingSessionRow(
                id=ts.id,
                date=D,
                sport=ts.sport.value,
                name=ts.name,
                payload=ts.model_dump(mode="json"),
                status=SessionStatus.CONFIRMED.value,
            )
        )
        sess.commit()

        r1 = upload_session(sess, ts.id, settings, schedule=False)
        assert r1.status == "uploaded"
        assert r1.garmin_workout_id == 777
        assert calls[-1] == ("upload", "1204-轻松跑")

        # 确认修改后同日原位覆盖（force_update=True），不删旧课、不排期
        row = sess.get(TrainingSessionRow, ts.id)
        ts2 = ts.model_copy(update={"name": "调整有氧轻松跑 25min"})
        row.name = ts2.name
        row.payload = ts2.model_dump(mode="json")
        sess.add(row)
        sess.commit()

        r2 = upload_session(sess, ts.id, settings, schedule=False, force_update=True)
        assert r2.status == "uploaded"
        assert r2.garmin_workout_id == 777
        assert calls[-1] == ("update", (777, "调整1204-有氧轻松跑 25min"))
