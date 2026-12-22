"""调度器：日/周/月及晚间补齐定时任务（Asia/Shanghai）。

- 日任务（默认 07:30）：同步 → 睡眠门控 → 日报 → LLM 分析 → 当日计划 → 钉钉推送
  → 仅当 ``auto_upload_daily_plan=True`` 时自动上传课程库（默认 ``awaiting_confirm``）。
- 睡眠补同步（08:30–11:30 + 12:00 兜底）、周任务（周一 00:00）、月任务（每月 1 日 09:00）、
  晚间本地同步（22:50）、FIT 补齐（23:30）、官方动作库周同步（周日 04:00）。
- 下游步骤失败写入 ``out["steps"]`` 并结构化登记 Fault（``generalTech``），不阻断后续步骤。
"""

from __future__ import annotations

import contextlib
import datetime as dt
import logging
import signal
import sqlite3
import time
from collections.abc import Callable
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlmodel import select

from app.adapters.garmin import prune_superseded
from app.config import get_settings
from app.db.models import DailyReportRow
from app.db.session import init_db, session_scope
from app.domain.dates import local_now, local_today
from app.domain.fault_classifier import FaultKind
from app.domain.sleep import (
    NIGHT_SHIFT_DEADLINE_HOUR,
    SLEEP_COMPLETE,
    should_defer,
    sleep_state,
)
from app.domain.strength import catalog as exercise_catalog
from app.domain.strength import muscles as exercise_muscles
from app.logging_conf import log_context
from app.schemas.domain import StandardDaily
from app.schemas.enums import AuditCategory
from app.services.coach_service import analyze_daily, build_today_plan
from app.services.daily_pipeline import generate_report, sync_daily
from app.services.daily_plan_gate import week_day_context
from app.services.dingtalk_service import push_daily_report
from app.services.environment_service import fetch_environment
from app.services.exercise_catalog_sync import sync_exercise_catalog
from app.services.fit_backfill import run_backfill
from app.services.knowledge_service import search_knowledge
from app.services.local_evening_sync import run_local_evening_sync
from app.services.plan_service import generate_plan12w, latest_weekly_plan, upload_session
from app.services.recovery_service import report_fault
from app.services.report_service import analyze_monthly, generate_monthly, generate_weekly
from app.services.sse_bridge import evaluate_day_for_host
from app.storage.audit_store import prune_audit_jsonl
from app.storage.audit_store import record as audit
from app.storage.standard_store import get_standard

logger = logging.getLogger("hs.scheduler")

_running = True

# crontab 0/7=周日, 1=周一..6=周六；APScheduler 0=周一..6=周日，需显式换算
_CRON_DOW = {
    "0": "sun", "1": "mon", "2": "tue", "3": "wed",
    "4": "thu", "5": "fri", "6": "sat", "7": "sun",
}


def _record_step_fault(session, *, step: str, day: dt.date, exc: BaseException) -> None:
    """将下游步骤失败登记为 generalTech 故障（登记本身异常仅记日志）。"""
    try:
        report_fault(
            session,
            kind=FaultKind.GENERAL_TECH.value,
            impact_scope=f"{step}@{day.isoformat()}",
            fix_measures=f"{type(exc).__name__}: {exc}",
        )
    except Exception as fault_exc:  # noqa: BLE001
        logger.warning("登记故障失败 step=%s day=%s: %s", step, day, fault_exc)


def _run_step(
    session,
    out: dict,
    step: str,
    fn: Callable[[], Any],
    *,
    day: dt.date | None = None,
    record_fault: bool = True,
) -> tuple[bool, Any]:
    """执行单个下游步骤：失败写入 ``out["steps"][step]`` 并可选登记 Fault。"""
    try:
        return True, fn()
    except Exception as e:  # noqa: BLE001
        with contextlib.suppress(Exception):
            session.rollback()
        out["steps"][step] = f"failed: {e}"
        if record_fault and day is not None:
            _record_step_fault(session, step=step, day=day, exc=e)
        return False, None


