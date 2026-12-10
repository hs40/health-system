"""计划服务 · 12 周与单周共享排课信号采集（纯只读聚合，不调 LLM）。

从 ``plan12w_service`` 拆出以维持服务模块体量预算（<=700 行），统一聚合：
- 近 84 天训练负荷（CTL / ATL / TSB / ACWR / 7d 单调性 / 连续休息天数）；
- 近 28 天实测跑量/频次与室外有氧效率 EF 趋势；
- 近 14 天室外跑步解耦率 Pa:HR 与近 7–14 天慢性恢复状态；
- 近 8 周 17 肌群有效硬组数短板、复合动作 e1RM 与单杠 4 阶基准。
"""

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

_MAJOR_MUSCLES = (
    "CHEST",
    "TRICEPS",
    "LATS",
    "HAMSTRINGS",
    "GLUTES",
    "QUADS",
    "SHOULDERS",
)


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
