"""Hansons 全马/半马累积疲劳状态机（6 跑 + 1 休、3 SOS 禁连续、25.7 km 长跑硬顶）。"""

from __future__ import annotations

from sse_specialized.running.schemas import RunningMethodology, RunningWeekPlan, RunSessionSpec


def generate_hansons_week(
    *,
    week_number: int,
    weekly_peak_km: float = 91.7,
    is_half: bool = False,
    vdot: float = 48.0,
) -> RunningWeekPlan:
    meth = RunningMethodology.HANSONS_HALF if is_half else RunningMethodology.HANSONS_FULL
    w = max(1, min(18, int(week_number)))
    if float(weekly_peak_km) <= 0.0:
        return RunningWeekPlan(
            methodology=meth,
            week_number=w,
            weekly_distance_km=0.0,
            sessions=[
                RunSessionSpec(day_index=i, run_type="OFF", distance_km=0.0, duration_min=0.0)
                for i in range(7)
            ],
        )
    # W1-10 Tue=SPEED (~4.8 km), W11+ Tue=STRENGTH (9.7 km @ MP/HMP - 6 s/km)
    if w <= 10:
        tue_type = "SPEED"
        tue_dist = 4.8
        tue_note = "5K-10K 配速间歇（4.8 km 主段 + 热身冷身）"
    else:
        tue_type = "STRENGTH"
        tue_dist = 9.7
        pace_ref = "HMP - 6 s/km" if is_half else "MP - 6 s/km"
        tue_note = f"Hansons Strength 9.7 km @ {pace_ref}"

    long_cap = 22.5 if is_half else 25.7
    long_dist = round(min(long_cap, weekly_peak_km * 0.27, 42.2), 1)
    tempo_dist = round(min(16.1 if not is_half else 11.3, weekly_peak_km * 0.16, 42.2), 1)
    tue_dist = round(min(tue_dist, weekly_peak_km, 42.2), 1)
    easy_rem = max(0.0, float(weekly_peak_km) - tue_dist - tempo_dist - long_dist)
    e_each = round(min(42.2, easy_rem / 3.0), 1)

    d_to_race = max(0, (18 - w) * 7)
    # 赛前 10 天 (D-10) 内降为纯轻松与彩排
    is_taper_end = d_to_race < 10

    sessions = [
        RunSessionSpec(day_index=0, run_type="E", distance_km=e_each, duration_min=45),
        RunSessionSpec(
            day_index=1,
            run_type="E" if is_taper_end else tue_type,  # type: ignore[arg-type]
            distance_km=round(e_each * 0.7, 1) if is_taper_end else tue_dist,
            duration_min=40 if is_taper_end else 50,
            is_sos_or_hard=not is_taper_end,
            target_vdot=vdot,
            days_to_race=d_to_race + 5,
            target_pace_note=tue_note if not is_taper_end else "赛前减量 E 跑",
        ),
        RunSessionSpec(day_index=2, run_type="OFF", distance_km=0.0, duration_min=0),
        RunSessionSpec(
            day_index=3,
            run_type="E" if is_taper_end else "T",
            distance_km=round(e_each * 0.6, 1) if is_taper_end else tempo_dist,
            duration_min=35 if is_taper_end else 60,
            is_sos_or_hard=not is_taper_end,
            target_vdot=vdot,
            days_to_race=d_to_race + 3,
            target_pace_note="目标比赛配速 Tempo" if not is_taper_end else "赛前轻松节奏维持",
        ),
        RunSessionSpec(day_index=4, run_type="E", distance_km=e_each, duration_min=45),
        RunSessionSpec(day_index=5, run_type="E", distance_km=e_each, duration_min=45),
        RunSessionSpec(
            day_index=6,
            run_type="LONG",
            distance_km=round(min(13.0, long_dist * 0.5), 1) if is_taper_end else long_dist,
            duration_min=65 if is_taper_end else 135,
            is_sos_or_hard=not is_taper_end,
            target_vdot=vdot,
            days_to_race=d_to_race,
        ),
    ]
    return RunningWeekPlan(
        methodology=meth,
        week_number=w,
        weekly_distance_km=round(sum(s.distance_km for s in sessions), 1),
        sessions=sessions,
    )
