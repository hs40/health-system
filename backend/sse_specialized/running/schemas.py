"""S1 跑步专项引擎 Pydantic 模型与 17 条确定性红线校验器（R-01~R-17）。"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from sse_specialized.contracts import GuardrailViolationError


class RunningMethodology(StrEnum):
    DANIELS_24W = "daniels_24w"
    DANIELS_2Q_18W = "daniels_2q_18w"
    HANSONS_FULL = "hansons_full"
    HANSONS_HALF = "hansons_half"
    PFITZINGER_18W = "pfitzinger_18w"
    PFITZINGER_12W = "pfitzinger_12w"


RunType = Literal[
    "OFF", "E", "RECOVERY", "GA", "MLR", "LONG", "MP",
    "T", "LT", "SPEED", "STRENGTH", "I", "VO2MAX", "R", "TUNEUP",
]


class RunSessionSpec(BaseModel):
    day_index: int = Field(..., ge=0, le=6)
    run_type: RunType
    distance_km: float = Field(0.0, ge=0.0, le=42.2)
    duration_min: float = Field(0.0, ge=0.0, le=240.0)
    is_sos_or_hard: bool = False
    is_double_session: bool = False
    target_vdot: float | None = Field(None, ge=20.0, le=85.0)
    interval_rep_meters: int | None = None
    days_to_race: int | None = Field(None, ge=0)
    target_pace_note: str = ""


class RunningWeekPlan(BaseModel):
    methodology: RunningMethodology
    week_number: int = Field(..., ge=1, le=24)
    weekly_distance_km: float = Field(..., ge=0.0)
    sessions: list[RunSessionSpec] = Field(..., min_length=7, max_length=7)
    mp_sessions_used_in_cycle: int = Field(0, ge=0)

    @model_validator(mode="after")
    def enforce_17_running_guardrails(self) -> RunningWeekPlan:
        if sorted(s.day_index for s in self.sessions) != list(range(7)):
            raise ValueError("RunningWeekPlan sessions must cover day_index 0..6 exactly once.")
        # R-01: 周高质量硬课 <= 3
        hard_days = sorted(s.day_index for s in self.sessions if s.is_sos_or_hard)
        if len(hard_days) > 3:
            raise ValueError("R-01 violation: hard/SOS sessions per week cannot exceed 3.")
        # R-02: 严禁背靠背连续硬课
        for a, b in zip(hard_days, hard_days[1:], strict=False):
            if b - a == 1:
                raise ValueError(
                    f"R-02 violation: back-to-back hard sessions on days {a} and {b}."
                )
        # R-03: 赛前 10 天内禁排高强 SOS / VO2max / I / SPEED / STRENGTH / TUNEUP
        for s in self.sessions:
            if s.days_to_race is not None and s.days_to_race < 10 and s.run_type in {
                "VO2MAX", "I", "SPEED", "STRENGTH", "TUNEUP"
            }:
                raise ValueError(
                    f"R-03 violation: high-intensity {s.run_type} forbidden at D-{s.days_to_race}."
                )
        # R-04 / R-05: 长跑绝对上限与 Daniels 占比/时长上限
        for s in self.sessions:
            if s.run_type == "LONG":
                if self.methodology is RunningMethodology.HANSONS_FULL and s.distance_km > 25.7:
                    raise ValueError("R-04 violation: Hansons Full Marathon long cap is 25.7 km.")
                if self.methodology is RunningMethodology.HANSONS_HALF and s.distance_km > 22.5:
                    raise ValueError("R-04 violation: Hansons Half Marathon long cap is 22.5 km.")
                if (
                    self.methodology in (
                        RunningMethodology.PFITZINGER_18W, RunningMethodology.PFITZINGER_12W
                    )
                    and s.distance_km > 38.6
                ):
                    raise ValueError("R-04 violation: Pfitzinger long cap is 38.6 km.")
                if self.methodology in (
                    RunningMethodology.DANIELS_24W, RunningMethodology.DANIELS_2Q_18W
                ):
                    pct_cap = 0.25 if self.weekly_distance_km >= 64.4 else 0.30
                    if s.duration_min > 150.0 or (
                        self.weekly_distance_km > 0
                        and s.distance_km > self.weekly_distance_km * pct_cap + 0.8
                    ):
                        raise ValueError(
                            "R-05 violation: Daniels Long exceeds min(25%/30% weekly, 150 min)."
                        )
        # R-06 ~ R-10: Daniels T/I/R 上限与最低 VDOT 门槛
        if (
            self.methodology in (RunningMethodology.DANIELS_24W, RunningMethodology.DANIELS_2Q_18W)
            and self.weekly_distance_km > 0
        ):
            t_km = sum(s.distance_km for s in self.sessions if s.run_type == "T")
            i_km = sum(s.distance_km for s in self.sessions if s.run_type == "I")
            r_km = sum(s.distance_km for s in self.sessions if s.run_type == "R")
            if t_km > self.weekly_distance_km * 0.10 + 0.3:
                raise ValueError("R-06 violation: Daniels T-pace exceeds 10% weekly distance.")
            if i_km > min(10.0, self.weekly_distance_km * 0.08) + 0.3:
                raise ValueError("R-07 violation: Daniels I-pace exceeds min(10 km, 8% weekly).")
            if r_km > min(8.0, self.weekly_distance_km * 0.05) + 0.3:
                raise ValueError("R-08 violation: Daniels R-pace exceeds min(8 km, 5% weekly).")
            for s in self.sessions:
                if s.run_type == "I" and s.target_vdot and s.interval_rep_meters:
                    if s.interval_rep_meters >= 1600 and s.target_vdot < 66:
                        raise ValueError("R-09 violation: 1600m I-rep requires VDOT >= 66.")
                    if s.interval_rep_meters >= 1200 and s.target_vdot < 46:
                        raise ValueError("R-09 violation: 1200m I-rep requires VDOT >= 46.")
                    if s.interval_rep_meters >= 1000 and s.target_vdot < 37:
                        raise ValueError("R-09 violation: 1000m I-rep requires VDOT >= 37.")
                if s.run_type == "R" and s.target_vdot and s.interval_rep_meters:
                    if s.interval_rep_meters >= 800 and s.target_vdot < 77:
                        raise ValueError("R-10 violation: 800m R-rep requires VDOT >= 77.")
                    if s.interval_rep_meters >= 600 and s.target_vdot < 56:
                        raise ValueError("R-10 violation: 600m R-rep requires VDOT >= 56.")
                    if s.interval_rep_meters >= 400 and s.target_vdot < 31:
                        raise ValueError("R-10 violation: 400m R-rep requires VDOT >= 31.")
        # R-11 ~ R-12: Pfitzinger MP 上限 <=4 & 双练门槛 > 120.7 km/wk 且禁排长跑日
        if self.methodology in (
            RunningMethodology.PFITZINGER_18W, RunningMethodology.PFITZINGER_12W
        ):
            if self.mp_sessions_used_in_cycle > 4:
                raise ValueError("R-11 violation: Pfitzinger allows at most 4 MP sessions.")
            for s in self.sessions:
                if s.is_double_session and (
                    self.weekly_distance_km <= 120.7 or s.run_type == "LONG"
                ):
                    raise ValueError(
                        "R-12 violation: Doubles allowed only when > 120.7 km/wk & non-LONG day."
                    )
        return self


class RunningMacroValidator:
    """跨周与周期生命周期校验器（R-13 ~ R-17）。"""

    @staticmethod
    def validate_macro(
        weeks: list[RunningWeekPlan],
        *,
        post_race_rest_days: int | None = None,
        weeks_to_race: int | None = None,
        has_regular_strength_base_8w: bool = True,
        adding_new_strength_program: bool = False,
        missed_days: int = 0,
        makeup_stacking_attempted: bool = False,
    ) -> list[str]:
        notes: list[str] = []
        for w in weeks:
            if (
                w.methodology
                in (RunningMethodology.HANSONS_FULL, RunningMethodology.HANSONS_HALF)
                and not any(s.run_type == "OFF" for s in w.sessions)
            ):
                raise GuardrailViolationError(
                    "R-13", f"Hansons Week {w.week_number} 必须保留至少 1 天 OFF 休息日"
                )
        if (
            weeks
            and weeks[0].methodology is RunningMethodology.HANSONS_FULL
            and post_race_rest_days is not None
            and post_race_rest_days < 14
        ):
            raise GuardrailViolationError(
                "R-14", f"Hansons 全马赛后强制 14 天零跑步（当前 {post_race_rest_days} 天）"
            )
        # R-15: Pfitzinger 同周内高强度最小间隔（VO2MAX>=5d, LT>=4d, LONG>=4d）
        for w in weeks:
            if w.methodology in (
                RunningMethodology.PFITZINGER_18W, RunningMethodology.PFITZINGER_12W
            ):
                for rtype, min_gap in (("VO2MAX", 5), ("LT", 4), ("LONG", 4)):
                    idxs = sorted(s.day_index for s in w.sessions if s.run_type == rtype)
                    for a, b in zip(idxs, idxs[1:], strict=False):
                        if b - a < min_gap:
                            raise GuardrailViolationError(
                                "R-15",
                                f"Pfitzinger {rtype} 课间间隔 {b - a}d < {min_gap}d",
                            )
        # R-16: 漏训严禁叠加补课
        if missed_days > 0 and makeup_stacking_attempted:
            raise GuardrailViolationError("R-16", "漏训后严禁将未跑里程/质量课叠加补课")
        # R-17: 赛前 <=10 周无基础禁新增力量
        if (
            weeks_to_race is not None
            and weeks_to_race <= 10
            and not has_regular_strength_base_8w
            and adding_new_strength_program
        ):
            raise GuardrailViolationError("R-17", "赛前 <=10 周无规律力量基础禁新增系统力量计划")
        return notes


class VdotCalcRequest(BaseModel):
    vdot: float = Field(45.0, ge=20.0, le=85.0)
    days_off: int = Field(0, ge=0)
    has_lower_xt: bool = False
    weight_pre_kg: float | None = Field(None, gt=20.0)
    weight_cur_kg: float | None = Field(None, gt=20.0)
    ambient_temp_c: float | None = None
    altitude_m: float = 0.0
    treadmill_speed_kmh: float | None = None
    treadmill_grade_pct: float | None = None


class VdotPaceProfile(BaseModel):
    vdot_input: float
    effective_vdot: float
    marathon_str: str | None = None
    e_pace_range_sec_km: tuple[float, float]
    m_pace_sec_km: float
    t_pace_sec_km: float
    i_pace_400m_sec: float | None = None
    r_pace_400m_sec: float | None = None
    six_second_rule_steps_sec: tuple[float | None, float | None] = (None, None)
    environment_adjustment_note: str = ""
    treadmill_equivalent_flat_pace_sec_km: float | None = None


class RunningPlanRequest(BaseModel):
    goal_distance: Literal["5k", "10k", "half_marathon", "marathon", "general_fitness"] = "marathon"
    total_weeks: int = Field(18, ge=4, le=24)
    available_days_per_week: int = Field(5, ge=3, le=7)
    weekly_distance_km: float = Field(60.0, gt=0.0)
    vdot: float = Field(48.0, ge=20.0, le=85.0)
    max_long_run_tolerant_hours: float = 3.0
    prefer_2q: bool = False
    prefer_doubles_high_mileage: bool = False
    missed_days: int = Field(0, ge=0)


class RunningMacroPlan(BaseModel):
    methodology: RunningMethodology
    total_weeks: int
    phases_allocated: list[dict[str, Any]] = Field(default_factory=list)
    sample_weeks: list[RunningWeekPlan] = Field(default_factory=list)
    advisories: list[str] = Field(default_factory=list)
    forbid_makeup_stacking: bool = True
