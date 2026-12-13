"""硬性环境约束（纯函数、无 IO，优先级高于季节策略）。

规则：雨雪或气温 < 5°C → 硬性户外改室内；气温 > 30°C → 非硬性高温建议；
天气不可用 → 不编造、不放宽安全阈值。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

TEMP_LOW_C = 5.0  # 低于此温度 → 硬性户外改室内
TEMP_HIGH_STOP_OUTDOOR = 30.0  # 高于此温度 → 建议避开正午、降低强度（非硬拦截）


class ConstraintKind(StrEnum):
    RAIN_SNOW_INDOOR = "rainSnowIndoor"
    TEMP_LOW_INDOOR = "tempLowIndoor"
    WEATHER_UNAVAILABLE = "weatherUnavailable"
    TEMP_HIGH_ADVISORY = "tempHighAdvisory"


@dataclass(slots=True, frozen=True)
class EnvironmentConstraint:
    """单条环境约束判定结果。"""

    kind: ConstraintKind
    hard: bool
    reason: str
    force_indoor: bool = False


@dataclass(slots=True, frozen=True)
class EnvironmentDecision:
    """环境约束汇总（进入计划生成与报告）。"""

    constraints: tuple[EnvironmentConstraint, ...] = ()
    weather_available: bool = True

    @property
    def indoor_required(self) -> bool:
        """是否存在强制室内（硬性）约束。"""
        return any(c.hard and c.force_indoor for c in self.constraints)

    @property
    def hard_reasons(self) -> list[str]:
        return [c.reason for c in self.constraints if c.hard]

    @property
    def advisory_reasons(self) -> list[str]:
        return [c.reason for c in self.constraints if not c.hard]


def evaluate_environment(
    *,
    temp_c: float | None,
    is_rain: bool = False,
    is_snow: bool = False,
    weather_available: bool = True,
) -> EnvironmentDecision:
    """施加硬性环境约束（纯函数）。"""
    if not weather_available:
        return EnvironmentDecision(
            (
                EnvironmentConstraint(
                    ConstraintKind.WEATHER_UNAVAILABLE, False,
                    "天气数据不可用：不编造、不放宽安全阈值；户外安排需谨慎并临近确认", False,
                ),
            ),
            weather_available=False,
        )

    constraints: list[EnvironmentConstraint] = []
    if is_rain or is_snow:
        cond = "降雪" if is_snow else "降雨"
        constraints.append(
            EnvironmentConstraint(
                ConstraintKind.RAIN_SNOW_INDOOR, True,
                f"{cond}：硬性约束 → 户外改室内（§4.6）", True,
            )
        )
    if temp_c is not None and temp_c < TEMP_LOW_C:
        constraints.append(
            EnvironmentConstraint(
                ConstraintKind.TEMP_LOW_INDOOR, True,
                f"气温 {temp_c:g}°C < {TEMP_LOW_C:g}°C：硬性约束 → 户外改室内（§4.6）", True,
            )
        )
    if temp_c is not None and temp_c > TEMP_HIGH_STOP_OUTDOOR:
        constraints.append(
            EnvironmentConstraint(
                ConstraintKind.TEMP_HIGH_ADVISORY, False,
                f"气温 {temp_c:g}°C 偏高：建议避开正午、降低强度（建议性）", False,
            )
        )
    return EnvironmentDecision(tuple(constraints), weather_available=True)