def _run_isolated_job(
    task_id: str,
    label: str,
    fn: Callable[[dt.date], dict],
    *,
    record_fault: bool = False,
) -> dict:
    """独立定时任务公共包装：统一 ``log_context``、兜底异常捕获与可选 Fault 登记。"""
    target = local_today(get_settings())
    try:
        with log_context(task_id=task_id, date=target):
            return fn(target)
    except Exception as e:  # noqa: BLE001
        with log_context(task_id=task_id, date=target):
            logger.error("%s失败: %s", label, e)
        if record_fault:
            try:
                with session_scope() as session:
                    _record_step_fault(session, step=task_id, day=target, exc=e)
            except Exception:  # noqa: BLE001
                pass
        return {"ok": False, "errors": [f"{type(e).__name__}: {e}"]}


def _sync_daily(session, target, settings, *, refresh=False):
    return sync_daily(session, target, settings, refresh=refresh)


def _get_standard(session, target):
    return get_standard(session, target)


def _record_shadow_audit(session, target: dt.date, settings) -> dict[str, Any]:
    """每日记录 sse_bridge 影子决策审计日志（含旧规则只读对照值）与知识召回统计。"""
    bridge = evaluate_day_for_host(session, target, settings)
    rep_row = session.exec(
        select(DailyReportRow).where(DailyReportRow.date == target)
    ).first()
    legacy_shadow = None
    if rep_row and isinstance(rep_row.payload, dict):
        legacy_shadow = (
            ((rep_row.payload.get("risk") or {}).get("evidence") or {}).get("legacy_shadow")
        )
    cr_codes = [
        str(n).split(" ")[0]
        for n in bridge.concurrent_guardrails
        if str(n).startswith("CR-")
    ]
    kb_hits = search_knowledge(
        settings.knowledge_db_path,
        query="恢复与负荷" if bridge.host_priority.value in ("P1", "P2") else "日常训练",
        tags=("recovery", "nutrition"),
        codes=cr_codes,
        limit=3,
    )
    summary = {
        "purpose": "daily_sse_shadow_audit",
        "host_priority": bridge.host_priority.value,
        "sse_core_priority": bridge.arbitration.highest_priority,
        "legacy_shadow": legacy_shadow,
        "readiness_score": bridge.readiness.score,
        "readiness_zone": bridge.readiness.zone.value,
        "aerobic_acwr_28d": bridge.aerobic_acwr,
        "strength_acwr_28d": bridge.strength_acwr,
        "ln_rmssd": bridge.ln_rmssd,
        "parasympathetic_saturation": bridge.readiness.parasympathetic_saturation,
        "concurrent_guardrails": list(bridge.concurrent_guardrails),
        "acute_redline_triggers": list(bridge.acute_redline_triggers),
        "knowledge_hits_count": len(kb_hits),
    }
    audit(
        session,
        AuditCategory.RISK,
        ref=target.isoformat(),
        detail=summary,
        audit_dir=settings.audit_dir,
    )
    return summary


