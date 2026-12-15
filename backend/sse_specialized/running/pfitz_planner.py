"""Pfitzinger 18w/12w 引擎（8 类课型、Table 7.2 漏训补救、双马衔接与 5 周恢复）。"""

from __future__ import annotations

from typing import Any

from sse_specialized.running.schemas import RunningMethodology, RunningWeekPlan, RunSessionSpec


def generate_pfitzinger_week(
    *,
    week_number: int,
    weekly_km: float = 88.5,
    total_weeks: int = 18,
    vdot: float = 52.0,
) -> RunningWeekPlan:
    meth = (
        RunningMethodology.PFITZINGER_12W if total_weeks <= 12
        else RunningMethodology.PFITZINGER_18W
    )
    w = max(1, min(total_weeks, int(week_number)))
    if float(weekly_km) <= 0.0:
        return RunningWeekPlan(
            methodology=meth,
            week_number=w,
            weekly_distance_km=0.0,
            sessions=[
                RunSessionSpec(day_index=i, run_type="OFF", distance_km=0.0, duration_min=0.0)
                for i in range(7)
            ],
        )
    long_km = round(min(38.6, weekly_km * 0.30), 1)
    lt_km = round(min(11.3, weekly_km * 0.12), 1)
    mlr_km = round(min(24.0, weekly_km * 0.22), 1)
    rem = max(0.0, weekly_km - long_km - lt_km - mlr_km)
    ga_km = round(rem * 0.44, 1)
    rec_km = round((rem - ga_km) / 2.0, 1)

    d_to_race = max(0, (total_weeks - w) * 7)
    is_final_taper = d_to_race < 10
    d1_km = lt_km if not is_final_taper else rec_km
    d6_km = long_km if not is_final_taper else round(long_km * 0.45, 1)
    actual_weekly_km = round(rec_km + d1_km + mlr_km + rec_km + ga_km + d6_km, 1)

    sessions = [
        RunSessionSpec(day_index=0, run_type="RECOVERY", distance_km=rec_km, duration_min=35),
        RunSessionSpec(
            day_index=1,
            run_type="LT" if not is_final_taper else "GA",
            distance_km=d1_km,
            duration_min=55,
            is_sos_or_hard=not is_final_taper,
            target_vdot=vdot,
            days_to_race=d_to_race + 5,
            target_pace_note=(
                "82-91% HRmax / 77-88% HRR"
                if not is_final_taper
                else "D-4 Dress Rehearsal 3.5 km @ MP"
            ),
        ),
        RunSessionSpec(day_index=2, run_type="MLR", distance_km=mlr_km, duration_min=85),
        RunSessionSpec(day_index=3, run_type="RECOVERY", distance_km=rec_km, duration_min=35),
        RunSessionSpec(
            day_index=4,
            run_type="GA",
            distance_km=ga_km,
            duration_min=50,
            is_double_session=(not is_final_taper and actual_weekly_km > 120.7),
            target_pace_note="GA + 6-10×100m Strides",
        ),
        RunSessionSpec(day_index=5, run_type="OFF", distance_km=0.0, duration_min=0),
        RunSessionSpec(
            day_index=6,
            run_type="LONG",
            distance_km=d6_km,
            duration_min=150,
            is_sos_or_hard=False,
            days_to_race=d_to_race,
            target_pace_note="74-84% HRmax（渐进 MP+20% -> MP+10%）",
        ),
    ]
    return RunningWeekPlan(
        methodology=meth,
        week_number=w,
        weekly_distance_km=round(sum(s.distance_km for s in sessions), 1),
        sessions=sessions,
    )


def remediate_missed_days(days_missed: int, *, weeks_to_race: int = 10) -> dict[str, Any]:
    """Pfitzinger Table 7.2 漏训决策路由（ST-05：<10 天直接回归且严禁叠加补课）。"""
    d = max(0, int(days_missed))
    if d < 10:
        return {
            "days_missed": d,
            "action": "direct_resume",
            "forbid_makeup_stacking": True,
            "note": "漏训 < 10 天：直接回归原计划，严禁补课叠加（R-16）",
        }
    if d <= 20:
        action = "step_back_one_week" if weeks_to_race >= 8 else "downgrade_race_goal"
        return {
            "days_missed": d,
            "action": action,
            "forbid_makeup_stacking": True,
            "note": (
                "漏训 10–20 天且距赛 >=8 周：倒退 1 周平缓爬坡"
                if weeks_to_race >= 8
                else "漏训 10–20 天且距赛 <8 周：下调比赛配速目标"
            ),
        }
    return {
        "days_missed": d,
        "action": "reassess_withdraw_or_half",
        "forbid_makeup_stacking": True,
        "note": "漏训 > 20 天：建议重新评估参赛目标或转报半程项目",
    }


def multiple_marathoning_plan(weeks_between: int) -> dict[str, Any]:
    """双马衔接模板（4/6/8/10/12 周：恢复 -> 维持 -> 赛前减量，ST-05）。"""
    w = max(4, min(12, int(weeks_between)))
    rec_w = 2 if w <= 6 else 3
    taper_w = 2
    maint_w = max(0, w - rec_w - taper_w)
    schedule: list[dict[str, Any]] = []
    for i in range(1, w + 1):
        if i <= rec_w:
            phase, pct = "post_race_recovery", (0.25 if i == 1 else 0.50)
        elif i <= rec_w + maint_w:
            phase, pct = "aerobic_maintenance", 0.85
        else:
            phase, pct = "pre_race_taper", (0.65 if i == w - 1 else 0.40)
        schedule.append({"week": i, "phase": phase, "volume_factor": pct})
    return {
        "weeks_between": w,
        "recovery_weeks": rec_w,
        "maintenance_weeks": maint_w,
        "taper_weeks": taper_w,
        "schedule": schedule,
    }


def post_race_5w_recovery(peak_weekly_km: float) -> list[dict[str, Any]]:
    """Pfitzinger 赛后 5 周逐步恢复表：W1 禁 SOS，周量逐周阶梯回升。"""
    ratios = [0.25, 0.40, 0.58, 0.78, 0.92]
    return [
        {
            "week": idx + 1,
            "ratio": r,
            "target_km": round(max(0.0, peak_weekly_km) * r, 1),
            "sos_allowed": idx >= 2,
        }
        for idx, r in enumerate(ratios)
    ]
