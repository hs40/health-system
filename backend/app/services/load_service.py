"""训练负荷查询与活动标准化应用服务。"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from sqlmodel import Session, select

from app.db.models import GarminActivityRecordRow
from app.domain import load as load_domain
from app.domain.algo_version import algo_versions
from app.domain.load import acwr_for, compute_day, hr_mod
from app.domain.load.standardize import DEFAULT_REFERENCE, REFERENCE_LOAD
from app.domain.training_profile import effective_lthr_bpm
from app.schemas.domain import StandardDaily
from app.storage import raw_store
from app.storage.activity_source import load_fit_messages, load_laps
from app.storage.config_store import effective_training_profile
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
    """从本地 Garmin raw + 逐秒 FIT 记录计算当日负荷（不触网）。"""
    raw = (
        raw_activities if raw_activities is not None
        else raw_store.read_raw_json(raw_root, "activities", day)
    )
    if not isinstance(raw, list) or not raw:
        return load_domain.aggregate.aggregate([], day)

    laps_by_act: dict[str, list[dict[str, Any]]] = {}
    recs_by_act: dict[str, list[dict[str, Any]]] = {}
    for act in raw:
        if act.get("activityId") is None:
            continue
        aid = str(act["activityId"])
        laps_by_act[aid] = load_laps(raw_root, aid)
        if recs := _load_records_for_activity(raw_root, aid, session):
            recs_by_act[aid] = recs

    max_hr, rest_hr = load_domain.hr_mod.MAX_HR, load_domain.hr_mod.REST_HR_BASELINE
    lthr_bpm, lt_pace, sex = None, None, "male"
    if session is not None and settings is not None:
        prof = effective_training_profile(session, settings)
        max_hr, rest_hr = prof.max_hr, prof.rest_hr
        lthr_bpm, lt_pace, sex = effective_lthr_bpm(prof), prof.lt_pace_sec_per_km, prof.sex
    bw = body_weight_kg if body_weight_kg is not None else (sd.weight_kg if sd else None)
    return compute_day(
        raw, day, max_hr=max_hr, rest_hr=rest_hr, body_weight_kg=bw,
        laps_by_activity=laps_by_act, records_by_activity=recs_by_act,
        lthr_bpm=lthr_bpm, lt_pace_sec_per_km=lt_pace, sex=sex, e1rm_map=e1rm_map,
    )


def build_load_series(session: Session, start: dt.date, end: dt.date) -> dict[str, Any]:
    """逐日堆叠负荷 + 固定 D−84 预热 EWMA ACWR 时序。"""
    loads = load_range(session, start - dt.timedelta(days=SERIES_WARMUP_DAYS), end)
    totals, by_date = {x.date: x.combined for x in loads}, {x.date: x for x in loads}
    days: list[dict[str, Any]] = []
    for offset in range((end - start).days + 1):
        d = start + dt.timedelta(days=offset)
        row = by_date.get(d)
        st = acwr_for(totals, d, lookback_start=d - dt.timedelta(days=SERIES_WARMUP_DAYS))
        ratio = _r(st.ratio, 3)
        days.append({
            "date": d.isoformat(),
            "total": round(row.combined, 2) if row else 0.0,
            "by_sport": {k: round(v, 2) for k, v in sorted(row.by_sport.items())} if row else {},
            "acwr": ratio, "acwr_state": st.zone, "acwr_note": st.note or None,
            "ctl_42d": round(st.chronic_ewma, 2), "atl_7d": round(st.acute_ewma, 2),
            "tsb_42d": round(st.tsb_42d, 2), "acwr_42d": ratio,
            "monotony_7d": st.monotony_7d, "weekly_strain": st.weekly_strain,
            "acwr_uncertain": st.acwr_uncertain,
            "hrss_load": _r(row.hrss_load, 2) if row else None,
            "iwvl_load": row.iwvl_load if row else None,
            "aerobic_efficiency": _r(row.aerobic_efficiency, 3) if row else None,
            "not_computable": list(row.not_computable) if row else [],
            "unverified_sports": dict(row.unverified_sports) if row else {},
        })
    return {
        "start": start.isoformat(), "end": end.isoformat(), "days": days,
        "hr_params": hr_mod.params().to_dict(),
        "reference_loads": {"(default)": DEFAULT_REFERENCE, **dict(sorted(REFERENCE_LOAD.items()))},
        "algo_versions": algo_versions(),
    }
