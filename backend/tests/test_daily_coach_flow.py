"""Phase 3 单元测试：每日动态调课建议单 + LLM 越界兜底 + 一键确认同步佳明课程库 + 钉钉摘要。"""

from __future__ import annotations

import datetime as dt

from pydantic import SecretStr
from sqlmodel import Session, SQLModel, create_engine

from app.config import Settings
from app.db.models import DailyReportRow, TrainingLoadRow
from app.domain.quality import grade
from app.domain.risk import RiskInput, evaluate
from app.schemas.api import DailyProposalConfirmRequest, WeeklyPlan
from app.schemas.domain import DailyReport, StandardDaily, TrainingSession, WeekPlanDay
from app.schemas.enums import QualityLevel, SessionStatus, Sport
from app.services.daily_coach_service import (
    confirm_daily_proposal,
    generate_daily_proposal,
    get_daily_proposal,
)
from app.services.dingtalk_service import build_daily_markdown, push_daily_report
from app.services.plan_service import save_weekly_plan
from app.storage.standard_store import upsert_standard

D = dt.date(2026, 12, 3)


def _settings(tmp_path, **kw) -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        raw_data_dir=tmp_path / "raw",
        db_path=tmp_path / "db" / "health.db",
        audit_dir=tmp_path / "audit",
        garmin_tokenstore=tmp_path / "tokens",
        **kw,
    )


def _seed_weekly_and_baseline(session: Session, *, good_recovery: bool) -> None:
    monday = D - dt.timedelta(days=D.weekday())
    # 建 20 天成熟基线
    for i in range(1, 21):
        past = D - dt.timedelta(days=i)
        upsert_standard(
            session,
            StandardDaily(
                date=past,
                resting_heart_rate=52,
                hrv_last_night_avg=58.0,
                hrv_status="BALANCED",
                sleep_duration_sec=int(7.5 * 3600),
                sleep_score=82,
                body_battery_morning=80,
            ),
        )
        load_v = 0.0 if ((good_recovery and i <= 3) or i % 3 == 0) else 45.0
        session.add(
            TrainingLoadRow(
                date=past,
                by_sport={"running": load_v} if load_v else {},
                combined=load_v,
            )
        )

    # 当日生理状态
    upsert_standard(
        session,
        StandardDaily(
            date=D,
            resting_heart_rate=51 if good_recovery else 57,
            hrv_last_night_avg=62.0 if good_recovery else 42.0,
            hrv_status="BALANCED" if good_recovery else "LOW",
            sleep_duration_sec=int((7.8 if good_recovery else 5.1) * 3600),
            sleep_score=86 if good_recovery else 56,
            body_battery_morning=85 if good_recovery else 48,
        ),
    )

    # 写入日报
    quality = grade(
        D,
        QualityLevel.ADJUSTMENT,
        {"resting_heart_rate", "hrv_last_night_avg", "sleep_duration_sec"},
    )
    risk = evaluate(RiskInput(on_date=D, acwr_ratio=0.75 if good_recovery else 1.12))
    session.add(
        DailyReportRow(
            date=D,
            payload=DailyReport(date=D, quality=quality, risk=risk).model_dump(mode="json"),
            version=1,
        )
    )

    # 写入本周计划（今天原定课表）
    today_sess = (
        TrainingSession(
            id=f"session-{D.isoformat()}",
            date=D,
            sport=Sport.RUNNING,
            name="30min @125~139 有氧轻松跑",
            duration_min=30,
            target_hr_zone="Z2",
            status=SessionStatus.CONFIRMED,
        )
        if good_recovery
        else TrainingSession(
            id=f"session-{D.isoformat()}",
            date=D,
            sport=Sport.RUNNING,
            name="5×5min @140~152 有氧间歇跑步",
            duration_min=45,
            target_hr_zone="Z3",
            status=SessionStatus.CONFIRMED,
        )
    )
    days = [
        WeekPlanDay(
            date=monday + dt.timedelta(days=k),
            weekday=k,
            session=today_sess if (monday + dt.timedelta(days=k)) == D else None,
        )
        for k in range(7)
    ]
    save_weekly_plan(session, WeeklyPlan(week_start=monday, days=days), "confirmed")
    session.commit()


def test_daily_proposal_downgrades_and_falls_back_on_llm_violate(tmp_path, monkeypatch):
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    s = _settings(tmp_path, llm_api_key=SecretStr("sk-test"))

    with Session(engine) as sess:
        _seed_weekly_and_baseline(sess, good_recovery=False)

        # 模拟 LLM 试图越权安排 Z4 间歇 → 必须被安全护栏拦下并回退本地规则
        monkeypatch.setattr(
            "app.adapters.llm.LlmAdapter.chat_json",
            lambda *_a, **_kw: {
                "sport": "running",
                "name": "冲刺间歇",
                "duration_min": 50,
                "target_hr_zone": "Z4",
                "coach_rationale": "坚持练",
            },
        )
        prop = generate_daily_proposal(sess, D, s, use_llm=True)
        assert prop.decision == "DOWNGRADE"
        assert prop.source == "fallback_rule"
        assert prop.status == "pending"
        assert prop.proposed_session is not None
        assert prop.proposed_session.target_hr_zone == "Z2"
        assert (prop.proposed_session.duration_min or 0) <= 30

        # 日报 today_plan_id 同步更新
        rep_row = sess.get(DailyReportRow, 1)
        assert rep_row is not None
        assert rep_row.payload["today_plan_id"] == prop.proposed_session.id