def _run_downstream(session, target, settings, out: dict, sync) -> None:
    """日报 → LLM 分析 → 当日计划 → 钉钉推送 →（仅显式开启时）上传课程库。"""
    ok, report = _run_step(
        session, out, "report",
        lambda: generate_report(session, target, settings, sync_errors=sync.errors), day=target,
    )
    if ok:
        out["steps"]["report"] = "ok"
        if report is not None and report.risk is not None:
            out["steps"]["risk"] = report.risk.priority.value
            out["steps"]["data_state"] = report.risk.data_state.value

    ok, analysis = _run_step(
        session, out, "analysis", lambda: analyze_daily(session, target, settings), day=target
    )
    if ok:
        out["steps"]["analysis"] = "ok"
        out["analysis_summary"] = analysis.get("summary")

    if getattr(settings, "qweather_ready", False):
        try:
            env = fetch_environment(session, target, settings)
            out["steps"]["environment"] = "ok" if env.available else "unavailable"
        except Exception as exc:  # noqa: BLE001
            session.rollback()
            logger.warning("拉取当日实时天气失败（不阻断后续链路）: %s", exc)
            out["steps"]["environment"] = f"failed: {exc}"

    ok, ts = _run_step(
        session, out, "plan", lambda: build_today_plan(session, target, settings), day=target
    )
    if ok:
        out["steps"]["plan"] = ts.id if ts is not None else "not_generated"

    ok, ding = _run_step(
        session, out, "dingtalk", lambda: push_daily_report(session, target, settings), day=target
    )
    if ok:
        out["steps"]["dingtalk"] = ding

    if getattr(settings, "enable_shadow_audit", False):
        sa_ok, sa_res = _run_step(
            session,
            out,
            "shadow_audit",
            lambda: _record_shadow_audit(session, target, settings),
            day=target,
        )
        if sa_ok and sa_res is not None:
            out["steps"]["shadow_audit"] = (
                f"{sa_res['host_priority']}(kb={sa_res['knowledge_hits_count']})"
            )

    if ts is None:
        return
    if not getattr(settings, "auto_upload_daily_plan", False):
        out["steps"]["upload"] = "awaiting_confirm"
        return

    ok, result = _run_step(
        session, out, "upload",
        lambda: upload_session(session, ts.id, settings, schedule=False), day=target,
    )
    if ok:
        out["steps"]["upload"] = result.status
        out["garmin_workout_id"] = result.garmin_workout_id


def _run_daily_core(session, target, settings, now, *, retry: bool) -> dict:
    """日任务核心：同步 → 睡眠门控 → 满足条件后执行下游。

    ``retry=True`` 时仅当已有日报且（睡眠已完整或已过 ``sleep_deadline_hour``）才跳过；
    否则继续刷新以修复早间占位睡眠。
    """
    out: dict = {"date": target.isoformat(), "steps": {}}
    is_night_shift_prev = (
        bool(week_day_context(session, target)[2]) if hasattr(session, "exec") else False
    )
    eff_deadline = (
        max(settings.sleep_deadline_hour, NIGHT_SHIFT_DEADLINE_HOUR)
        if is_night_shift_prev
        else settings.sleep_deadline_hour
    )
    if retry:
        exists = session.exec(select(DailyReportRow).where(DailyReportRow.date == target)).first()
        if exists is not None:
            sd0 = _get_standard(session, target) or StandardDaily(date=target)
            if sleep_state(sd0) == SLEEP_COMPLETE or now.hour >= eff_deadline:
                out["skipped"] = "report_exists"
                return out

    sync = _sync_daily(session, target, settings, refresh=retry)
    out["steps"]["sync"] = sync.status

    sd = _get_standard(session, target) or StandardDaily(date=target)
    state = sleep_state(sd)
    out["steps"]["sleep"] = state
    if should_defer(
        state,
        now,
        deadline_hour=settings.sleep_deadline_hour,
        is_night_shift_prev=is_night_shift_prev,
    ):
        out["deferred"] = "sleep_ongoing"
        logger.info("睡眠未结束（有入睡、无起床），延后日报/计划/推送：%s", target)
        return out

    _run_downstream(session, target, settings, out, sync)
    return out


def run_daily_job(day: dt.date | None = None, *, now: dt.datetime | None = None) -> dict:
    """日任务（07:30）：同步；若睡眠未结束则延后下游。"""
    settings = get_settings()
    target = day or local_today(settings)
    with log_context(task_id="daily", date=target), session_scope() as session:
        logger.info("日任务开始")
        return _run_daily_core(session, target, settings, now or local_now(settings), retry=False)


def run_sleep_retry_job(*, now: dt.datetime | None = None) -> dict:
    """睡眠补同步（08:30–11:30 每小时 + 12:00 兜底）。"""
    settings = get_settings()
    target = local_today(settings)
    with log_context(task_id="sleep_retry", date=target), session_scope() as session:
        return _run_daily_core(session, target, settings, now or local_now(settings), retry=True)


