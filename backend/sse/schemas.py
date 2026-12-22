"""Sports Science Core Engine v3.1.0 — 领域 Pydantic v2 模型与枚举契约（纯内存、零 IO）。"""

from __future__ import annotations

import datetime as dt
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field


class Sex(StrEnum):
    MALE = "male"
    FEMALE = "female"


class DataTier(StrEnum):
    TIER_2_FULL = "T2"
    TIER_1_WEARABLE = "T1"
    TIER_0_SUBJECTIVE_ONLY = "T0"


class TrainingLevel(StrEnum):
    BEGINNER = "beginner"
    INTERMEDIATE = "intermediate"
    ADVANCED = "advanced"
    COMPETITIVE = "competitive"


class PrimaryGoal(StrEnum):
    ENDURANCE_PERFORMANCE = "endurance_performance"
    STRENGTH_MAX = "strength_max"
    HYPERTROPHY = "hypertrophy"
    POWER_EXPLOSIVE = "power_explosive"
    BODY_COMP_HEALTH = "body_comp_health"


class SportModality(StrEnum):
    RUNNING = "running"
    CYCLING = "cycling"
    INDOOR_BIKE = "indoor_bike"
    SWIMMING = "swimming"
    ROWER = "rower"
    ELLIPTICAL = "elliptical"
    SKIERG = "skierg"
    STRENGTH = "strength"
    PLYOMETRICS = "plyometrics"
    HIIT = "hiit"
    MOBILITY = "mobility"


class AcwrZone(StrEnum):
    NOT_AVAILABLE = "not_available"
    UNDERTRAINING = "undertraining"
    SWEET_SPOT = "sweet_spot"
    CAUTION = "caution"
    YELLOW_FLAG = "yellow_flag"
    RED_FLAG = "red_flag"


class ReadinessZone(StrEnum):
    GREEN = "GREEN"
    YELLOW = "YELLOW"
    ORANGE = "ORANGE"
    RED = "RED"


class HeatRisk(StrEnum):
    NORMAL = "NORMAL"
    CAUTION = "CAUTION"
    MODERATE = "MODERATE"
    HIGH = "HIGH"
    VERY_HIGH = "VERY_HIGH"
    EXTREME = "EXTREME"


class ColdRisk(StrEnum):
    NORMAL = "NORMAL"
    CAUTION = "CAUTION"
    EXTREME = "EXTREME"


class AltitudeZone(StrEnum):
    SEA_LEVEL = "sea_level"
    MODERATE = "moderate"
    HIGH = "high"
    VERY_HIGH = "very_high"


class OtClassification(StrEnum):
    NONE = "NONE"
    ACUTE_FATIGUE = "ACUTE_FATIGUE"
    FOR = "FOR"
    NFOR = "NFOR"
    HIGH_VOLUME_OT = "HIGH_VOLUME_OT"
    HIGH_INTENSITY_OT = "HIGH_INTENSITY_OT"
    ENDURANCE_OT = "ENDURANCE_OT"
    OTS = "OTS"


class StretchType(StrEnum):
    STATIC = "static"
    DYNAMIC = "dynamic"
    PNF = "pnf"
    BALLISTIC = "ballistic"
    ISOMETRIC = "isometric"


class HrSample(BaseModel):
    t_sec: float = Field(ge=0.0)
    hr_bpm: float


class StrengthSetInput(BaseModel):
    exercise_id: str
    sets: int = Field(ge=1)
    reps: int = Field(ge=0, default=0)
    load_kg: float = Field(ge=0.0, default=0.0)
    duration_sec: float = Field(ge=0.0, default=0.0)
    unilateral: bool = False
    is_bodyweight: bool = False
    bodyweight_factor: float = Field(ge=0.0, le=2.0, default=0.0)
    rir: float | None = Field(default=None, ge=0.0, le=10.0)
    ri: float | None = Field(default=None, ge=0.0, le=100.0)
    movement_pattern_8: str | None = None
    hamstring_locus: Literal["none", "proximal_hip_hinge", "distal_knee_flexion", "both"] = "none"


