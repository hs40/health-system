"""派生层读写：基线 / 负荷 / ACWR 的持久化（可由标准化层重算覆盖）。"""

from __future__ import annotations

import datetime as dt
import json

from sqlmodel import Session, select

from app.db.models import AcwrRow, BaselineRow, TrainingLoadRow
from app.domain.algo_version import ACWR_VERSION
from app.domain.baseline import with_thresholds
from app.schemas.domain import AcwrSnapshot, Baseline, TrainingLoad
from app.storage._common import get_by_key, list_date_range, upsert_by_key


def upsert_baseline(session: Session, b: Baseline) -> None:
    upsert_by_key(
        session,
        BaselineRow,
        {"metric": b.metric, "version": b.version},
        {
            "window_days": b.window_days,
            "mean": b.mean,
            "std": b.std,
            "p10": b.p10,
            "p90": b.p90,
            "mature": b.mature,
            "swc_02": b.swc_02,
            "swc_05": b.swc_05,
            "cv_pct": b.cv_pct,
            "computed_at": b.computed_at,
        },
    )


def upsert_baselines(session: Session, baselines: dict[str, Baseline]) -> None:
    for b in baselines.values():
        upsert_baseline(session, b)


def latest_baseline(session: Session, metric: str) -> Baseline | None:
    row = session.exec(
        select(BaselineRow)
        .where(BaselineRow.metric == metric)
        .order_by(BaselineRow.version.desc())  # type: ignore[attr-defined]
    ).first()
    if row is None:
        return None
    return with_thresholds(
        row.metric,
        Baseline(
            metric=row.metric,
            version=row.version,
            window_days=row.window_days,
            mean=row.mean,
            std=row.std,
            p10=row.p10,
            p90=row.p90,
            mature=row.mature,
            swc_02=row.swc_02,
            swc_05=row.swc_05,
            cv_pct=row.cv_pct,
            computed_at=row.computed_at,
        ),
    )


def all_latest_baselines(session: Session) -> dict[str, Baseline]:
    metrics = (
        "hrv_last_night_avg",
        "resting_heart_rate",
        "sleep_duration_sec",
        "ln_rmssd",
        "ln_rmssd_rr_ratio",
    )
    return {m: b for m in metrics if (b := latest_baseline(session, m)) is not None}


def upsert_load(session: Session, load: TrainingLoad) -> None:
    upsert_by_key(
        session,
        TrainingLoadRow,
        {"date": load.date},
        {
            "by_sport": {
                "items": load.by_sport,
                "not_computable": load.not_computable,
                "unverified_sports": load.unverified_sports,
            },
            "combined": load.combined,
            "method": load.method,
            "load_model_version": load.load_model_version,
            "hrss_load": load.hrss_load,
            "aerobic_trimp": load.aerobic_trimp,
            "aerobic_hrss": load.aerobic_hrss,
            "aerobic_rtss": load.aerobic_rtss,
            "strength_volume_load_kg": load.strength_volume_load_kg,
            "strength_effective_sets": load.strength_effective_sets,
            "strength_pattern_sets_json": (
                json.dumps(load.strength_pattern_sets, ensure_ascii=False, sort_keys=True)
                if load.strength_pattern_sets
                else None
            ),
            "combined_calibrated_load": load.combined_calibrated_load,
            "activity_temp_c": load.activity_temp_c,
            "activity_humidity_pct": load.activity_humidity_pct,
            "activity_wind_mps": load.activity_wind_mps,
            "activity_altitude_m": load.activity_altitude_m,
            "activity_wbgt_c": load.activity_wbgt_c,
            "activity_temp_source": load.activity_temp_source,
            "effective_hard_sets_json": (
                json.dumps(load.effective_hard_sets, ensure_ascii=False, sort_keys=True)
                if load.effective_hard_sets
                else None
            ),
            "aerobic_efficiency": load.aerobic_efficiency,
            "decoupling_pct": load.decoupling_pct,
        },
    )


