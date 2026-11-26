"""训练负荷查询与活动标准化应用服务。

职责：
1. ``build_load_series``：为 ``GET /api/data/load-series`` 组装逐日堆叠负荷 + ACWR 时序
   （从胖路由 ``api/data.py`` 下沉至此）。
2. ``standardize_day_activities``：从本地 raw + FIT laps 计算单日负荷，无需实例化网络适配器。
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from sqlmodel import Session

from app.domain import load as load_domain
from app.domain.algo_version import algo_versions
from app.domain.load import acwr_for, compute_day, hr_mod
from app.domain.load.standardize import DEFAULT_REFERENCE, REFERENCE_LOAD
from app.schemas.domain import StandardDaily
from app.storage import raw_store
from app.storage.activity_source import load_laps
from app.storage.derived_store import load_range

SERIES_WARMUP_DAYS = 56


def standardize_day_activities(
    raw_root: Path,
    day: dt.date,
    sd: StandardDaily | None = None,
    *,
    body_weight_kg: float | None = None,
    raw_activities: list[dict[str, Any]] | None = None,
) -> load_domain.DailyLoad:
    """从本地 Garmin raw + FIT laps 计算当日负荷（不触网）。"""
    raw = (
        raw_activities
        if raw_activities is not None
        else raw_store.read_raw_json(raw_root, "activities", day)
    )
    if not isinstance(raw, list) or not raw:
        return load_domain.aggregate.aggregate([], day)
    laps_by_activity = {
        str(act.get("activityId")): load_laps(raw_root, str(act.get("activityId")))
        for act in raw
        if act.get("activityId") is not None
    }
    weight = body_weight_kg if body_weight_kg is not None else (sd.weight_kg if sd else None)
    return compute_day(
        raw,
        day,
        max_hr=load_domain.hr_mod.MAX_HR,
        rest_hr=load_domain.hr_mod.REST_HR_BASELINE,
        body_weight_kg=weight,
        laps_by_activity=laps_by_activity,
    )


def build_load_series(
    session: Session, start: dt.date, end: dt.date
) -> dict[str, Any]:
    """逐日堆叠负荷 + 固定 D−56 预热 EWMA ACWR 时序。"""
    span = (end - start).days + 1
    warmup_start = start - dt.timedelta(days=SERIES_WARMUP_DAYS)
    loads = load_range(session, warmup_start, end)
    totals = {x.date: x.combined for x in loads}
    by_date = {x.date: x for x in loads}
    states = {
        d: acwr_for(totals, d, lookback_start=d - dt.timedelta(days=SERIES_WARMUP_DAYS))
        for d in (start + dt.timedelta(days=i) for i in range(span))
    }

    days: list[dict[str, Any]] = []
    d = start
    while d <= end:
        row = by_date.get(d)
        st = states.get(d)
        days.append(
            {
                "date": d.isoformat(),
                "total": round(row.combined, 2) if row else 0.0,
                "by_sport": (
                    {k: round(v, 2) for k, v in sorted(row.by_sport.items())}
                    if row
                    else {}
                ),
                "acwr": round(st.ratio, 3) if st and st.ratio is not None else None,
                "acwr_state": st.zone if st else "not_available",
                "acwr_note": (st.note or None) if st else None,
                "not_computable": list(row.not_computable) if row else [],
                "unverified_sports": dict(row.unverified_sports) if row else {},
            }
        )
        d += dt.timedelta(days=1)

    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "days": days,
        "hr_params": hr_mod.params().to_dict(),
        "reference_loads": {
            **{"(default)": DEFAULT_REFERENCE},
            **dict(sorted(REFERENCE_LOAD.items())),
        },
        "algo_versions": algo_versions(),
    }
