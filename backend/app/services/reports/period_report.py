"""周报 + 月报 + 共享区间聚合与策略关联管道。"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass
from typing import Any

from sqlmodel import Session, select

from app.adapters.llm import DEFAULT_SCOPE, LlmAdapter
from app.config import Settings
from app.db.models import (
    DailyReportRow,
    MonthlyReportRow,
    Plan12WeekRow,
    RiskAssessmentRow,
    TrainingSessionRow,
    WeeklyPlanRow,
)
from app.domain.adjustment import DayJudgment, build_week_execution
from app.domain.algo_version import algo_versions
from app.domain.dates import local_now
from app.errors import AppError
from app.schemas.api import MonthlyReport, WeeklyReport
from app.schemas.domain import StandardDaily
from app.schemas.enums import AuditCategory, ErrorCode
from app.services.report_link import build_strategy_link, strategy_changes_in_window
from app.services.reports.goal_progress import load_goal_progress
from app.services.reports.lifestyle_context import load_weekly_lifestyle
from app.services.reports.report_store import _persist_monthly, _persist_weekly
from app.storage.audit_store import record as audit
from app.storage.config_store import effective_llm_config
from app.storage.derived_store import load_range
from app.storage.standard_store import load_standard_range

MONTHLY_SYSTEM = (
    "你是一名长期训练规划审阅助手。依据给定月份的聚合指标与依从性，"
    "评估阶段目标是否偏离，并给出纠正建议（调整目标/节奏/恢复优先级）。"
    "不给出医学诊断。输出必须是 JSON 对象。"
)
_MONTHLY_DELTA_KEYS = (
    "steps_total", "resting_heart_rate_avg", "hrv_avg", "sleep_avg_sec", "weight_avg_kg"
)


def _avg(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 2) if values else None


def _aggregate(dailies: list[StandardDaily]) -> dict[str, Any]:
    def vals(attr: str) -> list[float]:
        return [float(v) for d in dailies if (v := getattr(d, attr, None)) is not None]

    sleep, steps, cals = vals("sleep_duration_sec"), vals("steps"), vals("active_calories")
    return {
        "days": len(dailies), "resting_heart_rate_avg": _avg(vals("resting_heart_rate")),
        "hrv_avg": _avg(vals("hrv_last_night_avg")), "sleep_avg_sec": _avg(sleep),
        "sleep_avg_hours": round(sum(sleep) / len(sleep) / 3600, 1) if sleep else None,
        "steps_total": int(sum(steps)) if steps else None,
        "active_calories_total": int(sum(cals)) if cals else None,
        "weight_avg_kg": _avg(vals("weight_kg")),
    }


def _delta(cur: dict, prev: dict, key: str) -> float | None:
    a, b = cur.get(key), prev.get(key)
    return round(float(a) - float(b), 2) if a is not None and b is not None else None


def _deltas(cur: dict, prev: dict, keys: tuple[str, ...]) -> dict[str, float | None]:
    return {k: _delta(cur, prev, k) for k in keys}


def _sum_by_sport(loads) -> dict[str, float]:
    out: dict[str, float] = {}
    for x in loads:
        for s, v in x.by_sport.items():
            out[s] = round(out.get(s, 0.0) + v, 1)
    return out


def _priority_counts(priorities: list[str]) -> dict[str, int | None]:
    return {
        "rest_days": priorities.count("P1") if priorities else None,
        "reduce_days": priorities.count("P2") if priorities else None,
        "progress_days": priorities.count("P3") if priorities else None,
        "maintain_days": priorities.count("P4") if priorities else None,
        "assessed_days": len(priorities),
    }


@dataclass(slots=True)
class _PeriodSnapshot:
    cur: dict[str, Any]
    prev: dict[str, Any]
    loads: list
    total_load: float
    by_sport: dict[str, float]
    priorities: list[str]
    data_states: list[str]
    strategy: dict
    strategy_changes: list[dict]


def _collect_period(
    session: Session, start: dt.date, end: dt.date,
    prev_start: dt.date, prev_end: dt.date, settings: Settings,
) -> _PeriodSnapshot:
    cur = _aggregate(load_standard_range(session, start, end))
    prev = _aggregate(load_standard_range(session, prev_start, prev_end))
    loads = load_range(session, start, end)
    risk_rows = session.exec(
        select(RiskAssessmentRow).where(
            RiskAssessmentRow.date >= start, RiskAssessmentRow.date <= end
        )
    ).all()
    strategy = build_strategy_link(
        session,
        report_generated_at=local_now(settings).replace(tzinfo=None),
        data_range=(start, end),
        rule_version=settings.risk_rule_version,
        model_version=getattr(settings, "llm_model_reasoning", "") or "",
        strategy_type=settings.strategy_type,
    )
    changes = strategy_changes_in_window(
        session, start=start, end=end, strategy_type=settings.strategy_type
    )
    return _PeriodSnapshot(
        cur=cur, prev=prev, loads=loads, total_load=round(sum(x.combined for x in loads), 1),
        by_sport=_sum_by_sport(loads), priorities=[r.priority for r in risk_rows],
        data_states=[r.data_state for r in risk_rows], strategy=strategy, strategy_changes=changes,
    )


def _week_execution_from_dailies(session: Session, week_start: dt.date, week_end: dt.date) -> dict:
    judgments, missing = [], []
    for offset in range((week_end - week_start).days + 1):
        day = week_start + dt.timedelta(days=offset)
        row = session.exec(
            select(DailyReportRow).where(DailyReportRow.date == day + dt.timedelta(days=1))
        ).first()
        comp = (row.payload or {}).get("yesterday_completion") if row else None
        if comp is not None:
            judgments.append(DayJudgment.from_dict(comp))
        elif row is None:
            missing.append(day.isoformat())
    return {**build_week_execution(judgments), "missing_days": missing}


def generate_weekly(session: Session, week_start: dt.date, settings: Settings) -> WeeklyReport:
    """生成周报：计划 vs 执行、负荷、恢复、五项长期目标进展（week_start 必须是周一）。"""
    if week_start.weekday() != 0:
        raise AppError(ErrorCode.VALIDATION, "week_start 必须是周一（D17）")
    week_end = week_start + dt.timedelta(days=6)
    snap = _collect_period(
        session, week_start, week_end,
        week_start - dt.timedelta(days=7), week_start - dt.timedelta(days=1), settings,
    )
    plan_row = session.exec(
        select(WeeklyPlanRow)
        .where(WeeklyPlanRow.week_start == week_start)
        .order_by(WeeklyPlanRow.version.desc())  # type: ignore[attr-defined]
    ).first()
    planned_days = (plan_row.payload or {}).get("days", []) if plan_row else []
    night_shifts = [d["date"] for d in planned_days if d.get("is_night_shift")]
    planned_nights = {dt.date.fromisoformat(ds) for ds in night_shifts if isinstance(ds, str)}
    lifestyle = load_weekly_lifestyle(
        session, week_start, week_end, settings, planned_night_shifts=planned_nights
    )
    session_rows = session.exec(
        select(TrainingSessionRow).where(
            TrainingSessionRow.date >= week_start, TrainingSessionRow.date <= week_end
        )
    ).all()
    by_status: dict[str, int] = {}
    for r in session_rows:
        by_status[r.status] = by_status.get(r.status, 0) + 1

    report = WeeklyReport(
        week_start=week_start,
        review={
            "days_with_data": snap.cur["days"], "priorities": snap.priorities,
            "data_states": snap.data_states, **_priority_counts(snap.priorities),
        },
        plan_vs_actual={
            "planned_sessions": sum(1 for d in planned_days if d.get("session")),
            "created_sessions": len(session_rows),
            "uploaded_sessions": by_status.get("uploaded", 0),
            "confirmed_sessions": by_status.get("confirmed", 0),
            "status_breakdown": by_status,
            "night_shift_days": sorted(
                set(night_shifts) | set(lifestyle.get("night_shift_dates") or [])
            ),
        },
        execution=_week_execution_from_dailies(session, week_start, week_end),
        load={
            "total_combined": snap.total_load, "by_sport": snap.by_sport,
            "days_with_load": len(snap.loads),
        },
        recovery={
            "resting_heart_rate_avg": snap.cur["resting_heart_rate_avg"],
            "hrv_avg": snap.cur["hrv_avg"], "sleep_avg_hours": snap.cur["sleep_avg_hours"],
            "delta_vs_prev_week": _deltas(
                snap.cur, snap.prev, ("resting_heart_rate_avg", "hrv_avg", "sleep_avg_sec")
            ),
        },
        goal_progress={
            "steps_total": snap.cur["steps_total"],
            "active_calories_total": snap.cur["active_calories_total"],
            "steps_delta_vs_prev_week": _delta(snap.cur, snap.prev, "steps_total"),
            "goals": load_goal_progress(session, week_start, week_end),
        },
        lifestyle=lifestyle, deviation_reason=None, algo_versions=algo_versions(),
        strategy=snap.strategy, strategy_changes=snap.strategy_changes,
    )
    _persist_weekly(session, report, settings)
    return report


def _month_bounds(month: str) -> tuple[dt.date, dt.date]:
    try:
        year, mon = (int(x) for x in month.split("-"))
        start = dt.date(year, mon, 1)
    except (ValueError, TypeError) as e:  # pragma: no cover
        raise AppError(ErrorCode.VALIDATION, f"month 格式应为 YYYY-MM: {month}") from e
    nxt = dt.date(year + 1, 1, 1) if mon == 12 else dt.date(year, mon + 1, 1)
    return start, nxt - dt.timedelta(days=1)


def _prev_month(month: str) -> str:
    prev_last = _month_bounds(month)[0] - dt.timedelta(days=1)
    return f"{prev_last.year:04d}-{prev_last.month:02d}"


def _adherence(session: Session, start: dt.date, end: dt.date) -> dict:
    plan_rows = session.exec(
        select(WeeklyPlanRow).where(
            WeeklyPlanRow.week_start >= start - dt.timedelta(days=6),
            WeeklyPlanRow.week_start <= end,
        )
    ).all()
    latest: dict[dt.date, WeeklyPlanRow] = {}
    for r in plan_rows:
        if r.week_start not in latest or r.version > latest[r.week_start].version:
            latest[r.week_start] = r
    planned = sum(
        1 for r in latest.values() for d in (r.payload or {}).get("days", []) if d.get("session")
    )
    rows = session.exec(
        select(TrainingSessionRow).where(
            TrainingSessionRow.date >= start, TrainingSessionRow.date <= end
        )
    ).all()
    done = sum(1 for r in rows if r.status in {"confirmed", "uploaded", "completed"})
    return {
        "planned_sessions": planned, "created_sessions": len(rows), "completed_sessions": done,
        "adherence_rate": round(done / planned, 3) if planned else None,
        "weeks_covered": len(latest),
    }


def generate_monthly(session: Session, month: str, settings: Settings) -> MonthlyReport:
    """生成月报：训练 / 恢复 / 依从性 / 五项长期目标进展。"""
    start, end = _month_bounds(month)
    p_start, p_end = _month_bounds(_prev_month(month))
    snap = _collect_period(session, start, end, p_start, p_end, settings)
    adherence = _adherence(session, start, end)
    report = MonthlyReport(
        month=month,
        review={
            "days_with_data": snap.cur["days"], "load_total": snap.total_load,
            "load_by_sport": snap.by_sport, "priorities": snap.priorities,
            "data_states": snap.data_states, **_priority_counts(snap.priorities),
        },
        adherence=adherence["adherence_rate"],
        goal_progress={
            "adherence": adherence, "steps_total": snap.cur["steps_total"],
            "active_calories_total": snap.cur["active_calories_total"],
            "weight_avg_kg": snap.cur["weight_avg_kg"],
            "delta_vs_prev_month": _deltas(snap.cur, snap.prev, _MONTHLY_DELTA_KEYS),
            "goals": load_goal_progress(session, start, end, prev_start=p_start),
        },
        long_term_adjustment=None, algo_versions=algo_versions(),
        strategy=snap.strategy, strategy_changes=snap.strategy_changes,
    )
    _persist_monthly(session, report, settings)
    return report


def analyze_monthly(
    session: Session, month: str, settings: Settings, *, model: str | None = None
) -> MonthlyReport:
    """长期目标偏离分析与纠正建议，写回 long_term_adjustment。"""
    row = session.exec(select(MonthlyReportRow).where(MonthlyReportRow.month == month)).first()
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, f"月报不存在，无法分析: {month}")
    report = MonthlyReport(**row.payload)
    plan_row = session.exec(
        select(Plan12WeekRow).order_by(Plan12WeekRow.start_date.desc())  # type: ignore[attr-defined]
    ).first()
    rep_json = json.dumps(report.model_dump(mode="json"), ensure_ascii=False)
    plan_json = json.dumps(plan_row.payload if plan_row else None, ensure_ascii=False)
    ask = (
        f"月报聚合指标（JSON）：{rep_json}\n"
        f"当前 12 周计划（JSON）：{plan_json}\n"
        "请输出 JSON，字段：deviation(string，目标偏离判断)、"
        "corrections(string[]，纠正建议)、adjustment(string，整体长期调整结论)。"
    )
    data = LlmAdapter(settings, runtime=effective_llm_config(session, settings)).chat_json(
        [{"role": "system", "content": MONTHLY_SYSTEM}, {"role": "user", "content": ask}],
        model=model, required_keys=("deviation", "corrections", "adjustment"),
    )
    report.long_term_adjustment = str(data.get("adjustment") or "")
    row.payload = report.model_dump(mode="json")
    session.add(row)
    session.commit()
    audit(
        session, AuditCategory.MODEL_CHANGE, ref=f"monthly:{month}",
        detail={
            "purpose": "monthly_long_term_analysis", "scope": DEFAULT_SCOPE,
            "model": model or settings.llm_model_reasoning, "result": "ok", "output": data,
        },
        audit_dir=settings.audit_dir,
    )
    return report