def test_daily_proposal_confirm_and_dingtalk_integration(tmp_path, monkeypatch):
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    s = _settings(
        tmp_path,
        dingtalk_webhook="https://oapi.dingtalk.com/robot/send?access_token=t",
        app_base_url="http://hs.qingtianjian.com:18080",
    )
    garmin_calls: list[tuple[str, object]] = []

    class _FakeGarmin:
        def __init__(self, _s):
            pass

        def upload_workout(self, payload):
            garmin_calls.append(("upload", payload["workoutName"]))
            return 501

        def update_workout(self, wid, payload):
            garmin_calls.append(("update", (wid, payload["workoutName"])))
            return wid

        def schedule_workout(self, _wid, _day):
            raise AssertionError("不得自动排手表日历")

        def delete_workout(self, _wid):
            raise AssertionError("不得删除旧课程")

    monkeypatch.setattr("app.services.plan_upload.GarminAdapter", _FakeGarmin)

    with Session(engine) as sess:
        _seed_weekly_and_baseline(sess, good_recovery=True)
        prop = generate_daily_proposal(sess, D, s, use_llm=False)
        assert prop.decision == "UPGRADE_MAKEUP"
        assert prop.status == "pending"
        assert garmin_calls == []  # 生成建议绝不静默写手表

        # 钉钉摘要包含调课信息
        sent_texts: list[str] = []
        monkeypatch.setattr(
            "app.adapters.dingtalk.DingTalkClient.send_markdown",
            lambda _self, _t, txt: sent_texts.append(txt) or {"errcode": 0},
        )
        push_res = push_daily_report(sess, D, s)
        assert push_res["ok"] is True
        assert "教练调课" in sent_texts[0]

        # 用户一键确认 → 写入佳明课程库（schedule=False）
        req = DailyProposalConfirmRequest(action="confirm_proposed", sync_garmin=True)
        res = confirm_daily_proposal(
            sess, prop.id, s, action=req.action, sync_garmin=req.sync_garmin
        )
        assert res.proposal.status == "confirmed"
        assert res.proposal.garmin_workout_id == 501
        assert res.garmin_upload is not None
        assert res.garmin_upload.status == "uploaded"
        assert garmin_calls == [("upload", res.session.name if res.session else "")]

        # 确认无 proposal 时 build_daily_markdown 向后兼容
        _, plain_md = build_daily_markdown(
            DailyReport(**sess.get(DailyReportRow, 1).payload),
            plan_name="原课",
            base_url="",
        )
        assert "今日安排：原课" in plain_md
        assert get_daily_proposal(sess, D) is not None


def test_confirm_rest_proposal_keeps_upload_blocked_and_skips_garmin(tmp_path, monkeypatch):
    """P1 恢复日经前端确认时，必须保持 upload_allowed=False 且绝不上传佳明。"""
    s = _settings(tmp_path)
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)

    class _ForbidGarmin:
        def __init__(self, _s):
            pass

        def upload_workout(self, _payload):
            raise AssertionError("P1 恢复日严禁上传 Garmin")

        def update_workout(self, _wid, _payload):
            raise AssertionError("P1 恢复日严禁更新 Garmin")

    monkeypatch.setattr("app.services.plan_upload.GarminAdapter", _ForbidGarmin)

    with Session(engine) as sess:
        _seed_weekly_and_baseline(sess, good_recovery=False)
        upsert_standard(
            sess,
            StandardDaily(
                date=D,
                resting_heart_rate=64,
                hrv_last_night_avg=35.0,
                hrv_status="LOW",
                sleep_duration_sec=int(3.5 * 3600),
                sleep_score=30,
                body_battery_morning=15,
            ),
        )
        prop = generate_daily_proposal(sess, D, s, use_llm=False)
        assert prop.decision == "REST"
        assert prop.proposed_session is not None
        assert prop.proposed_session.sport == Sport.MOBILITY
        assert prop.proposed_session.upload_allowed is False

        res = confirm_daily_proposal(
            sess, prop.id, s, action="confirm_proposed", sync_garmin=True
        )
        assert res.proposal.status == "confirmed"
        assert res.proposal.garmin_workout_id is None
        assert res.garmin_upload is None
        assert res.session is not None
        assert res.session.upload_allowed is False
