"""S4 柔韧与活动度专项数据契约（Starrett 5 步漏斗 + Walker 9 类拉伸 + GR-01~GR-10）。"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class StretchType(StrEnum):
    STATIC = "STATIC"
    PASSIVE = "PASSIVE"
    DYNAMIC = "DYNAMIC"
    BALLISTIC = "BALLISTIC"
    ACTIVE = "ACTIVE"
    ISOMETRIC = "ISOMETRIC"
    PNF = "PNF"
    AIS = "AIS"
    RESISTANCE_LOADED = "RESISTANCE_LOADED"


class StretchTimingContext(StrEnum):
    PRE_WARMUP = "pre_warmup"
    BETWEEN_MAX_STRENGTH_SETS = "between_max_strength_sets"
    POST_WORKOUT_COOLDOWN = "post_workout_cooldown"
    RECOVERY_SESSION = "recovery_session"
    ACUTE_INJURY = "acute_injury"
    SUBACUTE_INJURY = "subacute_injury"
    CHRONIC_REMODELING = "chronic_remodeling"


class StretchValidationResult(BaseModel):
    allowed: bool
    stretch_type: StretchType
    context: StretchTimingContext
    guardrail_code: str | None = None
    reason: str
    safe_alternatives: list[StretchType] = Field(default_factory=list)


class MobilityDiagnosisRequest(BaseModel):
    injury_id: str | None = None
    sport_id: str | None = None
    fault_key: str | None = None
    pain_key: str | None = None
    hours_since_injury: float | None = Field(None, ge=0.0)
    nerve_or_pinch_red_flag: bool = False
    motor_control_checked: bool = True
    is_hypermobile: bool = False
    is_youth_developing: bool = False
    beighton_score: int | None = Field(None, ge=0, le=9)
    sedentary_minutes_today: int = Field(0, ge=0, le=1440)
    requested_stretch_type: StretchType = StretchType.STATIC
    timing_context: StretchTimingContext = StretchTimingContext.RECOVERY_SESSION
    ais_hold_sec: float = Field(1.8, gt=0.0, le=30.0)


class MobilityPrescriptionPlan(BaseModel):
    allow_stretching: bool
    stage: str
    funnel_step_reached: int
    motor_control_prerequisite: list[str] = Field(default_factory=list)
    archetypes: list[str] = Field(default_factory=list)
    starrett_areas: list[int] = Field(default_factory=list)
    recommended_drills: list[str] = Field(default_factory=list)
    walker_top5_stretches: list[dict[str, object]] = Field(default_factory=list)
    allowed_stretch_types: list[StretchType] = Field(default_factory=list)
    forbidden_stretch_types: list[StretchType] = Field(default_factory=list)
    min_dose_sec_per_side: int = 120
    requires_test_retest: bool = True
    retest_instruction: str = ""
    allow_banded_flossing: bool = True
    allowed_movement_categories: list[str] = Field(
        default_factory=lambda: [
            "category_1_foundation_12",
            "category_2_transition_8",
            "category_3_terminal_6",
        ]
    )
    sedentary_anterior_debt_min: float = 0.0
    warnings: list[str] = Field(default_factory=list)
    guardrail_triggered: str | None = None
