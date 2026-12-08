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
from app.db.models import Plan12WeekRow, TrainingLoadRow, WeeklyPlanRow
from app.domain import equipment
from app.domain.dates import week_start as _monday_of
from app.domain.load.acwr import load_metrics_on
from app.domain.plan12w_templates import (
    WeekSchedulingSignals,
    WeekTemplateResult,
    build_macro_weeks,
    build_week_days_with_outcome,
)
from app.domain.plan_rules import check_plan, has_hard_block
from app.domain.season_policy import build_season_policy
from app.domain.training_profile import TrainingProfile
from app.schemas.api import AthleteProfileResponse, Plan12Week, WeeklyPlan
from app.schemas.enums import AuditCategory
from app.services.capability_service import _load_activities_by_day, get_objective_fitness_snapshot
from app.services.plan_context import strategy_link
from app.storage.audit_store import record as audit
from app.storage.config_store import effective_training_profile
from app.storage.derived_store import all_latest_baselines, load_range
from app.storage.standard_store import load_standard_range

logger = logging.getLogger("hs.services.plan12w")

PLAN12W_WEEKS = 13
_MAJOR_MUSCLES = (
    "CHEST",
    "TRICEPS",
    "LATS",
    "HAMSTRINGS",
    "GLUTES",
    "QUADS",
    "SHOULDERS",
)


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
) -> bool:
    """判断该周夜班排班是否已明确：勾选了至少 1 天夜班，或显式标记「本周无夜班」。"""
    if week_start in no_night_shift_weeks:
        return True
    week_end = week_start + dt.timedelta(days=6)
    return any(week_start <= d <= week_end for d in night_shift_days)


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


def _recent_run_volume_28d(
    settings: Settings, as_of: dt.date, snapshot: AthleteProfileResponse
) -> tuple[float | None, float | None]:
    """统计近 28 天实测跑步单次均时与周均跑时（无足够样本时回退 84d 快照）。"""
    acts_by_day = _load_activities_by_day(settings.raw_data_dir, as_of)
    win_start = as_of - dt.timedelta(days=27)
    run_mins: list[float] = []
    for day, acts in acts_by_day.items():
        if not (win_start <= day <= as_of):
            continue
        for a in acts:
            if not isinstance(a, dict):
                continue
            tk = str((a.get("activityType") or {}).get("typeKey") or "").lower()
            if "run" not in tk:
                continue
            sec = float(a.get("durationSeconds") or a.get("duration") or 0.0)
            if sec >= 600:
                run_mins.append(sec / 60.0)

    if len(run_mins) >= 2:
        avg_min = round(sum(run_mins) / len(run_mins), 1)
        weekly_min = round(sum(run_mins) / 4.0, 1)
        return avg_min, weekly_min

    rec_run = ((snapshot.metrics_summary or {}).get("recent") or {}).get("running") or {}
    snap_avg = rec_run.get("avg_duration_min")
    return (float(snap_avg) if snap_avg is not None else None), None


def _outdoor_ef_and_decoupling(
    session: Session, as_of: dt.date
) -> tuple[float | None, bool]:
    """读取近 28 天室外跑步的 EF 趋势与近 14 天平均解耦率 Pa:HR。"""
    rows = session.exec(
        select(TrainingLoadRow).where(
            TrainingLoadRow.date >= as_of - dt.timedelta(days=27),
            TrainingLoadRow.date <= as_of,
        )
    ).all()
    run_rows = [r for r in rows if "running" in (r.by_sport or {})]
    cutoff_14 = as_of - dt.timedelta(days=13)
    decouplings = [
        float(r.decoupling_pct)
        for r in run_rows
        if r.decoupling_pct is not None and r.date >= cutoff_14
    ]
    avg_dec = round(sum(decouplings) / len(decouplings), 2) if decouplings else None

    ef_recent = [
        float(r.aerobic_efficiency)
        for r in run_rows
        if r.aerobic_efficiency is not None and r.date >= cutoff_14
    ]
    ef_prev = [
        float(r.aerobic_efficiency)
        for r in run_rows
        if r.aerobic_efficiency is not None and r.date < cutoff_14
    ]
    ef_declining = (
        len(ef_recent) >= 2
        and len(ef_prev) >= 2
        and (sum(ef_recent) / len(ef_recent)) < (sum(ef_prev) / len(ef_prev)) * 0.95
    )
    return avg_dec, ef_declining


