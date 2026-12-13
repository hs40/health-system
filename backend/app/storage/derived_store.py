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
            computed_at=row.computed_at,
        ),
    )


def all_latest_baselines(session: Session) -> dict[str, Baseline]:
    metrics = ("hrv_last_night_avg", "resting_heart_rate", "sleep_duration_sec")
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
            "iwvl_load": load.iwvl_load,
            "estimated_srpe": load.estimated_srpe,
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
            iwvl_load=r.iwvl_load,
            estimated_srpe=r.estimated_srpe,
            effective_hard_sets=_parse_hard_sets(r.effective_hard_sets_json),
            aerobic_efficiency=r.aerobic_efficiency,
            decoupling_pct=r.decoupling_pct,
        )
        for r in list_date_range(session, TrainingLoadRow, start, end)
    ]