def run_weekly_job(today: dt.date | None = None) -> dict:
    """周任务（默认周一 00:00）：生成上周周报 + 滚动生成本周与下周计划草稿。"""
    settings = get_settings()
    base_day = today or local_today(settings)
    this_monday = base_day - dt.timedelta(days=base_day.weekday())
    next_monday = this_monday + dt.timedelta(days=7)
    out: dict = {"week_start": this_monday.isoformat(), "steps": {}}

    with log_context(task_id="weekly", date=this_monday), session_scope() as session:
        ok, report = _run_step(
            session,
            out,
            "weekly_review",
            lambda: generate_weekly(session, this_monday - dt.timedelta(days=7), settings),
            day=this_monday,
        )
        if ok:
            out["steps"]["weekly_review"] = report.week_start.isoformat()

        ok, plan12w = _run_step(
            session,
            out,
            "plan12w_roll",
            lambda: generate_plan12w(
                session, settings, start_date=this_monday, roll_from_previous=True
            ),
            day=this_monday,
        )
        if ok:
            out["steps"]["plan12w_roll"] = plan12w.start_date.isoformat()

        def _check_plans() -> None:
            for key, wk in (("weekly_plan", this_monday), ("next_weekly_plan", next_monday)):
                plan = latest_weekly_plan(session, wk)
                val = (
                    f"v{plan.version}"
                    if plan is not None
                    else "awaiting_night_shift_confirmation"
                )
                out["steps"][key] = val

        _run_step(session, out, "weekly_plan", _check_plans, day=this_monday)
    return out


def run_local_evening_sync_job() -> dict:
    """晚间本地 Garmin 刷新（每日 22:50）。"""
    settings = get_settings()

    def _work(_target: dt.date) -> dict:
        with session_scope() as session:
            return run_local_evening_sync(session, settings)

    return _run_isolated_job("local_evening_sync", "晚间本地刷新任务", _work)


def run_fit_backfill_job() -> dict:
    """逐秒心率明细补齐任务（每日 23:30）。"""
    settings = get_settings()
    return _run_isolated_job("fit_backfill", "逐秒心率补齐任务", lambda _t: run_backfill(settings))


def run_exercise_catalog_sync_job() -> dict:
    """每周 Garmin 官方动作库增量同步（写入持久化目录并热刷新缓存）。"""
    rt_dir = get_settings().exercise_catalog_dir

    def _work(_target: dt.date) -> dict:
        res = sync_exercise_catalog(
            exercises_out=rt_dir / "garmin_exercises.json",
            catalog_out=rt_dir / "garmin_exercise_catalog.json",
            images_dir=rt_dir / "images",
            existing_catalog_path=exercise_catalog.BUILTIN_CATALOG_PATH,
        )
        exercise_catalog.reload_cache()
        exercise_muscles.reload_cache()
        logger.info("Garmin 官方动作库周同步完成: %s", res)
        return res

    return _run_isolated_job(
        "exercise_catalog_sync", "Garmin 官方动作库周同步", _work, record_fault=True
    )


def run_storage_maintenance_job() -> dict:
    """每周低峰存储维护：SQLite WAL 截断 + 超期审计 JSONL（>90d）与覆盖原始文件（>30d）清理。"""

    def _work(_target: dt.date) -> dict:
        settings = get_settings()
        wal_res: tuple[int, int, int] | None = None
        if settings.db_path.exists():
            conn = sqlite3.connect(settings.db_path, timeout=30.0)
            try:
                row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                if row is not None:
                    wal_res = (int(row[0]), int(row[1]), int(row[2]))
            finally:
                conn.close()
        audit_removed = prune_audit_jsonl(settings.audit_dir, keep_days=90)
        superseded_removed = prune_superseded(settings.raw_data_dir / "garmin", keep_days=30)
        out = {
            "ok": True,
            "wal_checkpoint": wal_res,
            "audit_removed": audit_removed,
            "superseded_removed": superseded_removed,
        }
        logger.info("存储周维护完成: %s", out)
        return out

    return _run_isolated_job("storage_maintenance", "存储周维护", _work)


