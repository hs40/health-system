"""个人运动画像与 5 大训练目标优先级（纯数据与纯函数，无 IO）。

严格按用户确认的优先级排序：
1. ``cardio``          提高心肺功能（最高优先级）
2. ``fatLossMuscle``   减脂增肌
3. ``flexibility``     提高柔韧度
4. ``muscleEndurance`` 提高肌肉耐力
5. ``maxStrength``     提高最大力量
"""

from __future__ import annotations

from dataclasses import dataclass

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


@dataclass(frozen=True, slots=True)
class TrainingProfile:
    """个人运动画像与器械/时间/心率约束。"""

    max_hr: int = hr_mod.MAX_HR
    rest_hr: int = hr_mod.REST_HR_BASELINE
    dumbbell_weights_kg: tuple[float, ...] = (2.5, 3.0, 4.0, 5.5, 6.5, 7.0, 8.0, 9.5)
    dumbbell_is_pair: bool = True
    weekly_days_min: int = 4
    weekly_days_max: int = 5
    session_min_minutes: int = 40
    session_max_minutes: int = 60
    injury_history: str = "无旧伤"
    goal_priorities: tuple[str, ...] = DEFAULT_GOAL_PRIORITIES


def hr_zones_for(profile: TrainingProfile) -> tuple[hr_mod.ZoneBand, ...]:
    """按画像心率参数生成 Karvonen 五区（整数 bpm，连续不重叠）。"""
    return hr_mod.build_zones(profile.max_hr, profile.rest_hr)


def zone_bounds(
    zone_name: str | None, profile: TrainingProfile | None = None
) -> tuple[int, int] | None:
    """取指定区间（Z1–Z5）的 ``(low_bpm, high_bpm)``。"""
    if not zone_name:
        return None
    z_upper = zone_name.strip().upper()
    prof = profile or TrainingProfile()
    for z in hr_zones_for(prof):
        if z.name == z_upper:
            return z.low_bpm, z.high_bpm
    return None
