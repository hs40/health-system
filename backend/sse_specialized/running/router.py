"""S1 跑步流派自动路由与周期计划生成器。"""

from __future__ import annotations

from sse_specialized.contracts import SpecializedContext
from sse_specialized.running.daniels_planner import allocate_daniels_phases, generate_daniels_week
from sse_specialized.running.hansons_planner import generate_hansons_week
from sse_specialized.running.pfitz_planner import generate_pfitzinger_week
from sse_specialized.running.schemas import (
    RunningMacroPlan,
    RunningMethodology,
    RunningPlanRequest,
    RunningWeekPlan,
    RunSessionSpec,
)


def route_running_methodology(
    *,
    goal_distance: str,
    available_days_per_week: int,
    weekly_distance_km: float,
    max_long_run_tolerant_hours: float = 3.0,
    prefer_2q: bool = False,
    total_weeks: int = 18,
) -> RunningMethodology:
    """Spec §1.3 三大流派确定性决策树（ST-06）。"""
    if goal_distance in ("5k", "10k", "general_fitness") or total_weeks < 12:
        return RunningMethodology.DANIELS_24W
    if prefer_2q:
        return RunningMethodology.DANIELS_2Q_18W
    if (
        goal_distance in ("marathon", "half_marathon")
        and available_days_per_week >= 6
        and max_long_run_tolerant_hours <= 2.6
    ):
        return (
            RunningMethodology.HANSONS_HALF if goal_distance == "half_marathon"
            else RunningMethodology.HANSONS_FULL
        )
    if goal_distance == "marathon" and weekly_distance_km >= 72.0:
        return (
            RunningMethodology.PFITZINGER_12W if total_weeks <= 12
            else RunningMethodology.PFITZINGER_18W
        )
    if goal_distance in ("marathon", "half_marathon") and available_days_per_week >= 6:
        return (
            RunningMethodology.HANSONS_HALF if goal_distance == "half_marathon"
            else RunningMethodology.HANSONS_FULL
        )
    return RunningMethodology.DANIELS_24W


def generate_running_macro_plan(
    req: RunningPlanRequest,
    ctx: SpecializedContext | None = None,
) -> RunningMacroPlan:
    meth = route_running_methodology(
        goal_distance=req.goal_distance,
        available_days_per_week=req.available_days_per_week,
        weekly_distance_km=req.weekly_distance_km,
        max_long_run_tolerant_hours=req.max_long_run_tolerant_hours,
        prefer_2q=req.prefer_2q,
        total_weeks=req.total_weeks,
    )
    vol_mult = ctx.volume_multiplier if ctx else 1.0
    is_p1_rest = ctx is not None and (
        vol_mult <= 0.0 or (ctx.intensity_cap or "").strip().upper() == "REST"
    )
    if is_p1_rest:
        rest_sessions = [
            RunSessionSpec(
                day_index=i,
                run_type="OFF",
                distance_km=0.0,
                duration_min=0.0,
                is_sos_or_hard=False,
                target_pace_note="核心 P1/REST 强制休息",
            )
            for i in range(7)
        ]
        return RunningMacroPlan(
            methodology=meth,
            total_weeks=req.total_weeks,
            phases_allocated=[],
            sample_weeks=[
                RunningWeekPlan(
                    methodology=meth,
                    week_number=1,
                    weekly_distance_km=0.0,
                    sessions=rest_sessions,
                )
            ],
            advisories=["核心 P1 拦截（volume_multiplier=0.0）：全周切换 OFF 强制休息"],
            forbid_makeup_stacking=True,
        )

    eff_km = round(req.weekly_distance_km * vol_mult, 1)
    advisories: list[str] = []
    if ctx and ctx.force_indoor_cardio:
        advisories.append("核心仲裁触发室内模式：跑量切换至室内无器械或跑步机等效能耗")

    phases: list[dict] = []
    sample_weeks = []
    if meth in (RunningMethodology.DANIELS_24W, RunningMethodology.DANIELS_2Q_18W):
        phases = allocate_daniels_phases(req.total_weeks)
        sample_weeks = [
            generate_daniels_week(
                week_number=1,
                weekly_distance_km=eff_km,
                vdot=req.vdot,
                use_2q=(meth is RunningMethodology.DANIELS_2Q_18W),
            )
        ]
    elif meth in (RunningMethodology.HANSONS_FULL, RunningMethodology.HANSONS_HALF):
        is_half = meth is RunningMethodology.HANSONS_HALF
        sample_weeks = [
            generate_hansons_week(
                week_number=10, weekly_peak_km=eff_km, is_half=is_half, vdot=req.vdot
            ),
            generate_hansons_week(
                week_number=11, weekly_peak_km=eff_km, is_half=is_half, vdot=req.vdot
            ),
        ]
    else:
        sample_weeks = [
            generate_pfitzinger_week(
                week_number=1, weekly_km=eff_km, total_weeks=req.total_weeks, vdot=req.vdot
            )
        ]

    return RunningMacroPlan(
        methodology=meth,
        total_weeks=req.total_weeks,
        phases_allocated=phases,
        sample_weeks=sample_weeks,
        advisories=advisories,
        forbid_makeup_stacking=True,
    )
