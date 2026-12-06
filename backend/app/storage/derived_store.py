"""派生层读写（REQ-DATA-002）：基线 / 负荷 / ACWR 的持久化。

派生数据可由标准化层重算，故允许覆盖（与原始层「只写一次」不同）。
"""

from __future__ import annotations

import datetime as dt
import json

from sqlmodel import Session, select

from app.db.models import AcwrRow, BaselineRow, TrainingLoadRow
from app.domain.algo_version import ACWR_VERSION
from app.domain.baseline import with_thresholds
from app.schemas.domain import AcwrSnapshot, Baseline, TrainingLoad


# ---------------------------- 基线 ----------------------------
def upsert_baseline(session: Session, b: Baseline) -> None:
    row = session.exec(
        select(BaselineRow).where(
            BaselineRow.metric == b.metric, BaselineRow.version == b.version
        )
    ).first()
    data = {
        "window_days": b.window_days,
        "mean": b.mean,
        "std": b.std,
        "p10": b.p10,
        "p90": b.p90,
        "mature": b.mature,
        "computed_at": b.computed_at,
    }
    if row is None:
        session.add(BaselineRow(metric=b.metric, version=b.version, **data))
    else:
        for k, v in data.items():
            setattr(row, k, v)
        session.add(row)
    session.commit()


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
    out: dict[str, Baseline] = {}
    for metric in ("hrv_last_night_avg", "resting_heart_rate", "sleep_duration_sec"):
        b = latest_baseline(session, metric)
        if b is not None:
            out[metric] = b
    return out


# ---------------------------- 负荷 / ACWR ----------------------------
def upsert_load(session: Session, load: TrainingLoad) -> None:
    row = session.exec(
        select(TrainingLoadRow).where(TrainingLoadRow.date == load.date)
    ).first()
    data = {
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
    }
    if row is None:
        session.add(TrainingLoadRow(date=load.date, **data))
    else:
        for k, v in data.items():
            setattr(row, k, v)
        session.add(row)
    session.commit()


def upsert_acwr(session: Session, snap: AcwrSnapshot) -> None:
    row = session.exec(select(AcwrRow).where(AcwrRow.date == snap.date)).first()
    data = {
        "ctl_42d": snap.ctl_42d,
        "atl_7d": snap.atl_7d,
        "tsb_42d": snap.tsb_42d,
        "acwr_42d": snap.acwr_42d,
        "monotony_7d": snap.monotony_7d,
        "weekly_strain": snap.weekly_strain,
        "acwr_uncertain": snap.acwr_uncertain,
        "acwr_version": ACWR_VERSION,
    }
    if row is None:
        session.add(AcwrRow(date=snap.date, **data))
    else:
        for k, v in data.items():
            setattr(row, k, v)
        session.add(row)
    session.commit()


def load_acwr(session: Session, day: dt.date) -> AcwrSnapshot | None:
    """取某日的 ACWR 快照；无记录返回 ``None``（不伪造 0）。"""
    row = session.exec(select(AcwrRow).where(AcwrRow.date == day)).first()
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
    if not isinstance(data, dict):
        return {}
    return {str(k): float(v) for k, v in data.items() if isinstance(v, (int, float))}


def load_range(session: Session, start: dt.date, end: dt.date) -> list[TrainingLoad]:
    rows = session.exec(
        select(TrainingLoadRow)
        .where(TrainingLoadRow.date >= start, TrainingLoadRow.date <= end)
        .order_by(TrainingLoadRow.date)  # type: ignore[attr-defined]
    ).all()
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
        for r in rows
    ]