def upsert_acwr(session: Session, snap: AcwrSnapshot) -> None:
    upsert_by_key(
        session,
        AcwrRow,
        {"date": snap.date},
        {
            "ctl_42d": snap.ctl_42d,
            "atl_7d": snap.atl_7d,
            "tsb_42d": snap.tsb_42d,
            "acwr_42d": snap.acwr_42d,
            "monotony_7d": snap.monotony_7d,
            "weekly_strain": snap.weekly_strain,
            "acwr_uncertain": snap.acwr_uncertain,
            "acwr_version": ACWR_VERSION,
            "aerobic_acwr_28d": snap.aerobic_acwr_28d,
            "aerobic_acwr_zone": snap.aerobic_acwr_zone,
            "aerobic_monotony_7d": snap.aerobic_monotony_7d,
            "aerobic_cv_pct": snap.aerobic_cv_pct,
            "strength_acwr_28d": snap.strength_acwr_28d,
            "strength_acwr_zone": snap.strength_acwr_zone,
            "strength_volume_7d_kg": snap.strength_volume_7d_kg,
            "strength_volume_28d_ewma": snap.strength_volume_28d_ewma,
            "combined_acwr_28d": snap.combined_acwr_28d,
        },
    )


def load_acwr(session: Session, day: dt.date) -> AcwrSnapshot | None:
    """取某日的 ACWR 快照；无记录返回 ``None``。"""
    row = get_by_key(session, AcwrRow, date=day)
    if row is None:
        return None
    return AcwrSnapshot(
        date=row.date,
        ctl_42d=row.ctl_42d,
        atl_7d=row.atl_7d,
        tsb_42d=row.tsb_42d,
        acwr_42d=row.acwr_42d,
        monotony_7d=row.monotony_7d,
        weekly_strain=row.weekly_strain,
        acwr_uncertain=row.acwr_uncertain,
        sufficient=not row.acwr_uncertain,
        aerobic_acwr_28d=row.aerobic_acwr_28d,
        aerobic_acwr_zone=row.aerobic_acwr_zone,
        aerobic_monotony_7d=row.aerobic_monotony_7d,
        aerobic_cv_pct=row.aerobic_cv_pct,
        strength_acwr_28d=row.strength_acwr_28d,
        strength_acwr_zone=row.strength_acwr_zone,
        strength_volume_7d_kg=row.strength_volume_7d_kg,
        strength_volume_28d_ewma=row.strength_volume_28d_ewma,
        combined_acwr_28d=row.combined_acwr_28d,
    )


def _parse_hard_sets(raw_json: str | None) -> dict[str, float]:
    if not raw_json:
        return {}
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError:
        return {}
    return (
        {str(k): float(v) for k, v in data.items() if isinstance(v, (int, float))}
        if isinstance(data, dict)
        else {}
    )


def load_range(session: Session, start: dt.date, end: dt.date) -> list[TrainingLoad]:
    return [
        TrainingLoad(
            date=r.date,
            by_sport=(r.by_sport or {}).get("items", {}),
            combined=r.combined,
            method=r.method,
            not_computable=(r.by_sport or {}).get("not_computable", []),
            unverified_sports=(r.by_sport or {}).get("unverified_sports", {}),
            load_model_version=r.load_model_version,
            hrss_load=r.hrss_load,
            aerobic_trimp=r.aerobic_trimp,
            aerobic_hrss=r.aerobic_hrss,
            aerobic_rtss=r.aerobic_rtss,
            strength_volume_load_kg=r.strength_volume_load_kg,
            strength_effective_sets=r.strength_effective_sets,
            strength_pattern_sets=_parse_hard_sets(r.strength_pattern_sets_json),
            combined_calibrated_load=r.combined_calibrated_load,
            activity_temp_c=r.activity_temp_c,
            activity_humidity_pct=r.activity_humidity_pct,
            activity_wind_mps=r.activity_wind_mps,
            activity_altitude_m=r.activity_altitude_m,
            activity_wbgt_c=r.activity_wbgt_c,
            activity_temp_source=r.activity_temp_source,
            effective_hard_sets=_parse_hard_sets(r.effective_hard_sets_json),
            aerobic_efficiency=r.aerobic_efficiency,
            decoupling_pct=r.decoupling_pct,
        )
        for r in list_date_range(session, TrainingLoadRow, start, end)
    ]
