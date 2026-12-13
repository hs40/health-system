"""个人运动画像与 5 大训练目标优先级（纯数据与纯函数，无 IO）。"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from app.domain.load import hr as hr_mod

DEFAULT_GOAL_PRIORITIES: tuple[str, ...] = (
    "cardio",
    "fatLossMuscle",
    "flexibility",
    "muscleEndurance",
    "maxStrength",
)
GOAL_LABELS: dict[str, str] = {
    "cardio": "提升心肺功能",
    "fatLossMuscle": "减脂增肌",
    "flexibility": "提高柔韧度",
    "muscleEndurance": "提高肌肉耐力",
    "maxStrength": "提高最大力量",
}
DEFAULT_GOAL_WEIGHTS: dict[str, float] = {
    "cardio": 0.35,
    "fatLossMuscle": 0.25,
    "flexibility": 0.18,
    "muscleEndurance": 0.12,
    "maxStrength": 0.10,
}


class EquipmentTier(StrEnum):
    TIER1_HOME = "tier1_home"
    TIER2_HOME_PLUS = "tier2_home_plus"
    TIER3_GYM = "tier3_gym"


@dataclass(frozen=True, slots=True)
class TrainingProfile:
    age: int = 40
    sex: str = "male"
    max_hr: int = hr_mod.MAX_HR
    rest_hr: int = hr_mod.REST_HR_BASELINE
    dumbbell_weights_kg: tuple[float, ...] = (2.5, 3.0, 4.0, 5.5, 6.5, 7.0, 8.0, 9.5)
    dumbbell_is_pair: bool = True
    equipment_tier: EquipmentTier = EquipmentTier.TIER1_HOME
    has_pullup_bar: bool = True
    pullup_stage: int = 1
    pullup_hang_sec: int = 25
    lthr_bpm: int | None = None
    lt_pace_sec_per_km: float | None = None
    vo2max_field: float | None = None
    weekly_days_min: int = 4
    weekly_days_max: int = 5
    session_min_minutes: int = 40
    session_max_minutes: int = 60
    injury_history: str = "无旧伤"
    goal_priorities: tuple[str, ...] = DEFAULT_GOAL_PRIORITIES


def effective_lthr_bpm(profile: TrainingProfile | None = None) -> int:
    """生效乳酸阈心率：实测校准优先，否则冷启动 ``HR_rest + 0.88 * HRR``。"""
    prof = profile or TrainingProfile()
    if prof.lthr_bpm is not None and prof.lthr_bpm > prof.rest_hr + 10:
        return int(prof.lthr_bpm)
    return int(round(prof.rest_hr + 0.88 * max(20, prof.max_hr - prof.rest_hr)))


def hr_zones_for(profile: TrainingProfile) -> tuple[hr_mod.ZoneBand, ...]:
    return hr_mod.build_zones(profile.max_hr, profile.rest_hr)


def zone_bounds(
    zone_name: str | None, profile: TrainingProfile | None = None
) -> tuple[int, int] | None:
    if not zone_name:
        return None
    target = zone_name.strip().upper()
    zones = hr_zones_for(profile or TrainingProfile())
    return next(((z.low_bpm, z.high_bpm) for z in zones if z.name == target), None)