class AthleteProfile(BaseModel):
    athlete_id: str = "athlete_1"
    sex: Sex = Sex.MALE
    age: int = Field(ge=10, le=100, default=30)
    body_mass_kg: float = Field(gt=20.0, le=250.0, default=70.0)
    height_cm: float | None = Field(default=None, gt=100.0, le=240.0)
    hr_max_bpm: int | None = Field(default=None, ge=110, le=230)
    hr_rest_bpm: int = Field(ge=28, le=120, default=52)
    lthr_bpm: int | None = Field(default=None, ge=90, le=220)
    lt_pace_sec_per_km: float | None = Field(default=None, gt=120.0, le=900.0)
    ftp_w: float | None = Field(default=None, gt=30.0, le=800.0)
    vdot: float | None = Field(default=None, ge=20.0, le=85.0)
    mas_mps: float | None = None
    mss_mps: float | None = None
    training_level: TrainingLevel = TrainingLevel.INTERMEDIATE
    primary_goal: PrimaryGoal = PrimaryGoal.BODY_COMP_HEALTH
    available_equipment: tuple[str, ...] = ("NONE_BODYWEIGHT",)
    injury_flags: tuple[str, ...] = ()
    one_rm_estimates_kg: dict[str, float] = Field(default_factory=dict)
    is_adolescent: bool = False
    is_hypermobile: bool = False
    has_regular_strength_base_8w: bool = True
    menstrual_phase: Literal["follicular", "luteal", "menstrual"] | None = None


class WorkoutSessionLog(BaseModel):
    session_date: dt.date
    modality: SportModality = SportModality.RUNNING
    duration_min: float = Field(ge=0.0, default=0.0)
    avg_hr_bpm: float | None = None
    hr_samples: list[HrSample] = Field(default_factory=list)
    hr_zone_minutes: dict[int, float] = Field(default_factory=dict)
    normalized_power_w: float | None = None
    srpe: float | None = Field(default=None, ge=0.0, le=10.0)
    strength_sets: list[StrengthSetInput] = Field(default_factory=list)
    mets: float | None = None
    trimp_scale_mode: Literal["morton_1990", "mcguigan_simplified"] = "mcguigan_simplified"


class WellnessInput(BaseModel):
    fatigue_1_to_7: float = Field(ge=1.0, le=7.0, default=3.0)
    stress_1_to_7: float = Field(ge=1.0, le=7.0, default=3.0)
    soreness_1_to_7: float = Field(ge=1.0, le=7.0, default=3.0)
    sleep_quality_1_to_7: float = Field(ge=1.0, le=7.0, default=5.0)

    @property
    def hooper_positive_sum(self) -> float:
        # 统一越高越好（4–28）：疲劳/压力/酸痛反向映射
        return (
            (8.0 - self.fatigue_1_to_7)
            + (8.0 - self.stress_1_to_7)
            + (8.0 - self.soreness_1_to_7)
            + self.sleep_quality_1_to_7
        )


class DailyTelemetry(BaseModel):
    telemetry_date: dt.date
    ln_rmssd: float | None = None
    rmssd_ms: float | None = None
    rhr_bpm: float | None = None
    sleep_hours: float | None = None
    sleep_score: float | None = None
    body_battery_morning: float | None = None
    wellness: WellnessInput | None = None
    hr_ex_bpm: float | None = None
    hr_ex_baseline_bpm: float | None = None
    sj_20pct_1rm_peak_velocity_ms: float | None = None
    sj_baseline_3d_velocity_ms: float | None = None
    testosterone_cortisol_ratio_change_pct: float | None = None
    sprint_velocity_change_pct: float | None = None
    ferritin_ng_ml: float | None = None
    # P0 / 情境字段（宿主管线不传入，核心内核保留）
    is_ill: bool = False
    acute_pain_score_0_10: float = 0.0
    nerve_or_pinch_red_flag: bool = False
    acute_soft_tissue_injury_hours_ago: float | None = None
    long_haul_flight_in_hours: float | None = None


class EnvironmentInput(BaseModel):
    ambient_temp_c: float | None = None
    wbgt_c: float | None = None
    humidity_pct: float | None = None
    wind_chill_c: float | None = None
    wind_mps: float | None = None
    is_rain: bool = False
    is_snow: bool = False
    precip_mm: float | None = None
    altitude_m: float = 0.0
    heat_acclimatization_days: int = 14
    altitude_acclimatization_days: int = 14


class EnvironmentAdjustment(BaseModel):
    heat_risk: HeatRisk = HeatRisk.NORMAL
    cold_risk: ColdRisk = ColdRisk.NORMAL
    altitude_zone: AltitudeZone = AltitudeZone.SEA_LEVEL
    pace_power_multiplier: float = 1.0
    volume_multiplier: float = 1.0
    vo2max_altitude_factor: float = 1.0
    lambert_hr_drift_bpm: tuple[int, int] = (0, 0)
    warm_up_extension_min: int = 0
    rest_interval_multiplier: float = 1.0
    switch_to_hr_rpe_anchor: bool = False
    cancel_outdoor_tempo_interval: bool = False
    force_indoor_cardio: bool = False
    intensity_cap_zone: str | None = None
    advisories: list[str] = Field(default_factory=list)


