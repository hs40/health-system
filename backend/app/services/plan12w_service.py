"""计划服务 · 12+1 周真实滚动周期与蓝图动态确定性排课引擎（v4.5）。

设计要点：
1. **真实 13 周周期推进 + 防覆盖**：延续进行中的 13 周周期起点与真实周次（W1→W13），
   已确认（``confirmed``）的周课表在滚动时绝不被草稿覆盖；
2. **夜班排班门禁**：仅当某周已勾选夜班日或明确标记「本周无夜班」时才生成该周精细日课表；
   W1 / W2 / W3 严格共用同一套排课引擎（``build_and_save_week_draft``）；
3. **蓝图全信号动态排课**：真实消费近期实际跑量/频次、室外有氧效率 EF 与解耦率 Pa:HR、
   17 肌群周均硬组数（短板 +1 组）、复合动作 e1RM（按目标 %1RM 吸附 8 档哑铃）、
   单杠 4 阶基准、ACWR/TSB 疲劳降载及近 14 天 HRV/RHR/睡眠慢性恢复趋势；
4. **不做整周天气连坐**：周计划始终排正常跑步课型，天气转室内统一由每日计划按当天实况处理。
"""

from __future__ import annotations

import datetime as dt
import logging

from sqlmodel import Session, select

from app.config import Settings
from app.db.models import Plan12WeekRow, WeeklyPlanRow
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
from app.services.plan12w_signals import collect_scheduling_signals
from app.services.plan_context import strategy_link
from app.storage.audit_store import record as audit
from app.storage.config_store import effective_training_profile

logger = logging.getLogger("hs.services.plan12w")

PLAN12W_WEEKS = 13


def latest_plan12w(session: Session) -> Plan12Week | None:
    row = session.exec(
        select(Plan12WeekRow).order_by(  # type: ignore[attr-defined]
            Plan12WeekRow.start_date.desc(), Plan12WeekRow.version.desc()
        )
    ).first()
    return Plan12Week(**row.payload) if row else None


def latest_confirmed_weekly_plan(session: Session, week_start: dt.date) -> WeeklyPlan | None:
    """读取指定周最新的已确认（``confirmed``）版本，未确认则返回 ``None``。"""
    row = session.exec(
        select(WeeklyPlanRow)
        .where(
            WeeklyPlanRow.week_start == week_start,
            WeeklyPlanRow.status == "confirmed",
        )
        .order_by(WeeklyPlanRow.version.desc())  # type: ignore[attr-defined]
    ).first()
    return WeeklyPlan(**row.payload) if row else None


def is_week_schedule_declared(
    week_start: dt.date,
    night_shift_days: set[dt.date],
    no_night_shift_weeks: set[dt.date],
    confirmed_schedule_weeks: set[dt.date] | None = None,
) -> bool:
    """判断该周夜班排班是否已明确并锁定。

    - 勾选了至少 1 天夜班，或显式标记「本周无夜班」；
    - 当传入 ``confirmed_schedule_weeks``（非 ``None``）时，还须点击「确定」锁定该周排班。
    """
    week_end = week_start + dt.timedelta(days=6)
    has_choice = week_start in no_night_shift_weeks or any(
        week_start <= d <= week_end for d in night_shift_days
    )
    if not has_choice:
        return False
    if confirmed_schedule_weeks is not None:
        return week_start in confirmed_schedule_weeks
    return True


