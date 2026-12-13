"""日报子系统 · 训练负荷与 42d/7d EWMA ACWR 计算与落库。

口径：当日负荷按单活动标准化到 0–100 后分运动求和并跨运动汇总（无活动返回 None）；
ACWR 采用单轨 EWMA（τ=7/42，84 天预热）；不可计算活动随 not_computable 一并落库。
"""

from __future__ import annotations

import datetime as dt

from sqlmodel import Session

from app.config import Settings
from app.domain.load import CHRONIC_CTL_DAYS, METHOD_MIXED, acwr_for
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


def refresh_acwr(session: Session, day: dt.date) -> AcwrSnapshot | None:
    """按当前负荷序列重算某日单轨 42d/7d ACWR 与 Foster 单一性并落库。"""
    start = day - dt.timedelta(days=CHRONIC_CTL_DAYS * 2)
    history = load_range(session, start, day)
    if not history:
        return None
    st = acwr_for({x.date: x.combined for x in history}, day, lookback_start=start)
    snap = AcwrSnapshot(
        date=day, ctl_42d=st.chronic_ewma, atl_7d=st.acute_ewma, tsb_42d=st.tsb_42d,
        acwr_42d=st.ratio, monotony_7d=st.monotony_7d, weekly_strain=st.weekly_strain,
        acwr_uncertain=st.acwr_uncertain, sufficient=st.sufficient, note=st.note,
    )
    upsert_acwr(session, snap)
    return snap


def compute_day_load(
    session: Session, day: dt.date, sd: StandardDaily, settings: Settings
) -> TrainingLoad | None:
    """标准化当日活动并落库负荷；无活动返回 None。"""
    daily = standardize_day_activities(
        settings.raw_data_dir / "garmin", day, sd,
        body_weight_kg=latest_weight(session, day) or sd.weight_kg,
        session=session, settings=settings,
    )
    if not (daily.contributions or daily.not_computable):
        return None
    load = TrainingLoad(
        date=day, by_sport=daily.by_sport, combined=daily.total, method=METHOD_MIXED,
        not_computable=[c.to_dict() for c in daily.not_computable],
        unverified_sports=daily.unverified_sports, load_model_version=daily.load_model_version,
        hrss_load=daily.hrss_load, iwvl_load=daily.iwvl_load, estimated_srpe=daily.estimated_srpe,
        effective_hard_sets=daily.effective_hard_sets, aerobic_efficiency=daily.aerobic_efficiency,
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
