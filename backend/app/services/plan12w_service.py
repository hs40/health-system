"""计划服务 · 12+1 周真实滚动周期与蓝图动态确定性排课引擎（v4.5）。"""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import replace

from sqlmodel import Session

from app.config import Settings
from app.domain.dates import local_today
from app.domain.dates import week_start as _monday_of
from app.domain.plan12w_templates import (
    WeekSchedulingSignals,
    WeekTemplateResult,
    build_macro_weeks,
    build_week_days_with_outcome,
)
from app.domain.plan_rules import check_plan, has_hard_block
from app.domain.season_policy import build_season_policy
from app.domain.training_profile import TrainingProfile
from app.schemas.api import Plan12Week, WeeklyPlan
from app.schemas.enums import AuditCategory
from app.services.benchmark_service import list_benchmarks
from app.services.plan12w_signals import collect_scheduling_signals
from app.services.plan_context import (
    latest_plan12w,
    latest_weekly_plan,
    save_plan12w_version,
    save_weekly_version,
    strategy_link,
)
from app.storage.audit_store import record as audit
from app.storage.config_store import effective_training_profile

logger = logging.getLogger("hs.services.plan12w")
PLAN12W_WEEKS = 13


def latest_confirmed_weekly_plan(session: Session, week_start: dt.date) -> WeeklyPlan | None:
    return latest_weekly_plan(session, week_start, confirmed_only=True)


def is_week_schedule_declared(
    week_start: dt.date, night_shift_days: set[dt.date], no_night_shift_weeks: set[dt.date],
    confirmed_schedule_weeks: set[dt.date] | None = None,
) -> bool:
    """判断该周夜班排班是否已明确（若传入 confirmed 集合，还须已锁定）。"""
    week_end = week_start + dt.timedelta(days=6)
    has_choice = week_start in no_night_shift_weeks or any(
        week_start <= d <= week_end for d in night_shift_days
    )
    if not has_choice:
        return False
    return week_start in confirmed_schedule_weeks if confirmed_schedule_weeks is not None else True


def build_and_save_week_draft(
    session: Session, *, week_start: dt.date, phase: str, week_index: int, load_factor: float,
    night_shift_days: set[dt.date], no_night_shift_weeks: set[dt.date],
    signals: WeekSchedulingSignals, sessions_target: int, profile: TrainingProfile,
    strategy: dict, season_weights: dict[str, float] | None = None,
    confirmed_schedule_weeks: set[dt.date] | None = None, force_overwrite_confirmed: bool = False,
) -> tuple[WeeklyPlan | None, WeekTemplateResult | None, str]:
    """W1 / W2 / W3 与单周共用的统一排课落库入口。"""
    if not force_overwrite_confirmed and latest_confirmed_weekly_plan(session, week_start):
        return None, None, "skipped_confirmed"
    if not is_week_schedule_declared(
        week_start, night_shift_days, no_night_shift_weeks,
        confirmed_schedule_weeks=confirmed_schedule_weeks,
    ):
        return None, None, "skipped_night_shift_undeclared"

    week_end = week_start + dt.timedelta(days=6)
    outcome = build_week_days_with_outcome(
        week_start, phase=phase,
        night_shift_days={d.isoformat() for d in night_shift_days if week_start <= d <= week_end},
        sessions_target=sessions_target, profile=profile, week_index=week_index,
        load_factor=load_factor, signals=signals,
    )
    if has_hard_block(check_plan(outcome.days, goal_weights=season_weights)):
        return None, outcome, "blocked_hard_conflict"
    draft = WeeklyPlan(week_start=week_start, days=outcome.days, status="draft", strategy=strategy)
    return save_weekly_version(session, draft, "draft", commit=False), outcome, "generated"


def _merge_future(
    prev_items: set[dt.date], incoming: list[dt.date] | None, cutoff: dt.date,
    *, as_monday: bool = False,
) -> set[dt.date]:
    if incoming is None:
        return set(prev_items)
    norm = {_monday_of(x) for x in incoming} if as_monday else set(incoming)
    return {x for x in prev_items if x < cutoff} | norm


def _merge_schedule_declarations(
    prev: Plan12Week | None, today_monday: dt.date,
    night_shift_days: list[dt.date] | None, no_night_shift_weeks: list[dt.date] | None,
    confirmed_schedule_weeks: list[dt.date] | None = None,
) -> tuple[set[dt.date], set[dt.date], set[dt.date]]:
    prev_nights = set(prev.night_shift_days) if prev else set()
    prev_no = {_monday_of(w) for w in (prev.no_night_shift_weeks if prev else [])}
    prev_conf = {_monday_of(w) for w in (prev.confirmed_schedule_weeks if prev else [])}
    merged_nights = _merge_future(prev_nights, night_shift_days, today_monday)
    merged_no = _merge_future(prev_no, no_night_shift_weeks, today_monday, as_monday=True)
    for d in merged_nights:
        merged_no.discard(_monday_of(d))
    merged_conf = _merge_future(prev_conf, confirmed_schedule_weeks, today_monday, as_monday=True)
    merged_conf &= merged_no | {_monday_of(d) for d in merged_nights}
    return merged_nights, merged_no, merged_conf