def _chronic_recovery_status(
    session: Session, as_of: dt.date
) -> tuple[bool, str]:
    """评估近 7–14 天慢性恢复趋势（睡眠不足 / HRV 偏低叠加 RHR 偏高）。"""
    dailies = load_standard_range(session, as_of - dt.timedelta(days=13), as_of)
    recent_7 = [d for d in dailies if d.date >= as_of - dt.timedelta(days=6)]
    if not recent_7:
        return False, ""

    sleep_hrs = [
        d.sleep_duration_sec / 3600.0
        for d in recent_7
        if d.sleep_duration_sec is not None and d.sleep_duration_sec > 0
    ]
    sleep_scores = [d.sleep_score for d in recent_7 if d.sleep_score is not None]
    if len(sleep_hrs) >= 3 and (sum(sleep_hrs) / len(sleep_hrs)) < 6.0:
        avg_h = sum(sleep_hrs) / len(sleep_hrs)
        return True, f"近 7 天日均睡眠仅 {avg_h:.1f}h (<6h)，下调本周负荷并屏蔽极限间歇"
    if len(sleep_scores) >= 3 and (sum(sleep_scores) / len(sleep_scores)) < 60.0:
        avg_s = sum(sleep_scores) / len(sleep_scores)
        return True, f"近 7 天平均睡眠评分 {avg_s:.0f} (<60)，下调本周负荷并屏蔽极限间歇"

    baselines = all_latest_baselines(session)
    hrv_b = baselines.get("hrv_last_night_avg")
    rhr_b = baselines.get("resting_heart_rate")
    if hrv_b is not None and rhr_b is not None:
        hrv_cut = hrv_b.mean - max(3.0, hrv_b.std)
        rhr_cut = rhr_b.mean + 3.0
        strained = sum(
            1
            for d in recent_7
            if (
                d.hrv_last_night_avg is not None
                and d.resting_heart_rate is not None
                and d.hrv_last_night_avg < hrv_cut
                and d.resting_heart_rate >= rhr_cut
            )
        )
        if strained >= 3:
            return True, f"近 7 天有 {strained} 天 HRV 偏低叠加静息心率抬升，本周温和降载"
    return False, ""


