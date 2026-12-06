"""训练负荷域 —— 对外统一入口。

分层（需求 4.1，不得混淆）：

    Garmin 活动 payload
        ↓  sports.compute()        原始负荷（量纲随类型不同，不跨类型相加）
    RawLoad
        ↓  standardize.standardize()  标准化 0–100（参考负荷比值法）
    StandardScore
        ↓  aggregate.aggregate()      类型日累计 → 每日总负荷
    DailyLoad
        ↓  acwr.acwr_series()          EWMA τ=7/28
    AcwrState

调用方**只需要** ``compute_day()`` 与 ``acwr_for()``，不应自行拼装中间步骤。
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from typing import Any

from app.domain.load import acwr as acwr_mod
from app.domain.load import aggregate as agg_mod
from app.domain.load import hr as hr_mod
from app.domain.load import sports
from app.domain.load import standardize as std_mod
from app.domain.load.acwr import ACUTE_DAYS, CHRONIC_CTL_DAYS, foster_monotony_strain
from app.domain.load.running_metrics import analyze_running_dynamics
from app.domain.load.types import (
    TIER_COUNTED,
    TIER_EXCLUDED,
    TIER_RECORD_ONLY,
    VS_VERIFIED,
    AcwrState,
    DailyLoad,
    RawLoad,
    StandardScore,
)

# 运动分类表（沿用 2026-10-19 用户决策）
SPORT_TIERS: dict[str, str] = {
    "running": TIER_COUNTED,
    "strength_training": TIER_COUNTED,
    "indoor_cardio": TIER_COUNTED,
    "lap_swimming": TIER_COUNTED,
    "hiit": TIER_COUNTED,
    "hiking": TIER_COUNTED,
    "walking": TIER_RECORD_ONLY,
    "meditation": TIER_EXCLUDED,
    "breathwork": TIER_EXCLUDED,
}
DEFAULT_TIER = TIER_RECORD_ONLY

# v3（2026-12-06 v4.0）：有氧 HRSS（逐秒 TRIMP -> 60min@LTHR=100）+ 力量 IWVL v3
METHOD_MIXED = "mixed_hrss_iwvl_v3"


def sport_tier(type_key: str | None) -> str:
    return SPORT_TIERS.get(str(type_key or ""), DEFAULT_TIER)


def compute_day(
    activities: Iterable[dict[str, Any]],
    date: dt.date,
    *,
    max_hr: int = hr_mod.MAX_HR,
    rest_hr: int = hr_mod.REST_HR_BASELINE,
    body_weight_kg: float | None = None,
    laps_by_activity: dict[str, list[dict[str, Any]]] | None = None,
    records_by_activity: dict[str, list[dict[str, Any]]] | None = None,
    lthr_bpm: int | None = None,
    lt_pace_sec_per_km: float | None = None,
    sex: str = "male",
    e1rm_map: dict[str, float] | None = None,
) -> DailyLoad:
    """计算某日负荷（v4.0）：逐活动算 HRSS / IWVL v3 → 标准化 → 聚合与动力学指标。"""
    scores: list[StandardScore] = []
    hrss_sum = 0.0
    has_hrss = False
    iwvl_sum = 0.0
    has_iwvl = False
    srpe_sum = 0.0
    has_srpe = False
    hard_sets: dict[str, float] = {}
    ef_vals: list[float] = []
    dec_vals: list[float] = []

    for act in activities:
        aid = str(act.get("activityId") or "")
        type_key = str((act.get("activityType") or {}).get("typeKey") or "other")
        tier = sport_tier(type_key)
        if tier != TIER_COUNTED:
            scores.append(
                StandardScore(
                    activity_id=aid,
                    sport=type_key,
                    raw=0.0,
                    score=0.0,
                    reference_load=0.0,
                    computed=False,
                    reason=f"运动类型档位为 {tier}，不计入负荷",
                    verification_status=VS_VERIFIED,
                    verification_note="未计入负荷，不涉及可比性验证",
                )
            )
            continue
        recs = (records_by_activity or {}).get(aid)
        raw = sports.compute(
            act,
            max_hr=max_hr,
            rest_hr=rest_hr,
            body_weight_kg=body_weight_kg,
            laps=(laps_by_activity or {}).get(aid),
            records=recs,
            lthr_bpm=lthr_bpm,
            lt_pace_sec_per_km=lt_pace_sec_per_km,
            sex=sex,
            e1rm_map=e1rm_map,
        )
        std_score = std_mod.standardize(raw)
        scores.append(std_score)

        if std_score.computed:
            if raw.unit == "hrss":
                hrss_sum += raw.value
                has_hrss = True
            elif raw.unit == "iwvl":
                iwvl_sum += raw.value
                has_iwvl = True
                avg_ri = float(raw.inputs.get("avg_ri") or 0.70)
                sets_counted = int(raw.inputs.get("counted_sets") or 0)
                dur_min = float(act.get("duration") or 0.0) / 60.0
                _, _, srpe_est = std_mod.estimate_strength_srpe(avg_ri, sets_counted, dur_min)
                srpe_sum += srpe_est
                has_srpe = True
                for m, cnt in (raw.inputs.get("effective_hard_sets") or {}).items():
                    hard_sets[m] = round(hard_sets.get(m, 0.0) + float(cnt), 1)

        if type_key == "running" and recs:
            dyn = analyze_running_dynamics(
                recs, sport=type_key, body_weight_kg=body_weight_kg, sex=sex
            )
            if dyn:
                if dyn.get("ef") is not None:
                    ef_vals.append(float(dyn["ef"]))
                if dyn.get("decoupling_pct") is not None:
                    dec_vals.append(float(dyn["decoupling_pct"]))

    return agg_mod.aggregate(
        scores,
        date,
        hrss_load=round(hrss_sum, 2) if has_hrss else None,
        iwvl_load=round(iwvl_sum, 1) if has_iwvl else None,
        estimated_srpe=round(srpe_sum, 1) if has_srpe else None,
        effective_hard_sets=dict(sorted(hard_sets.items())),
        aerobic_efficiency=round(sum(ef_vals) / len(ef_vals), 3) if ef_vals else None,
        decoupling_pct=round(sum(dec_vals) / len(dec_vals), 2) if dec_vals else None,
    )


def acwr_for(
    daily_totals: dict[dt.date, float],
    as_of: dt.date,
    *,
    lookback_start: dt.date | None = None,
) -> AcwrState:
    return acwr_mod.acwr_on(daily_totals, as_of, lookback_start=lookback_start)


def acwr_range(
    daily_totals: dict[dt.date, float],
    start: dt.date,
    end: dt.date,
) -> dict[dt.date, AcwrState]:
    return acwr_mod.acwr_series(daily_totals, start, end)


__all__ = [
    "ACUTE_DAYS",
    "CHRONIC_CTL_DAYS",
    "AcwrState",
    "DailyLoad",
    "RawLoad",
    "SPORT_TIERS",
    "StandardScore",
    "acwr_for",
    "acwr_range",
    "compute_day",
    "foster_monotony_strain",
    "hr_mod",
    "sport_tier",
    "std_mod",
]
