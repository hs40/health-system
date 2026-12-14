"""日报子系统 · 双轨训练负荷与 7:28 EWMA ACWR / 42:7 CTL-ATL-TSB 计算与落库。"""

from __future__ import annotations

import datetime as dt

from sqlmodel import Session

from app.config import Settings
from app.domain.load import CHRONIC_CTL_DAYS, METHOD_DUAL_TRACK, dual_track_acwr_on
from app.schemas.domain import AcwrSnapshot, StandardDaily, TrainingLoad
from app.services.load_service import standardize_day_activities
from app.storage.derived_store import load_range, upsert_acwr, upsert_load
from app.storage.standard_store import get_standard, load_standard_range


def latest_weight(session: Session, day: dt.date, lookback_days: int = 180) -> float | None:
    """取 day 及之前最近一次实测体重（超过 lookback_days 无记录返回 None）。"""
    rows = load_standard_range(session, day - dt.timedelta(days=lookback_days), day)
    for r in sorted(rows, key=lambda x: x.date, reverse=True):
        if r.weight_kg:
            return float(r.weight_kg)
    return None


def build_dual_acwr_snapshot(
    aer_map: dict[dt.date, float],
    str_map: dict[dt.date, float],
    comb_map: dict[dt.date, float],
    day: dt.date,
    *,
    lookback_start: dt.date | None = None,
) -> AcwrSnapshot:
    """按双轨负荷映射构造单日 7:28 ACWR（5 档）与 42:7 CTL/ATL/TSB 快照。"""
    start = lookback_start or (day - dt.timedelta(days=CHRONIC_CTL_DAYS * 2))
    dual = dual_track_acwr_on(aer_map, str_map, comb_map, day, lookback_start=start)
    primary = dual.combined if dual.combined.ratio is not None else dual.aerobic
    has_aer_ctl = dual.aerobic.chronic_ewma > 0
    return AcwrSnapshot(
        date=day,
        ctl_42d=dual.aerobic.chronic_ewma if has_aer_ctl else primary.chronic_ewma,
        atl_7d=dual.aerobic.acute_ewma if has_aer_ctl else primary.acute_ewma,
        tsb_42d=dual.aerobic.tsb_42d if has_aer_ctl else primary.tsb_42d,
        acwr_42d=primary.ratio,
        monotony_7d=primary.monotony_7d,
        weekly_strain=primary.weekly_strain,
        acwr_uncertain=primary.acwr_uncertain,
        sufficient=primary.sufficient,
        note=primary.note,
        aerobic_acwr_28d=dual.aerobic.ratio,
        aerobic_acwr_zone=dual.aerobic.zone,
        aerobic_monotony_7d=dual.aerobic.monotony_7d,
        aerobic_cv_pct=dual.aerobic.cv_pct,
        strength_acwr_28d=dual.strength.ratio,
        strength_acwr_zone=dual.strength.zone,
        strength_volume_7d_kg=dual.strength_volume_7d_kg,
        strength_volume_28d_ewma=dual.strength_volume_28d_ewma,
        combined_acwr_28d=dual.combined.ratio,
    )


def refresh_acwr(session: Session, day: dt.date) -> AcwrSnapshot | None:
    """按当前双轨负荷序列重算某日 7:28 ACWR（5 档）与 42:7 CTL/ATL/TSB 并落库。"""
    start = day - dt.timedelta(days=CHRONIC_CTL_DAYS * 2)
    history = load_range(session, start, day)
    if not history:
        return None

    aer_map = {
        x.date: float(x.aerobic_hrss if x.aerobic_hrss is not None else (x.hrss_load or 0.0))
        for x in history
    }
    str_map = {x.date: float(x.strength_volume_load_kg or 0.0) for x in history}
    comb_map = {
        x.date: float(
            x.combined_calibrated_load if x.combined_calibrated_load is not None else x.combined
        )
        for x in history
    }
    snap = build_dual_acwr_snapshot(aer_map, str_map, comb_map, day, lookback_start=start)
    upsert_acwr(session, snap)
    return snap


def compute_day_load(
    session: Session, day: dt.date, sd: StandardDaily, settings: Settings
) -> TrainingLoad | None:
    """计算并落库当日双轨负荷；无活动返回 None。"""
    daily = standardize_day_activities(
        settings.raw_data_dir / "garmin",
        day,
        sd,
        body_weight_kg=latest_weight(session, day) or sd.weight_kg,
        session=session,
        settings=settings,
    )
    if not (daily.contributions or daily.not_computable):
        return None
    load = TrainingLoad(
        date=day,
        by_sport=daily.by_sport,
        combined=daily.total,
        method=METHOD_DUAL_TRACK,
        not_computable=[c.to_dict() for c in daily.not_computable],
        unverified_sports=daily.unverified_sports,
        load_model_version=daily.load_model_version,
        hrss_load=daily.hrss_load,
        aerobic_trimp=daily.aerobic_trimp,
        aerobic_hrss=daily.aerobic_hrss,
        aerobic_rtss=daily.aerobic_rtss,
        strength_volume_load_kg=daily.strength_volume_load_kg,
        strength_effective_sets=daily.strength_effective_sets,
        strength_pattern_sets=daily.strength_pattern_sets,
        combined_calibrated_load=daily.combined_calibrated_load,
        activity_temp_c=daily.activity_temp_c,
        activity_humidity_pct=daily.activity_humidity_pct,
        activity_wind_mps=daily.activity_wind_mps,
        activity_altitude_m=daily.activity_altitude_m,
        activity_wbgt_c=daily.activity_wbgt_c,
        activity_temp_source=daily.activity_temp_source,
        effective_hard_sets=daily.effective_hard_sets,
        aerobic_efficiency=daily.aerobic_efficiency,
        decoupling_pct=daily.decoupling_pct,
    )
    upsert_load(session, load)
    return load


def recompute_day_load(
    session: Session, day: dt.date, settings: Settings
) -> TrainingLoad | None:
    """按已入库原始活动重算某日负荷并落库（不触碰基线/风险/日报）。"""
    sd = get_standard(session, day) or StandardDaily(date=day)
    return compute_day_load(session, day, sd, settings)


def loads_and_acwr(
    session: Session, day: dt.date, sd: StandardDaily, settings: Settings
) -> tuple[TrainingLoad | None, AcwrSnapshot | None]:
    """计算并落库当日训练负荷与 ACWR。"""
    return compute_day_load(session, day, sd, settings), refresh_acwr(session, day)
