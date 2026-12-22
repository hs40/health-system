"""计划服务共享辅助：策略关联、周/12周计划与课程/调课单持久化、训练连续天数计算。"""

from __future__ import annotations

import datetime as dt

from sqlmodel import Session, select

from app.config import Settings
from app.db.models import (
    DailyPlanProposalRow,
    DailyReportRow,
    Plan12WeekRow,
    TrainingSessionRow,
    WeeklyPlanRow,
)
from app.domain.dates import local_now
from app.domain.prescription import complete_steps
from app.schemas.api import Plan12Week, PlanEvaluation, WeeklyPlan
from app.schemas.domain import DailyReport, TrainingSession
from app.schemas.enums import SessionStatus
from app.services.report_link import build_strategy_link


def strategy_link(session: Session, settings: Settings, start: dt.date, end: dt.date) -> dict:
    return build_strategy_link(
        session,
        report_generated_at=local_now(settings).replace(tzinfo=None),
        data_range=(start, end),
        rule_version=settings.risk_rule_version,
        model_version=getattr(settings, "llm_model_daily", "") or "",
        strategy_type=settings.strategy_type,
    )


def training_streak_days(loads_by_date: dict[dt.date, float], day: dt.date) -> int:
    """统计 day 之前连续训练天数（日负荷 > 10.0，上限 14 天）。"""
    streak = 0
    for k in range(1, 15):
        if loads_by_date.get(day - dt.timedelta(days=k), 0.0) > 10.0:
            streak += 1
        else:
            break
    return streak


def plan_payload(plan: WeeklyPlan) -> dict:
    return {
        "week_start": plan.week_start.isoformat(),
        "days": [
            {
                "date": d.date.isoformat(), "weekday": d.weekday,
                "is_night_shift": d.is_night_shift,
                "session": d.session.model_dump(mode="json") if d.session else None,
                "original_session": (
                    d.original_session.model_dump(mode="json") if d.original_session else None
                ),
                "note": d.note,
            }
            for d in plan.days
        ],
        "status": plan.status, "version": plan.version, "strategy": plan.strategy,
        "evaluation": (
            plan.evaluation.model_dump(mode="json")
            if isinstance(plan.evaluation, PlanEvaluation) else plan.evaluation
        ),
    }


def latest_weekly_plan(
    session: Session, week_start: dt.date, *, confirmed_only: bool = False
) -> WeeklyPlan | None:
    stmt = select(WeeklyPlanRow).where(WeeklyPlanRow.week_start == week_start)
    if confirmed_only:
        stmt = stmt.where(WeeklyPlanRow.status == "confirmed")
    row = session.exec(stmt.order_by(WeeklyPlanRow.version.desc())).first()  # type: ignore[attr-defined]
    return WeeklyPlan(**row.payload) if row else None


def save_weekly_version(
    session: Session, plan: WeeklyPlan, status: str, *, commit: bool = True
) -> WeeklyPlan:
    prev = session.exec(
        select(WeeklyPlanRow)
        .where(WeeklyPlanRow.week_start == plan.week_start)
        .order_by(WeeklyPlanRow.version.desc())  # type: ignore[attr-defined]
    ).first()
    plan.status, plan.version = status, (prev.version + 1) if prev is not None else 1
    session.add(
        WeeklyPlanRow(
            week_start=plan.week_start, payload=plan_payload(plan),
            status=status, version=plan.version,
        )
    )
    if commit:
        session.commit()
    return plan


def latest_plan12w(session: Session) -> Plan12Week | None:
    row = session.exec(
        select(Plan12WeekRow).order_by(  # type: ignore[attr-defined]
            Plan12WeekRow.start_date.desc(), Plan12WeekRow.version.desc()
        )
    ).first()
    return Plan12Week(**row.payload) if row else None


def save_plan12w_version(session: Session, plan: Plan12Week) -> Plan12Week:
    prev = session.exec(
        select(Plan12WeekRow)
        .where(Plan12WeekRow.start_date == plan.start_date)
        .order_by(Plan12WeekRow.version.desc())  # type: ignore[attr-defined]
    ).first()
    session.add(
        Plan12WeekRow(
            start_date=plan.start_date, payload=plan.model_dump(mode="json"),
            version=(prev.version + 1) if prev is not None else 1,
        )
    )
    session.commit()
    return plan


def upsert_session_row(session: Session, ts: TrainingSession) -> None:
    payload = ts.model_dump(mode="json")
    if (existing := session.get(TrainingSessionRow, ts.id)) is None:
        session.add(
            TrainingSessionRow(
                id=ts.id, date=ts.date, sport=ts.sport.value,
                name=ts.name, payload=payload, status=ts.status.value,
            )
        )
    else:
        existing.sport, existing.name = ts.sport.value, ts.name
        existing.payload, existing.status = payload, ts.status.value
        session.add(existing)
    session.commit()


def confirm_and_save_session(
    session: Session, ts: TrainingSession, day: dt.date, *, upload_allowed: bool = True
) -> TrainingSession:
    ready = complete_steps(
        ts.model_copy(update={
            "id": f"session-{day.isoformat()}", "date": day,
            "status": SessionStatus.CONFIRMED, "upload_allowed": upload_allowed,
        })
    )
    upsert_session_row(session, ready)
    return ready


def save_daily_report_mutation(
    session: Session, row: DailyReportRow, report: DailyReport
) -> None:
    report.version += 1
    row.payload, row.version = report.model_dump(mode="json"), report.version
    session.add(row)
    session.commit()


def latest_active_proposal(session: Session, day: dt.date) -> DailyPlanProposalRow | None:
    return session.exec(
        select(DailyPlanProposalRow)
        .where(DailyPlanProposalRow.date == day, DailyPlanProposalRow.status != "superseded")
        .order_by(DailyPlanProposalRow.created_at.desc())  # type: ignore[attr-defined]
    ).first()
