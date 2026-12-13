"""训练负荷域 —— 活动分值按日汇总（先各自标准化，再按类型与总分求和，不封顶）。"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict

from app.domain.load.types import DailyLoad, StandardScore


def aggregate(
    scores: list[StandardScore],
    date: dt.date,
    *,
    hrss_load: float | None = None,
    iwvl_load: float | None = None,
    estimated_srpe: float | None = None,
    effective_hard_sets: dict[str, float] | None = None,
    aerobic_efficiency: float | None = None,
    decoupling_pct: float | None = None,
) -> DailyLoad:
    by_sport: dict[str, float] = defaultdict(float)
    contributions: list[StandardScore] = []
    not_computable: list[StandardScore] = []
    for s in scores:
        if s.computed:
            by_sport[s.sport] += s.score
            contributions.append(s)
        else:
            not_computable.append(s)
    return DailyLoad(
        date=date,
        by_sport={k: round(v, 4) for k, v in sorted(by_sport.items())},
        total=round(sum(by_sport.values()), 4),
        contributions=tuple(contributions),
        not_computable=tuple(not_computable),
        hrss_load=hrss_load,
        iwvl_load=iwvl_load,
        estimated_srpe=estimated_srpe,
        effective_hard_sets=dict(effective_hard_sets or {}),
        aerobic_efficiency=aerobic_efficiency,
        decoupling_pct=decoupling_pct,
    )


def aggregate_many(scores_by_date: dict[dt.date, list[StandardScore]]) -> dict[dt.date, DailyLoad]:
    return {d: aggregate(items, d) for d, items in sorted(scores_by_date.items())}