def _save_weekly_draft(
    session: Session, week_start: dt.date, days: list, strategy: dict
) -> WeeklyPlan:
    prev = session.exec(
        select(WeeklyPlanRow)
        .where(WeeklyPlanRow.week_start == week_start)
        .order_by(WeeklyPlanRow.version.desc())  # type: ignore[attr-defined]
    ).first()
    next_ver = (prev.version + 1) if prev is not None else 1
    plan = WeeklyPlan(
        week_start=week_start,
        days=days,
        status="draft",
        version=next_ver,
        strategy=strategy,
    )
    payload = {
        "week_start": week_start.isoformat(),
        "days": [
            {
                "date": d.date.isoformat(),
                "weekday": d.weekday,
                "is_night_shift": d.is_night_shift,
                "session": d.session.model_dump(mode="json") if d.session else None,
                "original_session": (
                    d.original_session.model_dump(mode="json") if d.original_session else None
                ),
                "note": d.note,
            }
            for d in days
        ],
        "status": "draft",
        "version": next_ver,
        "strategy": strategy,
        "evaluation": None,
    }
    session.add(
        WeeklyPlanRow(
            week_start=week_start,
            payload=payload,
            status="draft",
            version=next_ver,
        )
    )
    return plan


def build_and_save_week_draft(
    session: Session,
    *,
    week_start: dt.date,
    phase: str,
    week_index: int,
    load_factor: float,
    night_shift_days: set[dt.date],
    no_night_shift_weeks: set[dt.date],
    signals: WeekSchedulingSignals,
    sessions_target: int,
    profile: TrainingProfile,
    strategy: dict,
    season_weights: dict[str, float] | None = None,
    confirmed_schedule_weeks: set[dt.date] | None = None,
    force_overwrite_confirmed: bool = False,
) -> tuple[WeeklyPlan | None, WeekTemplateResult | None, str]:
    """W1 / W2 / W3 与单周共用的统一排课落库入口。"""
    if (
        not force_overwrite_confirmed
        and latest_confirmed_weekly_plan(session, week_start) is not None
    ):
        return None, None, "skipped_confirmed"

    if not is_week_schedule_declared(
        week_start,
        night_shift_days,
        no_night_shift_weeks,
        confirmed_schedule_weeks=confirmed_schedule_weeks,
    ):
        return None, None, "skipped_night_shift_undeclared"

    week_end = week_start + dt.timedelta(days=6)
    nights_iso = {
        d.isoformat() for d in night_shift_days if week_start <= d <= week_end
    }
    outcome = build_week_days_with_outcome(
        week_start,
        phase=phase,
        night_shift_days=nights_iso,
        sessions_target=sessions_target,
        profile=profile,
        week_index=week_index,
        load_factor=load_factor,
        signals=signals,
    )
    if has_hard_block(check_plan(outcome.days, goal_weights=season_weights)):
        return None, outcome, "blocked_hard_conflict"

    plan = _save_weekly_draft(session, week_start, outcome.days, strategy)
    return plan, outcome, "generated"


def _merge_schedule_declarations(
    prev: Plan12Week | None,
    today_monday: dt.date,
    night_shift_days: list[dt.date] | None,
    no_night_shift_weeks: list[dt.date] | None,
    confirmed_schedule_weeks: list[dt.date] | None = None,
) -> tuple[set[dt.date], set[dt.date], set[dt.date]]:
    """保留历史周排班记录，继承/合并未来周夜班、无夜班周与「已确定锁定」周声明。"""
    prev_nights = set(prev.night_shift_days) if prev is not None else set()
    prev_no_weeks = {_monday_of(w) for w in (prev.no_night_shift_weeks if prev else [])}
    prev_confirmed = {
        _monday_of(w) for w in (prev.confirmed_schedule_weeks if prev else [])
    }

    if night_shift_days is None:
        merged_nights = set(prev_nights)
    else:
        kept_past = {d for d in prev_nights if d < today_monday}
        merged_nights = kept_past | set(night_shift_days)

    if no_night_shift_weeks is None:
        merged_no_weeks = set(prev_no_weeks)
    else:
        kept_past_weeks = {w for w in prev_no_weeks if w < today_monday}
        merged_no_weeks = kept_past_weeks | {_monday_of(w) for w in no_night_shift_weeks}

    # 若某周内勾选了夜班日，自动移除该周「无夜班」标记以保互斥一致
    for d in merged_nights:
        merged_no_weeks.discard(_monday_of(d))

    if confirmed_schedule_weeks is None:
        merged_confirmed = set(prev_confirmed)
    else:
        kept_past_confirmed = {w for w in prev_confirmed if w < today_monday}
        merged_confirmed = kept_past_confirmed | {
            _monday_of(w) for w in confirmed_schedule_weeks
        }

    # 一致性约束：既无夜班日也未标记无夜班的周不可保留在已确定集合中
    declared_weeks = merged_no_weeks | {_monday_of(d) for d in merged_nights}
    merged_confirmed &= declared_weeks

    return merged_nights, merged_no_weeks, merged_confirmed


