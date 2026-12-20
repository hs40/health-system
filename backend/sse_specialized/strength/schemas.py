"""S2 力量专项引擎数据契约（SPST / SS3 / CC1-2 / Contreras / YAYOG）。"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from sse_specialized.contracts import GuardrailViolationError


class VBTGoal(StrEnum):
    POWER = "power"
    MAX_STRENGTH = "max_strength"
    HYPERTROPHY = "hypertrophy"


class SPSTBiomechRequest(BaseModel):
    peak_force_n: float = Field(..., gt=0.0)
    force_at_200ms_n: float = Field(..., ge=0.0)
    time_to_peak_ms: float = Field(400.0, gt=0.0)
    force_0_50ms_n: float = Field(0.0, ge=0.0)
    max_rfd_n_per_s: float = Field(0.0, ge=0.0)
    body_mass_kg: float = Field(70.0, gt=20.0)
    f0_max_force_n: float | None = Field(None, gt=0.0)
    v0_max_velocity_mps: float | None = Field(None, gt=0.0)
    mean_concentric_vel_mps: float | None = Field(None, ge=0.0)
    first_rep_vel_mps: float | None = Field(None, gt=0.0)
    vbt_goal: VBTGoal = VBTGoal.POWER
    torso_flexion_deg: float = Field(15.0, ge=0.0, le=120.0)
    external_load_kg: float = Field(0.0, ge=0.0)
    use_belt: bool = True
    valsalva_iap: bool = True
    left_limb_metric: float | None = Field(None, ge=0.0)
    right_limb_metric: float | None = Field(None, ge=0.0)
    hq_ratio_pct: float | None = Field(None, ge=0.0, le=200.0)
    single_leg_hop_diff_cm: float | None = Field(None, ge=0.0)


class SPSTBiomechReport(BaseModel):
    esd_pct: float
    has_esd_deficit: bool
    esd_recommendation: str
    ies_n_per_s_per_kg: float
    allometric_peak_force: float
    hill_optimal_force_n: float | None = None
    hill_optimal_vel_mps: float | None = None
    hill_max_power_w: float | None = None
    vbt_loss_pct: float | None = None
    vbt_should_stop: bool = False
    vbt_stop_reason: str | None = None
    l3_compression_n: float
    l3_shear_n: float
    iap_protection_active: bool
    limb_asymmetry_pct: float | None = None
    alert_codes: list[str] = Field(default_factory=list)


class BarbellExercise(StrEnum):
    SQUAT = "squat"
    BENCH_PRESS = "bench_press"
    DEADLIFT = "deadlift"
    OVERHEAD_PRESS = "overhead_press"
    POWER_CLEAN = "power_clean"


class BarbellNLPStateInput(BaseModel):
    exercise: BarbellExercise
    working_weight_kg: float = Field(..., ge=20.0, le=500.0)
    reps_per_set: int = Field(5, ge=1, le=20)
    sets: int = Field(3, ge=1, le=10)
    consecutive_stalls: int = Field(0, ge=0)
    deadlift_stalled: bool = False
    chinup_alternation_active: bool = False
    light_squat_midweek: bool = False
    thumbless_grip: bool = False
    goodmorning_weight_kg: float | None = Field(None, ge=0.0)
    squat_1rm_or_work_kg: float | None = Field(None, gt=0.0)
    fault_codes: list[str] = Field(default_factory=list)
    completed_all_reps: bool = True

    @model_validator(mode="after")
    def enforce_ss3_hardware_guardrails(self) -> BarbellNLPStateInput:
        if self.thumbless_grip and self.exercise is BarbellExercise.BENCH_PRESS:
            raise GuardrailViolationError(
                "BP_01",
                "卧推禁止无拇指半握（自杀握法 BP_01），请立即恢复全握并对齐腕关节。",
                safe_fallback="使用全握（Thumb wrapped around bar）",
            )
        if self.exercise is BarbellExercise.POWER_CLEAN and self.reps_per_set > 3:
            raise GuardrailViolationError(
                "PC_02",
                "爆发翻（Power Clean）单组超过 3 次会引发疲劳形变（PC_02），仅限 1–3 次/组。",
                safe_fallback="改为 5 组 × 3 次",
            )
        if self.goodmorning_weight_kg is not None and (
            self.goodmorning_weight_kg > 100.0
            or (
                self.squat_1rm_or_work_kg is not None
                and self.goodmorning_weight_kg > self.squat_1rm_or_work_kg * 0.35
            )
        ):
            raise GuardrailViolationError(
                "GM-CAP",
                "早安式体前屈负荷超过安全红线（>100 kg 或 >35% 深蹲重量），禁止继续加重。",
                safe_fallback="回退至深蹲重量的 30% 以下，并强化腰椎中立位",
            )
        return self


class BarbellNLPDirective(BaseModel):
    exercise: BarbellExercise
    nlp_phase: int
    next_weight_kg: float
    increment_kg: float
    micro_loading_active: bool
    nlp_completed: bool = False
    warmup_ladder: list[dict[str, float | int | str]]
    blocked: bool = False
    fault_diagnostics: list[dict[str, str]] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class PARCEvaluation(BaseModel):
    pain_free: bool
    form_perfect: bool
    rom_full: bool
    regularity_rate: float = Field(..., ge=0.0, le=1.0)
    confidence_ready: bool = True
    achieved_mastery_sets_reps: bool = True

    @property
    def can_upgrade(self) -> bool:
        return (
            self.pain_free
            and self.form_perfect
            and self.rom_full
            and self.regularity_rate >= 0.90
            and self.confidence_ready
            and self.achieved_mastery_sets_reps
        )

    @property
    def missing_criteria(self) -> list[str]:
        missing: list[str] = []
        if not self.pain_free:
            missing.append("pain_free")
        if not self.form_perfect:
            missing.append("form_perfect")
        if not self.rom_full:
            missing.append("rom_full")
        if self.regularity_rate < 0.90:
            missing.append("regularity_rate>=0.90")
        if not self.confidence_ready:
            missing.append("confidence_ready")
        if not self.achieved_mastery_sets_reps:
            missing.append("achieved_mastery_sets_reps")
        return missing


class BodyweightProgressionInput(BaseModel):
    chain: str
    target_step: int = Field(..., ge=1, le=10)
    parc: PARCEvaluation
    cc1_progress: dict[str, int] = Field(default_factory=dict)
    clutch_flag_sec: float = Field(0.0, ge=0.0)
    is_explosive_chain: bool = False
    is_timed_software: bool = False
    explosive_reps_per_set: int = Field(3, ge=1)
    explosive_sets: int = Field(4, ge=1)
    standing_rest_sec: int = Field(20, ge=0)
    selected_exercises: list[str] = Field(default_factory=list)


class BodyweightDirective(BaseModel):
    chain: str
    target_step: int
    can_upgrade: bool
    missing_criteria: list[str] = Field(default_factory=list)
    explosive_prescription: dict[str, int | str | bool] | None = None
    inter_side_rest_sec: int | None = None
    warnings: list[str] = Field(default_factory=list)


class YayogTier(StrEnum):
    BASIC = "basic"
    FIRST_CLASS = "first_class"
    MASTER_CLASS = "master_class"
    CHIEF_CLASS = "chief_class"


class YayogTimerMode(StrEnum):
    LADDER = "ladder"
    DENSITY_INTERVAL = "density_interval"
    SUPERSET = "superset"
    EMOM_LADDER = "emom_ladder"
    POWER_SET = "power_set"
    TABATA = "tabata"
    STAPPER = "stapper"
    AMRAP = "amrap"


class YayogGateTestInput(BaseModel):
    pushup_max: int = Field(0, ge=0)
    pullup_max: int = Field(0, ge=0)
    squat_max: int = Field(0, ge=0)
    plank_sec: int = Field(0, ge=0)
    # 2e 10 项准入兼容字段（可选）
    pushup_pause_2s: int | None = Field(None, ge=0)
    inverted_row: int | None = Field(None, ge=0)
    rear_lunge_pause_3s: int | None = Field(None, ge=0)
    one_arm_pushup_mid_thigh: int | None = Field(None, ge=0)
    pike_pushup: int | None = Field(None, ge=0)
    single_leg_rdl: int | None = Field(None, ge=0)
    door_pullup: int | None = Field(None, ge=0)
    handstand_pushup: int | None = Field(None, ge=0)
    pistol_squat: int | None = Field(None, ge=0)
    hanging_leg_raise: int | None = Field(None, ge=0)


class YayogPlanRequest(BaseModel):
    week_number: int = Field(..., ge=1, le=10)
    edition: Literal["1.0", "2.0"] = "2.0"
    tier: YayogTier | None = None
    gate_test: YayogGateTestInput | None = None
    logged_interval_sets: list[int] | None = None


class YayogDirective(BaseModel):
    tier: YayogTier
    edition: Literal["1.0", "2.0"]
    week_number: int
    periodization_mode: Literal["LP_4D", "DUP_5D"]
    ladder_duration_sec: int
    autoregulation_action: Literal["UPGRADE_VARIATION", "HOLD", "DOWNGRADE_VARIATION"] | None = None
    days: list[dict[str, object]]


class StructuralBalanceAuditReport(BaseModel):
    imbalanced_pairs: list[str]
    missing_hamstring_loci: list[str]
    warnings: list[str]
    inter_side_rest_sec: int | None = None