def collect_scheduling_signals(
    session: Session,
    settings: Settings,
    as_of: dt.date,
    profile: TrainingProfile,
) -> tuple[AthleteProfileResponse, WeekSchedulingSignals, int, str]:
    """统一聚合 12 周/单周共享排课信号（不调 LLM）。"""
    snapshot = get_objective_fitness_snapshot(session, settings, as_of=as_of)
    loads_rows = load_range(session, as_of - dt.timedelta(days=84), as_of)
    loads = {r.date: float(r.combined or 0.0) for r in loads_rows}
    load_state = load_metrics_on(loads, as_of)

    rec = (snapshot.metrics_summary or {}).get("recent") or {}
    load_v3 = (snapshot.metrics_summary or {}).get("load_v3") or {}
    recent_freq = float(rec.get("weekly_avg_sessions") or 0.0)
    acwr_val = float(load_state["acwr"]) if load_state.get("acwr") is not None else None
    tsb_val = float(load_state["tsb"]) if load_state.get("tsb") is not None else None
    ctl_val = float(load_state["ctl"]) if load_state.get("ctl") is not None else None
    mono_val = (
        float(load_state["monotony_7d"])
        if load_state.get("monotony_7d") is not None
        else None
    )
    streak = int(load_state.get("rest_days_streak") or 0)

    avg_run_min, weekly_run_min = _recent_run_volume_28d(settings, as_of, snapshot)
    dec_pct, ef_declining = _outdoor_ef_and_decoupling(session, as_of)
    chronic_poor, chronic_note = _chronic_recovery_status(session, as_of)

    # e1RM 映射
    raw_e1rm = load_v3.get("e1rm_latest") or {}
    e1rm_map = {
        k: float(v["e1rm_kg"])
        for k, v in raw_e1rm.items()
        if isinstance(v, dict) and v.get("e1rm_kg")
    } or None

    # 17 肌群近 8 周有效硬组数短板（仅当已有实测力量记录时启用，避免冷启动虚增组数）
    str_count = int(((rec.get("strength") or {}).get("count")) or 0)
    muscle_sets = load_v3.get("muscle_weekly_sets_8w") or {}
    weak_muscles: tuple[str, ...] = ()
    if str_count >= 2 and muscle_sets:
        ranked_weak = sorted(
            (
                (m, float(muscle_sets.get(m, 0.0)))
                for m in _MAJOR_MUSCLES
                if float(muscle_sets.get(m, 0.0)) < 6.0
            ),
            key=lambda kv: kv[1],
        )
        weak_muscles = tuple(m for m, _ in ranked_weak[:3])

    # 单杠 4 阶与死挂基准联动
    bms = load_v3.get("benchmarks_latest") or {}
    hang_val = (bms.get("dead_hang_sec") or {}).get("value")
    pullup_reps = (bms.get("pullups_reps") or bms.get("pullup_max_reps") or {}).get("value")
    pu_stage = equipment.next_pullup_stage(
        profile.pullup_stage,
        hang_sec=float(hang_val) if hang_val is not None else None,
        strict_reps=int(round(float(pullup_reps))) if pullup_reps is not None else None,
    )
    stage_override = int(pu_stage["next_stage"])
    hang_override = int(round(float(hang_val))) if hang_val is not None else None

    body_weight = (rec.get("recovery") or {}).get("weight_latest_kg")

    # 按蓝图真实频次 + CTL + ACWR/TSB + 恢复态判定 4 vs 5 练（废除机械缺练锁死）
    if (
        profile.weekly_days_max >= 5
        and recent_freq >= 4.0
        and (ctl_val is None or ctl_val >= 12.0)
        and (acwr_val is None or acwr_val < 1.25)
        and (tsb_val is None or tsb_val >= -15.0)
        and not chronic_poor
    ):
        sessions_target = 5
    else:
        sessions_target = min(5, max(4, profile.weekly_days_min))

    signals = WeekSchedulingSignals(
        acwr=acwr_val,
        tsb=tsb_val,
        monotony_7d=mono_val,
        rest_days_streak=streak,
        ctl=ctl_val,
        recent_run_avg_min=avg_run_min,
        recent_weekly_run_min=weekly_run_min,
        outdoor_decoupling_pct=dec_pct,
        ef_declining=ef_declining,
        chronic_recovery_poor=chronic_poor,
        chronic_recovery_note=chronic_note,
        e1rm_map=e1rm_map,
        weak_muscles=weak_muscles,
        body_weight_kg=float(body_weight) if body_weight is not None else None,
        pullup_stage_override=stage_override,
        hang_sec_override=hang_override,
    )
    freq_reason = (
        f"近况周均 {recent_freq:.1f} 练 · CTL={ctl_val or 0:.1f}"
        + (f" · ACWR={acwr_val:.2f}" if acwr_val is not None else "")
        + (f" · 肌群短板={'、'.join(weak_muscles)}" if weak_muscles else "")
    )
    return snapshot, signals, sessions_target, freq_reason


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
    force_overwrite_confirmed: bool = False,
) -> tuple[WeeklyPlan | None, WeekTemplateResult | None, str]:
    """W1 / W2 / W3 与单周共用的统一排课落库入口。"""
    if (
        not force_overwrite_confirmed
        and latest_confirmed_weekly_plan(session, week_start) is not None
    ):
        return None, None, "skipped_confirmed"

    if not is_week_schedule_declared(week_start, night_shift_days, no_night_shift_weeks):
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
) -> tuple[set[dt.date], set[dt.date]]:
    """保留历史周排班记录，继承/合并未来两周夜班与无夜班周声明。"""
    prev_nights = set(prev.night_shift_days) if prev is not None else set()
    prev_no_weeks = {_monday_of(w) for w in (prev.no_night_shift_weeks if prev else [])}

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

    return merged_nights, merged_no_weeks


def generate_plan12w(
    session: Session,
    settings: Settings,
    *,
    start_date: dt.date | None = None,
    goal_weights: dict[str, float] | None = None,
    night_shift_days: list[dt.date] | None = None,
    no_night_shift_weeks: list[dt.date] | None = None,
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

    night_set, no_night_weeks = _merge_schedule_declarations(
        prev,
        anchor_monday,
        night_shift_days,
        no_night_shift_weeks,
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
            msg = "待勾选该周夜班排班（或本周无夜班）后生成日课表"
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
            "seasons": [w["season"] for w in weeks],
        },
        audit_dir=settings.audit_dir,
    )
    return plan
