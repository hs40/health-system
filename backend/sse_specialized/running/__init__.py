"""S1 跑步与马拉松专项引擎。"""

from __future__ import annotations

from sse_specialized.running.daniels_planner import allocate_daniels_phases, generate_daniels_week
from sse_specialized.running.hansons_planner import generate_hansons_week
from sse_specialized.running.pfitz_planner import (
    generate_pfitzinger_week,
    multiple_marathoning_plan,
    post_race_5w_recovery,
    remediate_missed_days,
)
from sse_specialized.running.router import generate_running_macro_plan, route_running_methodology
from sse_specialized.running.schemas import (
    RunningMacroPlan,
    RunningMacroValidator,
    RunningMethodology,
    RunningPlanRequest,
    RunningWeekPlan,
    RunSessionSpec,
    VdotCalcRequest,
    VdotPaceProfile,
)
from sse_specialized.running.vdot_engine import (
    comeback_vdot,
    compute_vdot_profile,
    lookup_treadmill_equivalent_pace,
    lookup_vdot_entry,
    verify_six_second_rule,
)

__all__ = [
    "RunSessionSpec",
    "RunningMacroPlan",
    "RunningMacroValidator",
    "RunningMethodology",
    "RunningPlanRequest",
    "RunningWeekPlan",
    "VdotCalcRequest",
    "VdotPaceProfile",
    "allocate_daniels_phases",
    "comeback_vdot",
    "compute_vdot_profile",
    "generate_daniels_week",
    "generate_hansons_week",
    "generate_pfitzinger_week",
    "generate_running_macro_plan",
    "lookup_treadmill_equivalent_pace",
    "lookup_vdot_entry",
    "multiple_marathoning_plan",
    "post_race_5w_recovery",
    "remediate_missed_days",
    "route_running_methodology",
    "verify_six_second_rule",
]
