"""训练负荷域 —— 对外统一入口（双轨：有氧 TRIMP/HRSS/rTSS + 力量 Volume Load/8模式）。"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from typing import Any

from app.domain.load import acwr as acwr_mod
from app.domain.load import aggregate as agg_mod
from app.domain.load import hr as hr_mod
from app.domain.load import sports
from app.domain.load import standardize as std_mod
from app.domain.load.acwr import (
    ACUTE_DAYS,
    CHRONIC_CTL_DAYS,
    dual_track_acwr_on,
    foster_monotony_strain,
)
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
METHOD_DUAL_TRACK = "dual_track_hrss_vl_v3"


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
    vl_to_hrss_k: float | None = None,
    vl_ref_kg: float | None = None,
    env_by_activity: dict[str, Any] | None = None,
) -> DailyLoad:
    """计算某日双轨负荷：有氧 TRIMP/HRSS/rTSS + 力量 Volume Load/硬组数/8模式 + 实测环境。"""
    scores: list[StandardScore] = []
    trimp_sum = hrss_sum = rtss_sum = vl_sum = eff_sets_sum = 0.0
    has_trimp = has_hrss = has_rtss = has_vl = has_eff_sets = False
    hard_sets: dict[str, float] = {}
    pattern_sets: dict[str, float] = {}
    ef_vals: list[float] = []
    dec_vals: list[float] = []
    env_picked: Any = None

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

        if env_by_activity and aid in env_by_activity:
            cand_env = env_by_activity[aid]
            if env_picked is None or (getattr(cand_env, "temp_c", None) is not None):
                env_picked = cand_env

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
        std_score = std_mod.standardize(raw, vl_to_hrss_k=vl_to_hrss_k, vl_ref_kg=vl_ref_kg)
        scores.append(std_score)

        if std_score.computed:
            if raw.unit == "hrss":
                hrss_sum += raw.value
                has_hrss = True
                if (t_val := raw.inputs.get("trimp_sec")) is not None:
                    trimp_sum += float(t_val)
                    has_trimp = True
                if (r_val := raw.inputs.get("rtss")) is not None:
                    rtss_sum += float(r_val)
                    has_rtss = True
            elif raw.unit == "kg":
                vl_sum += raw.value
                has_vl = True
                if (es := raw.inputs.get("effective_sets_total")) is not None:
                    eff_sets_sum += float(es)
                    has_eff_sets = True
                for m, cnt in (raw.inputs.get("effective_hard_sets") or {}).items():
                    hard_sets[m] = round(hard_sets.get(m, 0.0) + float(cnt), 1)
                for p, cnt in (raw.inputs.get("pattern_sets") or {}).items():
                    pattern_sets[p] = round(pattern_sets.get(p, 0.0) + float(cnt), 1)

        if type_key == "running" and recs and (
            dyn := analyze_running_dynamics(
                recs, sport=type_key, body_weight_kg=body_weight_kg, sex=sex
            )
        ):
            if dyn.get("ef") is not None:
                ef_vals.append(float(dyn["ef"]))
            if dyn.get("decoupling_pct") is not None:
                dec_vals.append(float(dyn["decoupling_pct"]))

    calibrated_total: float | None = None
    if has_hrss or (has_vl and vl_to_hrss_k and vl_to_hrss_k > 0):
        vl_part = (
            vl_sum * float(vl_to_hrss_k)
            if (has_vl and vl_to_hrss_k and vl_to_hrss_k > 0)
            else 0.0
        )
        calibrated_total = round((hrss_sum if has_hrss else 0.0) + vl_part, 2)

    return agg_mod.aggregate(
        scores,
        date,
        hrss_load=round(hrss_sum, 4) if has_hrss else None,
        aerobic_trimp=round(trimp_sum, 4) if has_trimp else None,
        aerobic_hrss=round(hrss_sum, 4) if has_hrss else None,
        aerobic_rtss=round(rtss_sum, 2) if has_rtss else None,
        strength_volume_load_kg=round(vl_sum, 1) if has_vl else None,
        strength_effective_sets=round(eff_sets_sum, 1) if has_eff_sets else None,
        strength_pattern_sets=dict(sorted(pattern_sets.items())),
        combined_calibrated_load=calibrated_total,
        activity_temp_c=getattr(env_picked, "temp_c", None),
        activity_humidity_pct=getattr(env_picked, "humidity_pct", None),
        activity_wind_mps=getattr(env_picked, "wind_mps", None),
        activity_altitude_m=getattr(env_picked, "altitude_m", None),
        activity_wbgt_c=getattr(env_picked, "wbgt_c", None),
        activity_temp_source=getattr(env_picked, "temp_source", None),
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
    daily_totals: dict[dt.date, float], start: dt.date, end: dt.date
) -> dict[dt.date, AcwrState]:
    return acwr_mod.acwr_series(daily_totals, start, end)


__all__ = [
    "ACUTE_DAYS",
    "CHRONIC_CTL_DAYS",
    "METHOD_DUAL_TRACK",
    "SPORT_TIERS",
    "AcwrState",
    "DailyLoad",
    "RawLoad",
    "StandardScore",
    "acwr_for",
    "acwr_range",
    "compute_day",
    "dual_track_acwr_on",
    "foster_monotony_strain",
    "hr_mod",
    "sport_tier",
    "std_mod",
]
