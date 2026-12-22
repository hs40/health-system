"""计划服务 · 12 周与单周共享排课信号采集（纯只读聚合，不调 LLM）。"""

from __future__ import annotations

import datetime as dt

from sqlmodel import Session, select

from app.config import Settings
from app.db.models import TrainingLoadRow
from app.domain import equipment
from app.domain.load.acwr import load_metrics_on
from app.domain.plan12w_templates import WeekSchedulingSignals
from app.domain.training_profile import TrainingProfile
from app.schemas.api import AthleteProfileResponse
from app.services.capability_service import _load_activities_by_day, get_objective_fitness_snapshot
from app.storage.derived_store import all_latest_baselines, load_range
from app.storage.standard_store import load_standard_range

_MAJOR_MUSCLES = ("CHEST", "TRICEPS", "LATS", "HAMSTRINGS", "GLUTES", "QUADS", "SHOULDERS")


def _opt_float(val: object) -> float | None:
    return float(val) if val is not None else None


def _recent_run_volume_28d(
    settings: Settings, as_of: dt.date, snapshot: AthleteProfileResponse
) -> tuple[float | None, float | None]:
    acts_by_day = _load_activities_by_day(settings.raw_data_dir, as_of)
    win_start = as_of - dt.timedelta(days=27)
    run_mins = [
        sec / 60.0
        for day, acts in acts_by_day.items()
        if win_start <= day <= as_of
        for a in acts
        if isinstance(a, dict)
        and "run" in str((a.get("activityType") or {}).get("typeKey") or "").lower()
        and (sec := float(a.get("durationSeconds") or a.get("duration") or 0.0)) >= 600
    ]
    if len(run_mins) >= 2:
        return round(sum(run_mins) / len(run_mins), 1), round(sum(run_mins) / 4.0, 1)
    rec_run = ((snapshot.metrics_summary or {}).get("recent") or {}).get("running") or {}
    return _opt_float(rec_run.get("avg_duration_min")), None


def _sport_items(by_sport: dict | None) -> dict:
    if not isinstance(by_sport, dict):
        return {}
    items = by_sport.get("items")
    return items if isinstance(items, dict) else by_sport


def _outdoor_ef_and_decoupling(session: Session, as_of: dt.date) -> tuple[float | None, bool]:
    rows = session.exec(
        select(TrainingLoadRow).where(
            TrainingLoadRow.date >= as_of - dt.timedelta(days=27), TrainingLoadRow.date <= as_of
        )
    ).all()
    run_rows = [r for r in rows if "running" in _sport_items(r.by_sport)]
    cut = as_of - dt.timedelta(days=13)
    decs = [
        float(r.decoupling_pct) for r in run_rows
        if r.decoupling_pct is not None and r.date >= cut
    ]
    efs = [
        (r.date, float(r.aerobic_efficiency)) for r in run_rows
        if r.aerobic_efficiency is not None
    ]
    ef_cur, ef_pre = [v for d, v in efs if d >= cut], [v for d, v in efs if d < cut]
    ef_declining = (
        len(ef_cur) >= 2
        and len(ef_pre) >= 2
        and (sum(ef_cur) / len(ef_cur)) < (sum(ef_pre) / len(ef_pre)) * 0.95
    )
    return (round(sum(decs) / len(decs), 2) if decs else None), ef_declining


def _chronic_recovery_status(session: Session, as_of: dt.date) -> tuple[bool, str]:
    recent_7 = load_standard_range(session, as_of - dt.timedelta(days=6), as_of)
    if not recent_7:
        return False, ""
    sleep_hrs = [d.sleep_duration_sec / 3600.0 for d in recent_7 if d.sleep_duration_sec]
    if len(sleep_hrs) >= 3 and (avg_h := sum(sleep_hrs) / len(sleep_hrs)) < 6.0:
        return True, f"近 7 天日均睡眠仅 {avg_h:.1f}h (<6h)，下调本周负荷并屏蔽极限间歇"
    sleep_scores = [d.sleep_score for d in recent_7 if d.sleep_score is not None]
    if len(sleep_scores) >= 3 and (avg_s := sum(sleep_scores) / len(sleep_scores)) < 60.0:
        return True, f"近 7 天平均睡眠评分 {avg_s:.0f} (<60)，下调本周负荷并屏蔽极限间歇"

    baselines = all_latest_baselines(session)
    hrv_b, rhr_b = baselines.get("hrv_last_night_avg"), baselines.get("resting_heart_rate")
    if hrv_b is not None and rhr_b is not None:
        hrv_cut, rhr_cut = hrv_b.mean - max(3.0, hrv_b.std), rhr_b.mean + 3.0
        strained = sum(
            1 for d in recent_7
            if d.hrv_last_night_avg is not None and d.resting_heart_rate is not None
            and d.hrv_last_night_avg < hrv_cut and d.resting_heart_rate >= rhr_cut
        )
        if strained >= 3:
            return True, f"近 7 天有 {strained} 天 HRV 偏低叠加静息心率抬升，本周温和降载"
    return False, ""


