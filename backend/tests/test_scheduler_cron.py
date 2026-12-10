"""调度器 cron 星期语义修正（P2）。

背景（真实故障 2026-10-27）：
``WEEKLY_JOB_CRON=0 9 * * 1`` 本意是「每周一 09:00」，但审计日志显示 weekly 任务在
**周二** 09:00 执行（``audit/2026-10-27.jsonl`` 中 ``weekly:2026-10-19`` 的时间戳为
``2026-10-27T09:00:00``，而 10-27 是周二）。

根因：``CronTrigger.from_crontab()`` 把 day_of_week 的数字按 **APScheduler 语义**解释
（0=周一 … 6=周日），而标准 crontab 是 **0/7=周日、1=周一 … 6=周六**。
两者相差一天，且 ``from_crontab`` 不做换算。

实测（APScheduler 3.x）：
    CronTrigger.from_crontab("0 9 * * 1") 的 next_fire_time = 2026-11-03（周二）

契约：``_crontab_trigger()`` 必须按 **crontab 标准**解释 day_of_week。
"""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

import pytest

TZ = ZoneInfo("Asia/Shanghai")
NOW = dt.datetime(2026, 10, 27, 14, 0, tzinfo=TZ)  # 周二


def _next_weekday(expr: str) -> str:
    from app.orchestrator.scheduler import _crontab_trigger

    trigger = _crontab_trigger(expr, "Asia/Shanghai")
    nxt = trigger.get_next_fire_time(None, NOW)
    assert nxt is not None
    return nxt.astimezone(TZ).strftime("%A")


def test_weekday_1_means_monday() -> None:
    """crontab 的 1 = 周一（不是 APScheduler 的周二）。"""
    assert _next_weekday("0 9 * * 1") == "Monday"


def test_weekday_0_means_sunday() -> None:
    """crontab 的 0 = 周日。"""
    assert _next_weekday("0 9 * * 0") == "Sunday"


def test_weekday_7_also_means_sunday() -> None:
    """crontab 允许 7 作为周日的等价写法。"""
    assert _next_weekday("0 9 * * 7") == "Sunday"


def test_weekday_6_means_saturday() -> None:
    assert _next_weekday("0 9 * * 6") == "Saturday"


def test_wildcard_weekday_is_unaffected() -> None:
    """``*`` 不受换算影响：daily 任务次日 07:30 触发。"""
    from app.orchestrator.scheduler import _crontab_trigger

    trigger = _crontab_trigger("30 7 * * *", "Asia/Shanghai")
    nxt = trigger.get_next_fire_time(None, NOW)
    assert nxt is not None
    local = nxt.astimezone(TZ)
    assert (local.hour, local.minute) == (7, 30)
    assert local.date() == dt.date(2026, 10, 28)


def test_comma_separated_weekdays() -> None:
    """``1,3`` = 周一、周三；周二之后的下一次应是周三。"""
    assert _next_weekday("0 9 * * 1,3") == "Wednesday"


def test_invalid_field_count_raises() -> None:
    """段数不对必须显式报错，而不是静默降级。"""
    from app.orchestrator.scheduler import _crontab_trigger

    with pytest.raises(ValueError):
        _crontab_trigger("30 7 * * *  # 每日 07:30", "Asia/Shanghai")


def test_unsupported_range_syntax_raises() -> None:
    """区间/步长写法暂不支持，必须报错而非猜测。"""
    from app.orchestrator.scheduler import _crontab_trigger

    with pytest.raises(ValueError):
        _crontab_trigger("0 9 * * 1-5", "Asia/Shanghai")


def test_default_weekly_job_cron_is_monday_midnight() -> None:
    """默认周任务改为每周一凌晨 00:00（Asia/Shanghai）。"""
    from app.config import Settings
    from app.orchestrator.scheduler import _crontab_trigger

    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.weekly_job_cron == "0 0 * * 1"
    trigger = _crontab_trigger(s.weekly_job_cron, s.sched_tz)
    nxt = trigger.get_next_fire_time(None, NOW)
    assert nxt is not None
    local = nxt.astimezone(TZ)
    assert local.strftime("%A") == "Monday"
    assert (local.hour, local.minute) == (0, 0)


def test_run_weekly_job_generates_w1_report_and_rolls_w2_w3(tmp_path, monkeypatch) -> None:
    """W2 周一 00:00 触发：生成 W1 周报，并按已确定排班滚动生成 W2 和 W3 计划。"""
    from contextlib import contextmanager

    from sqlmodel import Session, SQLModel, create_engine, select

    from app.config import Settings
    from app.db.models import WeeklyReportRow
    from app.orchestrator import scheduler
    from app.services.plan12w_service import generate_plan12w, update_plan12w_schedule
    from app.services.plan_service import confirm_weekly_plan, latest_weekly_plan

    s = Settings(  # type: ignore[call-arg]
        _env_file=None,
        raw_data_dir=tmp_path / "raw",
        db_path=tmp_path / "db" / "health.db",
        audit_dir=tmp_path / "audit",
        garmin_tokenstore=tmp_path / "tokens",
    )
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)

    w1 = dt.date(2026, 10, 5)
    w2 = w1 + dt.timedelta(days=7)
    w3 = w1 + dt.timedelta(days=14)
    w2_night = w2 + dt.timedelta(days=1)

    with Session(engine) as sess:
        # W1 期间：生成并确认 W1；提前勾选并「确定」锁定 W2（夜班）和 W3（无夜班）
        generate_plan12w(
            sess,
            s,
            start_date=w1,
            night_shift_days=[w1 + dt.timedelta(days=2)],
            no_night_shift_weeks=[],
            confirmed_schedule_weeks=[w1],
        )
        confirm_weekly_plan(sess, w1, s)
        update_plan12w_schedule(
            sess,
            s,
            anchor_date=w1,
            night_shift_days=[w1 + dt.timedelta(days=2), w2_night],
            no_night_shift_weeks=[w3],
            confirmed_schedule_weeks=[w1, w2, w3],
        )
        # 静默保存排班本身不触发生成 W2/W3 课表
        assert latest_weekly_plan(sess, w2) is None
        assert latest_weekly_plan(sess, w3) is None

    @contextmanager
    def _fake_scope():
        with Session(engine) as sess:
            yield sess

    monkeypatch.setattr(scheduler, "get_settings", lambda: s)
    monkeypatch.setattr(scheduler, "session_scope", _fake_scope)

    out = scheduler.run_weekly_job(today=w2)
    assert out["week_start"] == w2.isoformat()
    assert out["steps"]["weekly_review"] == w1.isoformat()
    assert out["steps"]["plan12w_roll"] == w1.isoformat()
    assert out["steps"]["weekly_plan"].startswith("v")
    assert out["steps"]["next_weekly_plan"].startswith("v")

    with Session(engine) as sess:
        rep = sess.exec(
            select(WeeklyReportRow).where(WeeklyReportRow.week_start == w1)
        ).first()
        assert rep is not None
        # W1 已确认版本受保护
        w1_plan = latest_weekly_plan(sess, w1)
        assert w1_plan is not None and w1_plan.status == "confirmed"
        # W2 与 W3 均已滚动生成 7 天草稿，且 W2 夜班生效
        w2_plan = latest_weekly_plan(sess, w2)
        w3_plan = latest_weekly_plan(sess, w3)
        assert w2_plan is not None and len(w2_plan.days) == 7
        assert any(d.date == w2_night and d.is_night_shift for d in w2_plan.days)
        assert w3_plan is not None and len(w3_plan.days) == 7
