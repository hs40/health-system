"""季节策略引擎（纯函数、无 IO）。"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date
from enum import StrEnum

from app.domain.training_profile import DEFAULT_GOAL_PRIORITIES, DEFAULT_GOAL_WEIGHTS


class Season(StrEnum):
    SPRING = "spring"
    SUMMER = "summer"
    AUTUMN = "autumn"
    WINTER = "winter"
    TRANSITIONAL = "transitional"


_QUARTER_SEASONS = (Season.WINTER, Season.SPRING, Season.SUMMER, Season.AUTUMN)
_WEIGHT_KEYS = ("cardio", "fatLossMuscle", "flexibility", "muscleEndurance", "maxStrength")
SEASON_GOAL_WEIGHTS: dict[Season, dict[str, float]] = {
    **{
        s: dict(zip(_WEIGHT_KEYS, vals, strict=True))
        for s, vals in (
            (Season.WINTER, (0.22, 0.26, 0.18, 0.16, 0.18)),
            (Season.SPRING, (0.34, 0.25, 0.18, 0.13, 0.10)),
            (Season.SUMMER, (0.38, 0.26, 0.18, 0.11, 0.07)),
            (Season.AUTUMN, (0.46, 0.23, 0.18, 0.08, 0.05)),
        )
    },
    Season.TRANSITIONAL: dict(DEFAULT_GOAL_WEIGHTS),
}
_RANK = {k: i for i, k in enumerate(DEFAULT_GOAL_PRIORITIES)}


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
    """由日期推断北半球气象季节；允许显式覆盖。"""
    return override if override is not None else _QUARTER_SEASONS[(on_date.month % 12) // 3]


_POLICY_COPY: dict[Season, tuple[str, tuple[str, ...], str]] = {
    Season.SPRING: (
        "气温回暖：渐复户外跑与有氧底座，力量均衡过渡，柔韧恒定 18%",
        ("换季阶段气温波动大，注意 RAMP 动态热身与练后保暖",
         "户外跑量回升严格控制周增幅 <=10%，避免骤然加量"),
        "春季气温回升、日照变长，逐步将有氧迁回户外路面并重建有氧底座。",
    ),
    Season.SUMMER: (
        "心肺优先：控强避暑（早晚或室内有氧），减脂保肌，降低高消耗力量权重",
        ("高温高湿：避开正午时段，优先按心率区间（HR Zone）控强并强化含钠补水",
         "遇高 WBGT 或极端湿热时切换无器械室内有氧"),
        "夏季心肺权重升至 0.38，控制力量总耗能并防范热应激。",
    ),
    Season.AUTUMN: (
        "黄金窗口冲心肺：强化阈值/VO2max，力量精简为低耗高质维持（2 组保质）",
        ("秋季干爽适合冲击心肺能力，但昼夜温差大，练后及时更换干爽衣物",
         "高强度（Z4+Z5）严格控制在周跑量 15% 以内、每周 <=2 次"),
        "秋季气候最宜人，心肺权重达全年峰值 0.46，力量转为最低有效维持量。",
    ),
    Season.WINTER: (
        "室内力量蓄能、心肺保底：重力量/单杠/减脂核心，无器械室内有氧+暖阳 Z2 跑",
        ("低温/雨雪：户外受硬性环境约束限制时切换 5 档无器械室内有氧（禁单车/跑步机）",
         "冬季力量与单杠比重上升，建议尽量安排在 19:30 前完成以利睡眠，并继续禁止连续两天力量"),
        "冬季低温下向室内力量、引体单杠与减脂增肌倾斜，同时每周保留 2 次心肺保底。",
    ),
    Season.TRANSITIONAL: (
        "W13 季节过渡周：积极性补偿恢复（45–50% 负荷），强化全面柔韧再生并平滑换季",
        ("过渡周严禁完全躺平停训，保持轻快 Z1-Z2 与 2 组维持力量消散累积疲劳",),
        "季末 W13 积极过渡周：清零 TSB 负压，为下一季节权重与环境模态做预热衔接。",
    ),
}
_POLICIES: dict[Season, SeasonPolicy] = {
    s: SeasonPolicy(
        season=s.value, focus=focus, goal_weights=(gw := SEASON_GOAL_WEIGHTS[s]),
        long_term_priority=tuple(sorted(gw, key=lambda k: (-gw[k], _RANK.get(k, 99)))),
        limitations=limits, rationale=rationale,
    )
    for s, (focus, limits, rationale) in _POLICY_COPY.items()
}


def build_season_policy(
    on_date: date, *, version: str | None = None, override: Season | None = None,
) -> SeasonPolicy:
    """按日期（可覆盖）构建季节策略（纯函数）。"""
    base = _POLICIES[infer_season(on_date, override=override)]
    if version is None or version == base.version:
        return base
    return replace(base, goal_weights=dict(base.goal_weights), version=version)


get_season_policy = build_season_policy


def season_weights_for(on_date: date, *, override: Season | None = None) -> dict[str, float]:
    """返回指定日期对应季节的 5 大目标权重字典拷贝。"""
    return dict(build_season_policy(on_date, override=override).goal_weights)