def run_monthly_job() -> dict:
    """月任务：上月月报 + 长期目标偏离分析。"""
    settings = get_settings()
    prev_last = local_today(settings).replace(day=1) - dt.timedelta(days=1)
    month = f"{prev_last.year:04d}-{prev_last.month:02d}"
    out: dict = {"month": month, "steps": {}}

    with log_context(task_id="monthly", date=month), session_scope() as session:
        ok, report = _run_step(
            session, out, "monthly",
            lambda: generate_monthly(session, month, settings), record_fault=False,
        )
        if not ok:
            return out
        out["steps"]["monthly"] = report.month
        ok, _ = _run_step(
            session, out, "long_term_analysis",
            lambda: analyze_monthly(session, month, settings), record_fault=False,
        )
        if ok:
            out["steps"]["long_term_analysis"] = "ok"
    return out


def _crontab_trigger(expr: str, timezone: str) -> CronTrigger:
    """按 crontab 标准构造触发器，换算 ``day_of_week`` 并拒绝不支持的区间/步长写法。"""
    fields = expr.split()
    if len(fields) != 5:
        raise ValueError(f"crontab 需要 5 段（分 时 日 月 周），实际 {len(fields)} 段: {expr!r}")
    minute, hour, dom, month, dow = fields
    if dow != "*":
        names: list[str] = []
        for item in dow.split(","):
            key = item.strip()
            if key not in _CRON_DOW:
                raise ValueError(
                    f"不支持的 day_of_week 写法: {key!r}（仅支持 *、0-7 与逗号分隔，如 '1,3'）"
                )
            names.append(_CRON_DOW[key])
        dow = ",".join(names)
    return CronTrigger(
        minute=minute, hour=hour, day=dom, month=month, day_of_week=dow, timezone=timezone
    )


def build_scheduler() -> BackgroundScheduler:
    settings = get_settings()
    sched = BackgroundScheduler(timezone=settings.sched_tz)
    jobs = (
        ("daily", run_daily_job, settings.daily_job_cron),
        ("weekly", run_weekly_job, settings.weekly_job_cron),
        ("monthly", run_monthly_job, settings.monthly_job_cron),
        ("sleep_retry", run_sleep_retry_job, settings.sleep_retry_cron),
        ("sleep_deadline", run_sleep_retry_job, settings.sleep_deadline_cron),
        ("sleep_night_retry", run_sleep_retry_job, settings.sleep_night_retry_cron),
        ("sleep_night_deadline", run_sleep_retry_job, settings.sleep_night_deadline_cron),
        ("local_evening_sync", run_local_evening_sync_job, settings.local_evening_sync_cron),
        ("fit_backfill", run_fit_backfill_job, settings.fit_backfill_cron),
        (
            "exercise_catalog_sync",
            run_exercise_catalog_sync_job,
            settings.exercise_catalog_sync_cron,
        ),
        (
            "storage_maintenance",
            run_storage_maintenance_job,
            settings.storage_maintenance_cron,
        ),
    )
    for job_id, fn, cron in jobs:
        sched.add_job(
            fn, _crontab_trigger(cron, settings.sched_tz), id=job_id, replace_existing=True
        )
    return sched


def _stop(_signum: int, _frame: object) -> None:
    global _running
    _running = False
    logger.info("收到停止信号，准备退出")


def main() -> None:
    settings = get_settings()
    settings.ensure_dirs()
    init_db()
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    sched = build_scheduler()
    sched.start()
    logger.info(
        "调度器启动 tz=%s daily=%s weekly=%s monthly=%s",
        settings.sched_tz,
        settings.daily_job_cron,
        settings.weekly_job_cron,
        settings.monthly_job_cron,
    )
    try:
        while _running:
            time.sleep(5)
    finally:
        sched.shutdown(wait=True)
        logger.info("调度器已退出")


if __name__ == "__main__":
    main()