def _prepend_note(week: dict, msg: str, *, dedup: bool = True) -> None:
    old = str(week.get("adaptation_note") or "").strip()
    if not (dedup and msg in old):
        week["adaptation_note"] = f"{msg}；{old}" if old else msg


def update_plan12w_schedule(
    session: Session, settings: Settings, *, anchor_date: dt.date | None = None,
    night_shift_days: list[dt.date] | None = None,
    no_night_shift_weeks: list[dt.date] | None = None,
    confirmed_schedule_weeks: list[dt.date] | None = None,
) -> Plan12Week:
    """静默保存夜班排班勾选与锁定状态，不触发重排课表、不动已确认周计划。"""
    anchor_monday = _monday_of(anchor_date or local_today(settings))
    prev = latest_plan12w(session) or generate_plan12w(
        session, settings, start_date=anchor_monday, night_shift_days=[],
        no_night_shift_weeks=[], confirmed_schedule_weeks=[], roll_from_previous=False,
    )
    night_set, no_night_weeks, confirmed_weeks = _merge_schedule_declarations(
        prev, anchor_monday, night_shift_days, no_night_shift_weeks, confirmed_schedule_weeks
    )
    updated = prev.model_copy(update={
        "night_shift_days": sorted(night_set),
        "no_night_shift_weeks": sorted(no_night_weeks),
        "confirmed_schedule_weeks": sorted(confirmed_weeks),
    })
    save_plan12w_version(session, updated)
    audit(
        session, AuditCategory.PLAN_VERSION, ref=f"plan12w:{prev.start_date.isoformat()}",
        detail={
            "op": "update_schedule", "anchor_monday": anchor_monday.isoformat(),
            "night_shift_days": sorted(d.isoformat() for d in night_set),
            "no_night_shift_weeks": sorted(w.isoformat() for w in no_night_weeks),
            "confirmed_schedule_weeks": sorted(w.isoformat() for w in confirmed_weeks),
        },
        audit_dir=settings.audit_dir,
    )
    return updated


