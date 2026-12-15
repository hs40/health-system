"""训练负荷查询与活动标准化应用服务（双轨：有氧 HRSS/TRIMP + 力量 Volume Load + 环境）。"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from sqlmodel import Session, select

from app.config import get_settings
from app.db.models import GarminActivityRecordRow
from app.domain import load as load_domain
from app.domain.algo_version import algo_versions
from app.domain.load import compute_day, dual_track_acwr_on, hr_mod
from app.domain.load.standardize import DEFAULT_REFERENCE
from app.domain.training_profile import effective_lthr_bpm
from app.schemas.domain import StandardDaily
from app.storage import raw_store
from app.storage.activity_source import load_activity_environment, load_fit_messages, load_laps
from app.storage.config_store import effective_training_profile, get_latest_athlete_profile
from app.storage.derived_store import load_range

SERIES_WARMUP_DAYS = 84
_REC_FIELDS = ("t", "hr", "speed", "power", "cadence", "altitude", "distance")


def _r(val: float | None, ndigits: int) -> float | None:
    return round(float(val), ndigits) if val is not None else None


def _load_records_for_activity(
    raw_root: Path, aid: str, session: Session | None
) -> list[dict[str, Any]]:
    if session is not None:
        rows = session.exec(
            select(GarminActivityRecordRow)
            .where(GarminActivityRecordRow.activity_id == aid)
            .order_by(GarminActivityRecordRow.seq)
        ).all()
        if rows:
            return [{f: getattr(r, f) for f in _REC_FIELDS} for r in rows]
    return load_fit_messages(raw_root, aid, {"record"}).by_type.get("record", [])


def _latest_vl_calibration(session: Session | None) -> tuple[float | None, float | None]:
    if session is None:
        return None, None
    row = get_latest_athlete_profile(session)
    if row is None:
        return None, None
    return row.vl_to_hrss_k, row.vl_ref_kg


def standardize_day_activities(
    raw_root: Path,
    day: dt.date,
    sd: StandardDaily | None = None,
    *,
    body_weight_kg: float | None = None,
    raw_activities: list[dict[str, Any]] | None = None,
    session: Session | None = None,
    settings: Any = None,
    e1rm_map: dict[str, float] | None = None,
) -> load_domain.DailyLoad:
    """从本地 Garmin raw + 逐秒 FIT 记录计算当日双轨负荷与实测环境（不触网）。"""
    raw = (
        raw_activities if raw_activities is not None
        else raw_store.read_raw_json(raw_root, "activities", day)
    )
    if not isinstance(raw, list) or not raw:
        return load_domain.aggregate.aggregate([], day)

    laps_by_act: dict[str, list[dict[str, Any]]] = {}
    recs_by_act: dict[str, list[dict[str, Any]]] = {}
    env_by_act: dict[str, Any] = {}
    for act in raw:
        if act.get("activityId") is None:
            continue
        aid = str(act["activityId"])
        laps_by_act[aid] = load_laps(raw_root, aid)
        recs = _load_records_for_activity(raw_root, aid, session)
        if recs:
            recs_by_act[aid] = recs
        rec_alts = [r.get("altitude") for r in recs] if recs else None
        env_by_act[aid] = load_activity_environment(
            raw_root, aid, activity_payload=act, record_altitudes=rec_alts
        )

    max_hr, rest_hr = load_domain.hr_mod.MAX_HR, load_domain.hr_mod.REST_HR_BASELINE
    lthr_bpm, lt_pace, sex = None, None, "male"
    if session is not None and settings is not None:
        prof = effective_training_profile(session, settings)
        max_hr, rest_hr = prof.max_hr, prof.rest_hr
        lthr_bpm, lt_pace = effective_lthr_bpm(prof), prof.lt_pace_sec_per_km
    vl_k, vl_ref = _latest_vl_calibration(session)
    bw = body_weight_kg if body_weight_kg is not None else (sd.weight_kg if sd else None)
    return compute_day(
        raw,
        day,
        max_hr=max_hr,
        rest_hr=rest_hr,
        body_weight_kg=bw,
        laps_by_activity=laps_by_act,
        records_by_activity=recs_by_act,
        lthr_bpm=lthr_bpm,
        lt_pace_sec_per_km=lt_pace,
        sex=sex,
        e1rm_map=e1rm_map,
        vl_to_hrss_k=vl_k,
        vl_ref_kg=vl_ref,
        env_by_activity=env_by_act,
    )


def build_load_series(session: Session, start: dt.date, end: dt.date) -> dict[str, Any]:
    """逐日双轨负荷 + 固定 D−84 预热 7:28 EWMA ACWR / 42:7 CTL-ATL-TSB 时序。"""
    loads = load_range(session, start - dt.timedelta(days=SERIES_WARMUP_DAYS), end)
    by_date = {x.date: x for x in loads}
    aerobic_map = {
        x.date: float(x.aerobic_hrss if x.aerobic_hrss is not None else (x.hrss_load or 0.0))
        for x in loads
    }
    strength_map = {x.date: float(x.strength_volume_load_kg or 0.0) for x in loads}
    combined_map = {
        x.date: float(
            x.combined_calibrated_load if x.combined_calibrated_load is not None else x.combined
        )
        for x in loads
    }

    vl_k, vl_ref = _latest_vl_calibration(session)
    ref_loads: dict[str, float] = {"(default)": DEFAULT_REFERENCE}
    if vl_ref and vl_ref > 0:
        ref_loads["strength_training"] = round(vl_ref, 1)

    days: list[dict[str, Any]] = []
    for offset in range((end - start).days + 1):
        d = start + dt.timedelta(days=offset)
        row = by_date.get(d)
        lookback = d - dt.timedelta(days=SERIES_WARMUP_DAYS)
        dual = dual_track_acwr_on(
            aerobic_map, strength_map, combined_map, d, lookback_start=lookback
        )
        # 主 ACWR 优先展示综合/有氧 7:28 轨
        primary = dual.combined if dual.combined.ratio is not None else dual.aerobic
        ratio = _r(primary.ratio, 3)
        aer_ratio = _r(dual.aerobic.ratio, 3)
        str_ratio = _r(dual.strength.ratio, 3)
        ctl_v = (
            dual.aerobic.chronic_ewma
            if dual.aerobic.chronic_ewma > 0
            else primary.chronic_ewma
        )
        atl_v = (
            dual.aerobic.acute_ewma
            if dual.aerobic.acute_ewma > 0
            else primary.acute_ewma
        )
        tsb_v = (
            dual.aerobic.tsb_42d
            if dual.aerobic.chronic_ewma > 0
            else primary.tsb_42d
        )
        days.append({
            "date": d.isoformat(),
            "total": round(row.combined, 2) if row else 0.0,
            "by_sport": {k: round(v, 2) for k, v in sorted(row.by_sport.items())} if row else {},
            "acwr": ratio,
            "acwr_state": primary.zone,
            "acwr_note": primary.note or None,
            "ctl_42d": round(ctl_v, 2),
            "atl_7d": round(atl_v, 2),
            "tsb_42d": round(tsb_v, 2),
            "acwr_42d": ratio,
            "monotony_7d": primary.monotony_7d,
            "weekly_strain": primary.weekly_strain,
            "acwr_uncertain": primary.acwr_uncertain,
            "hrss_load": _r(row.hrss_load, 2) if row else None,
            "aerobic_trimp": _r(row.aerobic_trimp, 2) if row else None,
            "aerobic_hrss": _r(row.aerobic_hrss, 2) if row else None,
            "aerobic_rtss": _r(row.aerobic_rtss, 2) if row else None,
            "strength_volume_load_kg": _r(row.strength_volume_load_kg, 1) if row else None,
            "strength_effective_sets": _r(row.strength_effective_sets, 1) if row else None,
            "strength_pattern_sets": dict(row.strength_pattern_sets) if row else {},
            "combined_calibrated_load": _r(row.combined_calibrated_load, 2) if row else None,
            "aerobic_acwr_28d": aer_ratio,
            "aerobic_acwr_zone": dual.aerobic.zone,
            "aerobic_cv_pct": dual.aerobic.cv_pct,
            "strength_acwr_28d": str_ratio,
            "strength_acwr_zone": dual.strength.zone,
            "strength_volume_7d_kg": dual.strength_volume_7d_kg,
            "strength_volume_28d_ewma": dual.strength_volume_28d_ewma,
            "combined_acwr_28d": _r(dual.combined.ratio, 3),
            "activity_temp_c": row.activity_temp_c if row else None,
            "activity_altitude_m": row.activity_altitude_m if row else None,
            "activity_wbgt_c": row.activity_wbgt_c if row else None,
            "activity_temp_source": row.activity_temp_source if row else None,
            "aerobic_efficiency": _r(row.aerobic_efficiency, 3) if row else None,
            "not_computable": list(row.not_computable) if row else [],
            "unverified_sports": dict(row.unverified_sports) if row else {},
        })
    prof = effective_training_profile(session, get_settings())
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "days": days,
        "hr_params": hr_mod.params(max_hr=prof.max_hr, rest_hr=prof.rest_hr).to_dict(),
        "reference_loads": ref_loads,
        "vl_to_hrss_k": vl_k,
        "vl_ref_kg": vl_ref,
        "algo_versions": algo_versions(),
    }