class ReadinessState(BaseModel):
    score: float
    zone: ReadinessZone
    data_tier: DataTier
    volume_multiplier: float
    intensity_cap: str
    ot_classification: OtClassification = OtClassification.NONE
    parasympathetic_saturation: bool = False
    velocity_drop_triggered: bool = False
    velocity_boost_triggered: bool = False
    intensity_anchor: str = "HR / Pace"
    notes: list[str] = Field(default_factory=list)


class RecoveryProtocol(BaseModel):
    priority_level: Literal["standard", "enhanced", "mandatory_rest"] = "standard"
    active_recovery_advice: str = ""
    nutrition_cho_g_per_kg: str = "5-7 g/kg/day"
    nutrition_protein_g_per_kg: str = "1.7-2.2 g/kg/day"
    post_workout_timing_note: str = ""
    sleep_target_hours: str = "7-9 h"
    physical_modalities: list[str] = Field(default_factory=list)
    contraindications: list[str] = Field(default_factory=list)


class ArbitrationResult(BaseModel):
    highest_priority: Literal["P0", "P1", "P2", "P3", "P4"]
    volume_multiplier: float
    pace_power_multiplier: float = 1.0
    intensity_cap: str | None = None
    force_indoor_cardio: bool = False
    allow_stretching: bool = True
    blocked_modalities: list[str] = Field(default_factory=list)
    recommended_order: str | None = None
    arbitration_notes: list[str] = Field(default_factory=list)
    recovery_protocol: RecoveryProtocol = Field(default_factory=RecoveryProtocol)
    main_blocks_cleared: bool = False
    mobility_dose_sec_per_side: int | None = None


class PrescribedExercise(BaseModel):
    order: int
    exercise_id: str
    name: str
    modality: SportModality
    sets: int
    reps_or_duration: str
    intensity_target: str
    rest_sec: int
    rest_type: Literal["passive", "active"]
    tempo: str | None = None
    load_progression_note: str | None = None
    coaching_cues: list[str] = Field(default_factory=list)


class DailyPrescription(BaseModel):
    athlete_id: str
    target_date: dt.date
    data_tier_used: DataTier
    readiness_score: float
    readiness_zone: ReadinessZone
    environment_adjustment: EnvironmentAdjustment
    periodization_phase: str
    session_title: str
    primary_modality: SportModality
    estimated_duration_min: int
    estimated_gross_kcal: float | None = None
    target_srpe: float
    volume_multiplier_applied: float
    arbitration_notes: list[str] = Field(default_factory=list)
    warm_up: list[PrescribedExercise] = Field(default_factory=list)
    main_blocks: list[PrescribedExercise] = Field(default_factory=list)
    cool_down: list[PrescribedExercise] = Field(default_factory=list)
    recovery_protocol: RecoveryProtocol = Field(default_factory=RecoveryProtocol)


class MetabolicCalcInput(BaseModel):
    modality: Literal["walking", "running", "leg_cycling", "arm_cycling", "stepping"]
    body_mass_kg: float = Field(gt=20.0)
    speed_m_per_min: float | None = None
    grade_decimal: float = 0.0
    work_rate_watts: float | None = None
    stepping_freq_per_min: float | None = None
    step_height_m: float | None = None


class MetabolicCalcOutput(BaseModel):
    gross_vo2_ml_kg_min: float
    net_vo2_ml_kg_min: float
    mets: float
    gross_kcal_per_min: float
    net_kcal_per_min: float
    within_validity_range: bool
    note: str = ""


class FitnessAssessmentInput(BaseModel):
    sex: Sex = Sex.MALE
    age: int = Field(ge=20, le=79, default=35)
    body_mass_kg: float = 70.0
    run_1_5mi_time_min: float | None = None
    cooper_12min_distance_m: float | None = None
    balke_15min_distance_m: float | None = None
    rockport_1mi_time_min: float | None = None
    rockport_end_hr_bpm: float | None = None
    measured_vo2max: float | None = None


class FitnessNormResult(BaseModel):
    vo2max_ml_kg_min: float
    crf_classification: str
    percentile_band: str
    method: str