def collect_scheduling_signals(
    session: Session, settings: Settings, as_of: dt.date, profile: TrainingProfile
) -> tuple[AthleteProfileResponse, WeekSchedulingSignals, int, str]:
    """统一聚合 12 周/单周共享排课信号（不调 LLM）。"""
    snapshot = get_objective_fitness_snapshot(session, settings, as_of=as_of)
    loads = {
        r.date: float(r.combined or 0.0)
        for r in load_range(session, as_of - dt.timedelta(days=84), as_of)
    }
    ls = load_metrics_on(loads, as_of)
    rec = (snapshot.metrics_summary or {}).get("recent") or {}
    load_v3 = (snapshot.metrics_summary or {}).get("load_v3") or {}
    recent_freq = float(rec.get("weekly_avg_sessions") or 0.0)
    acwr_val, tsb_val = _opt_float(ls.get("acwr")), _opt_float(ls.get("tsb"))
    ctl_val, mono_val = _opt_float(ls.get("ctl")), _opt_float(ls.get("monotony_7d"))

    avg_run_min, weekly_run_min = _recent_run_volume_28d(settings, as_of, snapshot)
    dec_pct, ef_declining = _outdoor_ef_and_decoupling(session, as_of)
    chronic_poor, chronic_note = _chronic_recovery_status(session, as_of)

    e1rm_map = {
        k: float(v["e1rm_kg"])
        for k, v in (load_v3.get("e1rm_latest") or {}).items()
        if isinstance(v, dict) and v.get("e1rm_kg")
    } or None

    muscle_sets = load_v3.get("muscle_weekly_sets_8w") or {}
    weak_muscles: tuple[str, ...] = ()
    if int(((rec.get("strength") or {}).get("count")) or 0) >= 2 and muscle_sets:
        ranked = sorted(
            ((m, v) for m in _MAJOR_MUSCLES if (v := float(muscle_sets.get(m, 0.0))) < 6.0),
            key=lambda kv: kv[1],
        )
        weak_muscles = tuple(m for m, _ in ranked[:3])

    bms = load_v3.get("benchmarks_latest") or {}
    hang_val = (bms.get("dead_hang_sec") or {}).get("value")
    pullup_reps = (bms.get("pullups_reps") or bms.get("pullup_max_reps") or {}).get("value")
    pu_stage = equipment.next_pullup_stage(
        profile.pullup_stage, hang_sec=_opt_float(hang_val),
        strict_reps=int(round(float(pullup_reps))) if pullup_reps is not None else None,
    )
    can_5 = (
        profile.weekly_days_max >= 5 and recent_freq >= 4.0
        and (ctl_val is None or ctl_val >= 12.0) and (acwr_val is None or acwr_val < 1.25)
        and (tsb_val is None or tsb_val >= -15.0) and not chronic_poor
    )
    sessions_target = 5 if can_5 else min(5, max(4, profile.weekly_days_min))
    signals = WeekSchedulingSignals(
        acwr=acwr_val, tsb=tsb_val, monotony_7d=mono_val,
        rest_days_streak=int(ls.get("rest_days_streak") or 0), ctl=ctl_val,
        recent_run_avg_min=avg_run_min, recent_weekly_run_min=weekly_run_min,
        outdoor_decoupling_pct=dec_pct, ef_declining=ef_declining,
        chronic_recovery_poor=chronic_poor, chronic_recovery_note=chronic_note,
        e1rm_map=e1rm_map, weak_muscles=weak_muscles,
        body_weight_kg=_opt_float((rec.get("recovery") or {}).get("weight_latest_kg")),
        pullup_stage_override=int(pu_stage["next_stage"]),
        hang_sec_override=int(round(float(hang_val))) if hang_val is not None else None,
    )
    freq_reason = (
        f"近况周均 {recent_freq:.1f} 练 · CTL={ctl_val or 0:.1f}"
        + (f" · ACWR={acwr_val:.2f}" if acwr_val is not None else "")
        + (f" · 肌群短板={'、'.join(weak_muscles)}" if weak_muscles else "")
    )
    return snapshot, signals, sessions_target, freq_reason
