"""Daniels 24 周四阶段（I -> IV -> II -> III 裁剪优先级）与 2Q 18 周生成器。"""

from __future__ import annotations

from typing import Any

from sse_specialized.running.schemas import RunningMethodology, RunningWeekPlan, RunSessionSpec


def allocate_daniels_phases(total_weeks: int) -> list[dict[str, Any]]:
    """按规格书 §1.2(1) 严格顺序裁剪（Phase I -> IV -> II -> III）。"""
    total = max(4, min(24, int(total_weeks)))
    # 标准 24 周分配：I=6, II=6, III=6, IV=6
    counts = {"Phase I": 6, "Phase II": 6, "Phase III": 6, "Phase IV": 6}
    deficit = 24 - total
    trim_order = ("Phase I", "Phase IV", "Phase II", "Phase III")
    for name in trim_order:
        if deficit <= 0:
            break
        # 每个被裁剪阶段保留至少 1 周（除非总周数 < 8）
        floor = 0 if total < 8 else (1 if name in ("Phase I", "Phase IV") else 2)
        removable = max(0, counts[name] - floor)
        cut = min(deficit, removable)
        counts[name] -= cut
        deficit -= cut
    while deficit > 0:
        for name in trim_order:
            if deficit <= 0:
                break
            if counts[name] > 0:
                counts[name] -= 1
                deficit -= 1

    focus_desc = {
        "Phase I": "有氧基础 + Strides",
        "Phase II": "R/I 速度与跑步经济性",
        "Phase III": "I/T 核心质量刺激（优先级最高）",
        "Phase IV": "赛前调峰与 Taper",
    }
    return [
        {"phase": name, "weeks": counts[name], "focus": focus_desc[name]}
        for name in ("Phase I", "Phase II", "Phase III", "Phase IV")
        if counts[name] > 0
    ]


def generate_daniels_week(
    *,
    week_number: int,
    weekly_distance_km: float,
    vdot: float,
    use_2q: bool = False,
) -> RunningWeekPlan:
    meth = RunningMethodology.DANIELS_2Q_18W if use_2q else RunningMethodology.DANIELS_24W
    if float(weekly_distance_km) <= 0.0:
        return RunningWeekPlan(
            methodology=meth,
            week_number=week_number,
            weekly_distance_km=0.0,
            sessions=[
                RunSessionSpec(day_index=i, run_type="OFF", distance_km=0.0, duration_min=0.0)
                for i in range(7)
            ],
        )
    wkm = float(weekly_distance_km)
    t_km = round(min(wkm * 0.08, 12.0, 42.2), 1)
    long_km = round(min(wkm * (0.24 if wkm >= 64.4 else 0.28), 32.0, 42.2), 1)
    rem = max(0.0, wkm - t_km - long_km)
    e_each = round(min(42.2, rem / 4.0), 1)
    sessions = [
        RunSessionSpec(day_index=0, run_type="E", distance_km=e_each, duration_min=40),
        RunSessionSpec(
            day_index=1, run_type="T", distance_km=t_km, duration_min=45,
            is_sos_or_hard=True, target_vdot=vdot,
        ),
        RunSessionSpec(day_index=2, run_type="E", distance_km=e_each, duration_min=40),
        RunSessionSpec(day_index=3, run_type="E", distance_km=e_each, duration_min=40),
        RunSessionSpec(day_index=4, run_type="OFF", distance_km=0.0, duration_min=0),
        RunSessionSpec(day_index=5, run_type="E", distance_km=e_each, duration_min=40),
        RunSessionSpec(
            day_index=6, run_type="LONG", distance_km=long_km, duration_min=110,
            target_vdot=vdot,
        ),
    ]
    return RunningWeekPlan(
        methodology=meth,
        week_number=week_number,
        weekly_distance_km=round(sum(s.distance_km for s in sessions), 1),
        sessions=sessions,
    )
