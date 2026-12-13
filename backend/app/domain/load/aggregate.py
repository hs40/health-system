"""训练负荷域 —— 活动分值与双轨指标按日汇总。"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict

from app.domain.load.types import DailyLoad, StandardScore


def aggregate(
    scores: list[StandardScore],
    date: dt.date,
    *,
    hrss_load: float | None = None,
    aerobic_trimp: float | None = None,
    aerobic_hrss: float | None = None,
    aerobic_rtss: float | None = None,
    strength_volume_load_kg: float | None = None,
    strength_effective_sets: float | None = None,
    strength_pattern_sets: dict[str, float] | None = None,
    combined_calibrated_load: float | None = None,
    activity_temp_c: float | None = None,
    activity_humidity_pct: float | None = None,
    activity_wind_mps: float | None = None,
    activity_altitude_m: float | None = None,
    activity_wbgt_c: float | None = None,
    activity_temp_source: str | None = None,
    effective_hard_sets: dict[str, float] | None = None,
    aerobic_efficiency: float | None = None,
    decoupling_pct: float | None = None,
) -> DailyLoad:
    by_sport: dict[str, float] = defaultdict(float)
    contributions: list[StandardScore] = []
    not_computable: list[StandardScore] = []
    for s in scores:
        if s.computed:
            if s.score > 0:
                by_sport[s.sport] += s.score
            contributions.append(s)
        else:
            not_computable.append(s)
    total = round(sum(by_sport.values()), 4)
    return DailyLoad(
        date=date,
        by_sport={k: round(v, 4) for k, v in sorted(by_sport.items())},
        total=total,
        contributions=tuple(contributions),
        not_computable=tuple(not_computable),
        hrss_load=hrss_load,
        aerobic_trimp=aerobic_trimp,
        aerobic_hrss=aerobic_hrss,
        aerobic_rtss=aerobic_rtss,
        strength_volume_load_kg=strength_volume_load_kg,
        strength_effective_sets=strength_effective_sets,
        strength_pattern_sets=dict(strength_pattern_sets or {}),
        combined_calibrated_load=combined_calibrated_load,
        activity_temp_c=activity_temp_c,
        activity_humidity_pct=activity_humidity_pct,
        activity_wind_mps=activity_wind_mps,
        activity_altitude_m=activity_altitude_m,
        activity_wbgt_c=activity_wbgt_c,
        activity_temp_source=activity_temp_source,
        effective_hard_sets=dict(effective_hard_sets or {}),
        aerobic_efficiency=aerobic_efficiency,
        decoupling_pct=decoupling_pct,
    )


def aggregate_many(scores_by_date: dict[dt.date, list[StandardScore]]) -> dict[dt.date, DailyLoad]:
    return {d: aggregate(items, d) for d, items in sorted(scores_by_date.items())}
