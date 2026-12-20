"""S3 HIIT 与有氧专项数据契约与 <90s / >100% MAS 禁用心率控强护栏。"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from sse_specialized.contracts import GuardrailViolationError


class HIITWeapon(StrEnum):
    LONG_HIIT = "LONG_HIIT"
    SHORT_HIIT = "SHORT_HIIT"
    RST = "RST"
    SIT = "SIT"
    RACE_PACE = "RACE_PACE"
    GBHIIT = "GBHIIT"


class HIITType(StrEnum):
    TYPE_1_AEROBIC = "Type_1"
    TYPE_2_AEROBIC_NM = "Type_2"
    TYPE_3_AEROBIC_AN = "Type_3"
    TYPE_4_AEROBIC_AN_NM = "Type_4"
    TYPE_5_ANAEROBIC_NM = "Type_5"
    TYPE_6_NM_TECH = "Type_6"


HIITModality = Literal[
    "running",
    "treadmill",
    "power_bike",
    "rower",
    "swimming",
    "skierg",
    "home_no_equipment",
]


class HIITPhysioProfile(BaseModel):
    six_min_run_distance_m: float | None = Field(None, gt=400.0)
    mas_mps: float | None = Field(None, gt=1.0, le=8.0)
    mss_mps: float | None = Field(None, gt=2.0, le=12.5)
    ift_30_15_v_kmh: float | None = Field(None, gt=10.0, le=26.0)
    map_w: float | None = Field(None, gt=80.0, le=800.0)
    cp_w: float | None = Field(None, gt=50.0, le=600.0)
    w_prime_j: float | None = Field(None, gt=0.0)
    cs_mps: float | None = Field(None, gt=1.0)
    d_prime_m: float | None = Field(None, gt=0.0)
    css_sec_per_100m: float | None = Field(None, gt=40.0, le=300.0)
    hr_max_bpm: int | None = Field(None, ge=130, le=220)


class HIITPrescriptionRequest(BaseModel):
    profile: HIITPhysioProfile
    modality: HIITModality = "running"
    hiit_type: HIITType = HIITType.TYPE_1_AEROBIC
    weapon: HIITWeapon | str = HIITWeapon.SHORT_HIIT
    work_sec: int = Field(30, ge=4, le=1800)
    intensity_pct_mas: float = Field(105.0, ge=60.0, le=250.0)
    intensity_anchor: Literal["PACE_SPEED", "POWER", "PCT_MAS", "RPE", "HR"] = "PCT_MAS"
    target_hr_zone: str | None = None
    relief_sec: int = Field(30, ge=0, le=600)
    relief_trigger_mode: Literal["fixed_time", "hr_drop_threshold", "passive_recovery"] = (
        "fixed_time"
    )
    sets_count: int = Field(2, ge=1, le=6)
    reps_per_set: int = Field(8, ge=1, le=24)
    between_set_rest_sec: int = Field(180, ge=0, le=600)
    has_strength_in_next_24h: bool = False
    hours_since_long_flight: float | None = Field(None, ge=0.0)
    days_to_race: int | None = Field(None, ge=0)
    home_no_cardio_machines: bool | None = None

    @model_validator(mode="after")
    def enforce_hiit_safety_and_hr_guardrails(self) -> HIITPrescriptionRequest:
        if str(self.weapon).upper() == "GBHIIT":
            raise GuardrailViolationError(
                "HIIT-GBHIIT-FORBIDDEN",
                "禁用游戏化随机间歇（GBHIIT）：无法控制时间-强度生理剂量，请改用 Type 1-5。",
                safe_fallback={"weapon": "SHORT_HIIT"},
            )
        if self.relief_trigger_mode == "hr_drop_threshold":
            raise GuardrailViolationError(
                "HIIT-HR-DROP-FORBIDDEN",
                "禁用固定心率下降至某阈值（如 120-130 bpm）作为间歇触发门限，应采用固定时间间歇。",
                safe_fallback={"relief_trigger_mode": "fixed_time"},
            )
        if (self.work_sec < 90 or self.intensity_pct_mas > 100.0) and (
            self.intensity_anchor == "HR" or self.target_hr_zone is not None
        ):
            raise GuardrailViolationError(
                "HIIT-SHORT-NO-HR",
                (
                    f"单段时长 {self.work_sec}s (<90s) 或强度 {self.intensity_pct_mas:.1f}% MAS "
                    "(>100% MAS) 受心率动力学延迟影响，绝对禁止使用心率区/HR 锚定控强！"
                ),
                safe_fallback={"intensity_anchor": "PCT_MAS", "target_hr_zone": None},
            )
        return self


class HIITSessionPrescription(BaseModel):
    modality: HIITModality
    hiit_type: HIITType
    weapon: HIITWeapon
    work_sec: int
    work_intensity_note: str
    intensity_pct_mas: float
    relief_sec: int
    relief_intensity_note: str
    relief_trigger_mode: str
    sets_count: int
    reps_per_set: int
    between_set_rest_sec: int
    total_work_min: float
    target_time_at_vo2max_min: float
    hr_anchor_allowed: bool
    warnings: list[str] = Field(default_factory=list)
    ergometer_details: dict[str, object] = Field(default_factory=dict)