def generate_plan12w(
    session: Session, settings: Settings, *, start_date: dt.date | None = None,
    goal_weights: dict[str, float] | None = None, night_shift_days: list[dt.date] | None = None,
    no_night_shift_weeks: list[dt.date] | None = None,
    confirmed_schedule_weeks: list[dt.date] | None = None,
    force_new_cycle: bool = False, roll_from_previous: bool = True, use_llm: bool = False,
) -> Plan12Week:
    """真实 13 周周期滚动 + 共用蓝图排课引擎 + 夜班门禁 + 保护已确认周。"""
    del use_llm
    anchor_monday, prev = _monday_of(start_date or local_today(settings)), latest_plan12w(session)
    cycle_end_max = prev.start_date + dt.timedelta(days=7 * (PLAN12W_WEEKS - 1)) if prev else None
    can_roll = (
        roll_from_previous and not force_new_cycle and prev is not None
        and cycle_end_max is not None and prev.start_date <= anchor_monday <= cycle_end_max
    )
    cycle_start = prev.start_date if can_roll else anchor_monday  # type: ignore[union-attr]
    cur_idx = max(0, min(PLAN12W_WEEKS - 1, (anchor_monday - cycle_start).days // 7))
    night_set, no_night_weeks, confirmed_weeks = _merge_schedule_declarations(
        prev, anchor_monday, night_shift_days, no_night_shift_weeks, confirmed_schedule_weeks
    )

    today = local_today(settings)
    as_of = (
        start_date if start_date is not None and start_date < today - dt.timedelta(days=7)
        else min(today, anchor_monday + dt.timedelta(days=6))
    )
    profile = effective_training_profile(session, settings)
    snapshot, signals, sessions_target, freq_reason = collect_scheduling_signals(
        session, settings, as_of, profile
    )
    policy = build_season_policy(anchor_monday)
    weights, priorities = goal_weights or dict(policy.goal_weights), list(policy.long_term_priority)
    weeks = build_macro_weeks(
        cycle_start, sessions_per_week=sessions_target,
        night_shift_days={d.isoformat() for d in night_set}, adherence_note="",
    )
    if rec_tests := (list_benchmarks(session, settings=settings).get("recommended_tests") or []):
        tag = f"自动基准补测建议：{'、'.join(t['name'] for t in rec_tests[:2])}"
        for w in weeks:
            if w.get("evaluation_due") or w["week_index"] == cur_idx + 1:
                base_note = str(w.get("adaptation_note") or "").strip()
                w["adaptation_note"] = f"{base_note}；{tag}" if base_note else tag

    strat = strategy_link(
        session, settings, cycle_start, cycle_start + dt.timedelta(days=7 * PLAN12W_WEEKS - 1)
    )
    chronic_only = replace(
        signals, acwr=None, tsb=None, monotony_7d=None, rest_days_streak=0,
        chronic_recovery_poor=False, chronic_recovery_note="",
    )
    acute_applied = False
    for idx in (i for i in (cur_idx, cur_idx + 1) if i < len(weeks)):
        wk = weeks[idx]
        ws = dt.date.fromisoformat(wk["week_start"])
        _, outcome, status_tag = build_and_save_week_draft(
            session, week_start=ws, phase=wk["phase"], week_index=int(wk["week_index"]),
            load_factor=float(wk["target_load_factor"]), night_shift_days=night_set,
            no_night_shift_weeks=no_night_weeks, confirmed_schedule_weeks=confirmed_weeks,
            signals=chronic_only if acute_applied else signals, sessions_target=sessions_target,
            profile=profile, strategy=strat, season_weights=wk.get("season_weights"),
        )
        if status_tag == "generated" and outcome is not None:
            acute_applied = True
            wk["phase"] = outcome.effective_phase
            wk["target_load_factor"] = outcome.effective_load_factor
            sports = [
                getattr(d.session.sport, "value", str(d.session.sport))
                for d in outcome.days if d.session is not None
            ]
            wk["running_sessions"] = sum(1 for s in sports if s in ("running", "indoorCardio"))
            wk["strength_sessions"] = sum(1 for s in sports if s == "strength")
            wk["mobility_sessions"] = sum(1 for s in sports if s == "mobility")
            if outcome.cr_advisories:
                wk["cr_advisories"] = list(outcome.cr_advisories)
            if outcome.weekly_pattern_sets:
                wk["weekly_pattern_sets"] = dict(outcome.weekly_pattern_sets)
            if outcome.adaptation_reasons:
                _prepend_note(wk, "；".join(outcome.adaptation_reasons), dedup=False)
        elif status_tag == "skipped_confirmed":
            _prepend_note(wk, "已保存为最终计划（滚动未覆盖）")
        elif status_tag == "skipped_night_shift_undeclared":
            has_choice = is_week_schedule_declared(
                ws, night_set, no_night_weeks, confirmed_schedule_weeks=None
            )
            _prepend_note(
                wk,
                "已勾选夜班排班，请点击「确定」锁定后生成日课表"
                if has_choice else "待勾选该周夜班排班（或本周无夜班）并点击「确定」后生成日课表",
            )

    plan = Plan12Week(
        start_date=cycle_start, weeks=weeks, goal_weights=weights, goal_priorities=priorities,
        capability_ref=snapshot.id,
        roll_summary=(
            f"当前推进至 W{cur_idx + 1}/{PLAN12W_WEEKS}"
            f"（{policy.season}季权重 · 每周 {sessions_target} 练 · {freq_reason}）"
        ),
        night_shift_days=sorted(night_set), no_night_shift_weeks=sorted(no_night_weeks),
        confirmed_schedule_weeks=sorted(confirmed_weeks), strategy=strat,
    )
    save_plan12w_version(session, plan)
    audit(
        session, AuditCategory.PLAN_VERSION, ref=f"plan12w:{cycle_start.isoformat()}",
        detail={
            "op": "generate_deterministic", "cycle_start": cycle_start.isoformat(),
            "current_week_index": cur_idx + 1, "weeks": PLAN12W_WEEKS,
            "sessions_target": sessions_target, "goal_weights": weights,
            "goal_priorities": priorities, "capability_ref": snapshot.id,
            "night_shift_days": sorted(d.isoformat() for d in night_set),
            "no_night_shift_weeks": sorted(w.isoformat() for w in no_night_weeks),
            "confirmed_schedule_weeks": sorted(w.isoformat() for w in confirmed_weeks),
            "seasons": [w["season"] for w in weeks],
        },
        audit_dir=settings.audit_dir,
    )
    return plan


__all__ = [
    "PLAN12W_WEEKS", "build_and_save_week_draft", "collect_scheduling_signals",
    "generate_plan12w", "is_week_schedule_declared", "latest_confirmed_weekly_plan",
    "latest_plan12w", "update_plan12w_schedule",
]