def update_plan12w_schedule(
    session: Session,
    settings: Settings,
    *,
    anchor_date: dt.date | None = None,
    night_shift_days: list[dt.date] | None = None,
    no_night_shift_weeks: list[dt.date] | None = None,
    confirmed_schedule_weeks: list[dt.date] | None = None,
) -> Plan12Week:
    """静默保存夜班排班勾选与「确定/解锁」状态，不触发重排课表、不动已确认周计划。"""
    anchor_monday = _monday_of(anchor_date or dt.date.today())
    prev = latest_plan12w(session)
    if prev is None:
        prev = generate_plan12w(
            session,
            settings,
            start_date=anchor_monday,
            night_shift_days=[],
            no_night_shift_weeks=[],
            confirmed_schedule_weeks=[],
            roll_from_previous=False,
        )

    night_set, no_night_weeks, confirmed_weeks = _merge_schedule_declarations(
        prev,
        anchor_monday,
        night_shift_days,
        no_night_shift_weeks,
        confirmed_schedule_weeks,
    )
    updated = prev.model_copy(
        update={
            "night_shift_days": sorted(night_set),
            "no_night_shift_weeks": sorted(no_night_weeks),
            "confirmed_schedule_weeks": sorted(confirmed_weeks),
        }
    )
    existing = session.exec(
        select(Plan12WeekRow)
        .where(Plan12WeekRow.start_date == prev.start_date)
        .order_by(Plan12WeekRow.version.desc())  # type: ignore[attr-defined]
    ).first()
    next_version = (existing.version + 1) if existing is not None else 1
    session.add(
        Plan12WeekRow(
            start_date=prev.start_date,
            payload=updated.model_dump(mode="json"),
            version=next_version,
        )
    )
    session.commit()
    audit(
        session,
        AuditCategory.PLAN_VERSION,
        ref=f"plan12w:{prev.start_date.isoformat()}",
        detail={
            "op": "update_schedule",
            "anchor_monday": anchor_monday.isoformat(),
            "night_shift_days": sorted(d.isoformat() for d in night_set),
            "no_night_shift_weeks": sorted(w.isoformat() for w in no_night_weeks),
            "confirmed_schedule_weeks": sorted(w.isoformat() for w in confirmed_weeks),
        },
        audit_dir=settings.audit_dir,
    )
    return updated


