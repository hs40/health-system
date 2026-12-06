"""季节策略引擎（v4.0 并行整合中的季节性依序演进，纯函数、无 IO）。

设计原则：
- **纯函数、无 IO**：季节 → 策略与 5 目标动态权重，可复现、可单测、可历史回放。
- **每周必保三模块**：有氧、力量/核心、柔韧拉伸任何季节不缺席；四季只调节内部权重与环境模态。
- **柔韧度全年恒定 ``0.18``**，四季 5 目标权重算术均值严格还原全年度基准：
  ``(0.35, 0.25, 0.18, 0.12, 0.10)``。
- **硬性环境约束不在本模块**（见 ``domain/environment_rules.py``）：雨雪 / <5°C → 室内优先级更高。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum

from app.domain.training_profile import DEFAULT_GOAL_PRIORITIES, DEFAULT_GOAL_WEIGHTS


class Season(StrEnum):
    """四季 + 过渡期（换季）。"""

    SPRING = "spring"
    SUMMER = "summer"
    AUTUMN = "autumn"
    WINTER = "winter"
    TRANSITIONAL = "transitional"


_SPRING_MONTHS = (3, 4, 5)
_SUMMER_MONTHS = (6, 7, 8)
_AUTUMN_MONTHS = (9, 10, 11)
_WINTER_MONTHS = (12, 1, 2)

SEASON_GOAL_WEIGHTS: dict[Season, dict[str, float]] = {
    Season.WINTER: {
        "cardio": 0.22,
        "fatLossMuscle": 0.26,
        "flexibility": 0.18,
        "muscleEndurance": 0.16,
        "maxStrength": 0.18,
    },
    Season.SPRING: {
        "cardio": 0.34,
        "fatLossMuscle": 0.25,
        "flexibility": 0.18,
        "muscleEndurance": 0.13,
        "maxStrength": 0.10,
    },
    Season.SUMMER: {
        "cardio": 0.38,
        "fatLossMuscle": 0.26,
        "flexibility": 0.18,
        "muscleEndurance": 0.11,
        "maxStrength": 0.07,
    },
    Season.AUTUMN: {
        "cardio": 0.46,
        "fatLossMuscle": 0.23,
        "flexibility": 0.18,
        "muscleEndurance": 0.08,
        "maxStrength": 0.05,
    },
    Season.TRANSITIONAL: dict(DEFAULT_GOAL_WEIGHTS),
}


def _priority_order(weights: dict[str, float]) -> tuple[str, ...]:
    rank = {k: i for i, k in enumerate(DEFAULT_GOAL_PRIORITIES)}
    return tuple(sorted(weights.keys(), key=lambda k: (-weights[k], rank.get(k, 99))))


@dataclass(slots=True, frozen=True)
class SeasonPolicy:
    """季节策略内容（v4.0 五大目标动态权重）。"""

    season: str
    focus: str
    endurance_ratio: float | None = None
    strength_ratio: float | None = None
    recovery_ratio: float | None = None
    goal_weights: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_GOAL_WEIGHTS))
    long_term_priority: tuple[str, ...] = DEFAULT_GOAL_PRIORITIES
    limitations: tuple[str, ...] = field(default_factory=tuple)
    rationale: str = ""
    version: str = "season-1.0.0"


def infer_season(on_date: date, *, override: Season | None = None) -> Season:
    """由日期推断季节（北半球气象季节）；允许显式覆盖。"""
    if override is not None:
        return override
    m = on_date.month
    if m in _SPRING_MONTHS:
        return Season.SPRING
    if m in _SUMMER_MONTHS:
        return Season.SUMMER
    if m in _AUTUMN_MONTHS:
        return Season.AUTUMN
    if m in _WINTER_MONTHS:
        return Season.WINTER
    return Season.TRANSITIONAL


_POLICIES: dict[Season, SeasonPolicy] = {
    Season.SPRING: SeasonPolicy(
        season=Season.SPRING.value,
        focus="气温回暖：渐复户外跑与有氧底座，力量均衡过渡，柔韧恒定 18%",
        goal_weights=SEASON_GOAL_WEIGHTS[Season.SPRING],
        long_term_priority=_priority_order(SEASON_GOAL_WEIGHTS[Season.SPRING]),
        limitations=(
            "换季阶段气温波动大，注意 RAMP 动态热身与练后保暖",
            "户外跑量回升严格控制周增幅 <=10%，避免骤然加量",
        ),
        rationale="春季气温回升、日照变长，逐步将有氧迁回户外路面并重建有氧底座。",
    ),
    Season.SUMMER: SeasonPolicy(
        season=Season.SUMMER.value,
        focus="心肺优先：控强避暑（早晚或室内有氧），减脂保肌，降低高消耗力量权重",
        goal_weights=SEASON_GOAL_WEIGHTS[Season.SUMMER],
        long_term_priority=_priority_order(SEASON_GOAL_WEIGHTS[Season.SUMMER]),
        limitations=(
            "高温高湿：避开正午时段，优先按心率区间（HR Zone）控强并强化含钠补水",
            "遇高 WBGT 或极端湿热时切换无器械室内有氧",
        ),
        rationale="夏季心肺权重升至 0.38，控制力量总耗能并防范热应激。",
    ),
    Season.AUTUMN: SeasonPolicy(
        season=Season.AUTUMN.value,
        focus="黄金窗口冲心肺：强化阈值/VO2max，力量精简为低耗高质维持（2 组保质）",
        goal_weights=SEASON_GOAL_WEIGHTS[Season.AUTUMN],
        long_term_priority=_priority_order(SEASON_GOAL_WEIGHTS[Season.AUTUMN]),
        limitations=(
            "秋季干爽适合冲击心肺能力，但昼夜温差大，练后及时更换干爽衣物",
            "高强度（Z4+Z5）严格控制在周跑量 15% 以内、每周 <=2 次",
        ),
        rationale="秋季气候最宜人，心肺权重达全年峰值 0.46，力量转为最低有效维持量。",
    ),
    Season.WINTER: SeasonPolicy(
        season=Season.WINTER.value,
        focus="室内力量蓄能、心肺保底：重力量/单杠/减脂核心，无器械室内有氧+暖阳 Z2 跑",
        endurance_ratio=None,
        strength_ratio=None,
        recovery_ratio=None,
        goal_weights=SEASON_GOAL_WEIGHTS[Season.WINTER],
        long_term_priority=_priority_order(SEASON_GOAL_WEIGHTS[Season.WINTER]),
        limitations=(
            "低温/雨雪：户外受硬性环境约束限制时切换 5 档无器械室内有氧（禁单车/跑步机）",
            "冬季力量与单杠比重上升，仍必须严格遵守 19:30 前完课与禁连续两天力量",
        ),
        rationale="冬季低温下向室内力量、引体单杠与减脂增肌倾斜，同时每周保留 2 次心肺保底。",
    ),
    Season.TRANSITIONAL: SeasonPolicy(
        season=Season.TRANSITIONAL.value,
        focus="W13 季节过渡周：积极性补偿恢复（45–50% 负荷），强化全面柔韧再生并平滑换季",
        goal_weights=SEASON_GOAL_WEIGHTS[Season.TRANSITIONAL],
        long_term_priority=_priority_order(SEASON_GOAL_WEIGHTS[Season.TRANSITIONAL]),
        limitations=(
            "过渡周严禁完全躺平停训，保持轻快 Z1-Z2 与 2 组维持力量消散累积疲劳",
        ),
        rationale="季末 W13 积极过渡周：清零 TSB 负压，为下一季节权重与环境模态做预热衔接。",
    ),
}


def build_season_policy(
    on_date: date,
    *,
    version: str | None = None,
    override: Season | None = None,
) -> SeasonPolicy:
    """按日期（可覆盖）构建季节策略（纯函数）。"""
    season = infer_season(on_date, override=override)
    base = _POLICIES[season]
    if version is None or version == base.version:
        return base
    return SeasonPolicy(
        season=base.season,
        focus=base.focus,
        endurance_ratio=base.endurance_ratio,
        strength_ratio=base.strength_ratio,
        recovery_ratio=base.recovery_ratio,
        goal_weights=dict(base.goal_weights),
        long_term_priority=base.long_term_priority,
        limitations=base.limitations,
        rationale=base.rationale,
        version=version,
    )


get_season_policy = build_season_policy


def season_weights_for(
    on_date: date, *, override: Season | None = None
) -> dict[str, float]:
    """返回指定日期对应季节的 5 大目标权重字典拷贝。"""
    return dict(build_season_policy(on_date, override=override).goal_weights)