def generate_plan12w(
    session: Session,
    settings: Settings,
    *,
    start_date: dt.date | None = None,
    goal_weights: dict[str, float] | None = None,
    night_shift_days: list[dt.date] | None = None,
    no_night_shift_weeks: list[dt.date] | None = None,
    confirmed_schedule_weeks: list[dt.date] | None = None,
    force_new_cycle: bool = False,
    roll_from_previous: bool = True,
    use_llm: bool = False,
) -> Plan12Week:
    """真实 13 周周期滚动 + 共用蓝图排课引擎 + 夜班门禁 + 保护已确认周。"""
    _ = use_llm
    anchor_monday = _monday_of(start_date or dt.date.today())
    prev = latest_plan12w(session)

    # 1) 真实周期延续：只要当前周一仍落在上一轮 13 周区间内，不重置 W1
    cycle_end_max = (
        prev.start_date + dt.timedelta(days=7 * (PLAN12W_WEEKS - 1)) if prev is not None else None
    )
    if (
        roll_from_previous
        and not force_new_cycle
        and prev is not None
        and cycle_end_max is not None
        and prev.start_date <= anchor_monday <= cycle_end_max
    ):
        cycle_start = prev.start_date
    else:
        cycle_start = anchor_monday

    cur_idx = max(
        0,
        min(PLAN12W_WEEKS - 1, (anchor_monday - cycle_start).days // 7),
    )

    night_set, no_night_weeks, confirmed_weeks = _merge_schedule_declarations(
        prev,
        anchor_monday,
        night_shift_days,
        no_night_shift_weeks,
        confirmed_schedule_weeks,
    )

    # 2) 读取截至当下的真实体能/负荷/EF/肌群/e1RM/恢复信号
    as_of = min(dt.date.today(), anchor_monday + dt.timedelta(days=6))
    if start_date is not None and start_date < dt.date.today() - dt.timedelta(days=7):
        as_of = start_date
    profile = effective_training_profile(session, settings)
    snapshot, signals, sessions_target, freq_reason = collect_scheduling_signals(
        session, settings, as_of, profile
    )

    policy = build_season_policy(anchor_monday)
    weights = goal_weights or dict(policy.goal_weights)
    priorities = list(policy.long_term_priority)

    # 3) 构建 13 周宏观大纲，并在评估周嵌入基准补测建议
    weeks = build_macro_weeks(
        cycle_start,
        sessions_per_week=sessions_target,
        night_shift_days={d.isoformat() for d in night_set},
        adherence_note="",
    )
    from app.services.benchmark_service import list_benchmarks

    rec_tests = list_benchmarks(session, settings=settings).get("recommended_tests") or []
    if rec_tests:
        test_names = "、".join(t["name"] for t in rec_tests[:2])
        for w in weeks:
            if w.get("evaluation_due") or w["week_index"] == cur_idx + 1:
                base_note = str(w.get("adaptation_note") or "").strip()
                tag = f"自动基准补测建议：{test_names}"
                w["adaptation_note"] = f"{base_note}；{tag}" if base_note else tag

    strat = strategy_link(
        session,
        settings,
        cycle_start,
        cycle_start + dt.timedelta(days=7 * PLAN12W_WEEKS - 1),
    )

    # 4) 对滚动窗口 [cur_idx, cur_idx + 1]（如 W1+W2，下周自动 W2+W3）生成日课表
    target_indices = [i for i in (cur_idx, cur_idx + 1) if i < len(weeks)]
    acute_applied = False
    for idx in target_indices:
        ws = dt.date.fromisoformat(weeks[idx]["week_start"])
        # 急性疲劳（ACWR/TSB/慢性睡差）优先作用于首个可生成周，不机械连坐更远周
        if not acute_applied:
            week_sig = signals
        else:
            week_sig = WeekSchedulingSignals(
                ctl=signals.ctl,
                recent_run_avg_min=signals.recent_run_avg_min,
                recent_weekly_run_min=signals.recent_weekly_run_min,
                outdoor_decoupling_pct=signals.outdoor_decoupling_pct,
                ef_declining=signals.ef_declining,
                e1rm_map=signals.e1rm_map,
                weak_muscles=signals.weak_muscles,
                body_weight_kg=signals.body_weight_kg,
                pullup_stage_override=signals.pullup_stage_override,
                hang_sec_override=signals.hang_sec_override,
            )

        _, outcome, status_tag = build_and_save_week_draft(
            session,
            week_start=ws,
            phase=weeks[idx]["phase"],
            week_index=int(weeks[idx]["week_index"]),
            load_factor=float(weeks[idx]["target_load_factor"]),
            night_shift_days=night_set,
            no_night_shift_weeks=no_night_weeks,
            confirmed_schedule_weeks=confirmed_weeks,
            signals=week_sig,
            sessions_target=sessions_target,
            profile=profile,
            strategy=strat,
            season_weights=weeks[idx].get("season_weights"),
        )
        if status_tag == "generated" and outcome is not None:
            acute_applied = True
            weeks[idx]["phase"] = outcome.effective_phase
            weeks[idx]["target_load_factor"] = outcome.effective_load_factor
            sports = [
                getattr(d.session.sport, "value", str(d.session.sport))
                for d in outcome.days
                if d.session is not None
            ]
            weeks[idx]["running_sessions"] = sum(
                1 for s in sports if s in ("running", "indoorCardio")
            )
            weeks[idx]["strength_sessions"] = sum(1 for s in sports if s == "strength")
            weeks[idx]["mobility_sessions"] = sum(1 for s in sports if s == "mobility")
            if outcome.adaptation_reasons:
                extra = "；".join(outcome.adaptation_reasons)
                old_note = str(weeks[idx].get("adaptation_note") or "").strip()
                weeks[idx]["adaptation_note"] = f"{extra}；{old_note}" if old_note else extra
        elif status_tag == "skipped_confirmed":
            old_note = str(weeks[idx].get("adaptation_note") or "").strip()
            msg = "已保存为最终计划（滚动未覆盖）"
            if msg not in old_note:
                weeks[idx]["adaptation_note"] = f"{msg}；{old_note}" if old_note else msg
        elif status_tag == "skipped_night_shift_undeclared":
            old_note = str(weeks[idx].get("adaptation_note") or "").strip()
            has_choice = is_week_schedule_declared(
                ws, night_set, no_night_weeks, confirmed_schedule_weeks=None
            )
            msg = (
                "已勾选夜班排班，请点击「确定」锁定后生成日课表"
                if has_choice
                else "待勾选该周夜班排班（或本周无夜班）并点击「确定」后生成日课表"
            )
            if msg not in old_note:
                weeks[idx]["adaptation_note"] = f"{msg}；{old_note}" if old_note else msg

    roll_summary = (
        f"当前推进至 W{cur_idx + 1}/{PLAN12W_WEEKS}"
        f"（{policy.season}季权重 · 每周 {sessions_target} 练 · {freq_reason}）"
    )

    plan = Plan12Week(
        start_date=cycle_start,
        weeks=weeks,
        goal_weights=weights,
        goal_priorities=priorities,
        capability_ref=snapshot.id,
        roll_summary=roll_summary,
        night_shift_days=sorted(night_set),
        no_night_shift_weeks=sorted(no_night_weeks),
        confirmed_schedule_weeks=sorted(confirmed_weeks),
        strategy=strat,
    )
    existing = session.exec(
        select(Plan12WeekRow)
        .where(Plan12WeekRow.start_date == cycle_start)
        .order_by(Plan12WeekRow.version.desc())  # type: ignore[attr-defined]
    ).first()
    next_version = (existing.version + 1) if existing is not None else 1
    session.add(
        Plan12WeekRow(
            start_date=cycle_start,
            payload=plan.model_dump(mode="json"),
            version=next_version,
        )
    )
    session.commit()
    audit(
        session,
        AuditCategory.PLAN_VERSION,
        ref=f"plan12w:{cycle_start.isoformat()}",
        detail={
            "op": "generate_deterministic",
            "cycle_start": cycle_start.isoformat(),
            "current_week_index": cur_idx + 1,
            "weeks": PLAN12W_WEEKS,
            "sessions_target": sessions_target,
            "goal_weights": weights,
            "goal_priorities": priorities,
            "capability_ref": snapshot.id,
            "night_shift_days": sorted(d.isoformat() for d in night_set),
            "no_night_shift_weeks": sorted(w.isoformat() for w in no_night_weeks),
            "confirmed_schedule_weeks": sorted(w.isoformat() for w in confirmed_weeks),
            "seasons": [w["season"] for w in weeks],
        },
        audit_dir=settings.audit_dir,
    )
    return plan
