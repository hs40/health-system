"""五项长期实测目标进展（v4.0 日报/周报/月报共用口径，不读取计划草稿）。"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

from sqlmodel import Session, select

from app.db.models import ExerciseE1rmHistoryRow, FitnessBenchmarkRow, TrainingLoadRow
from app.domain.season_policy import get_season_policy, season_weights_for
from app.schemas.domain import StandardDaily
from app.storage.standard_store import load_standard_range

GOAL_SPEC: dict[str, dict[str, Any]] = {
    "cardio": {
        "label": "心肺功能", "unit": "EF", "direction": "up",
        "hint": "优先采用实测跑步效率系数 EF；无室外跑时回退区间平均静息心率",
    },
    "fatLossMuscle": {
        "label": "减脂增肌", "unit": "kg", "direction": "down",
        "hint": "区间平均体重（配合体脂/力量有效硬组数评估体成分）",
    },
    "flexibility": {
        "label": "柔韧度", "unit": "cm", "direction": "up",
        "hint": "坐位体前屈/踝背屈实测值（或实测柔韧拉伸训练次数）",
    },
    "muscleEndurance": {
        "label": "肌肉耐力", "unit": "sets", "direction": "up",
        "hint": "肌耐力测试分或实测 17 肌群有效硬组数（>=60% 1RM / >=12次）",
    },
    "maxStrength": {
        "label": "最大力量", "unit": "kg", "direction": "up",
        "hint": (
            "实测复合动作 e1RM（r_eff <= 10）；无满足条件组次时取实测力量总吨位 Volume Load (kg)"
        ),
    },
}
_FLEX_TOKENS = ("yoga", "mobility", "flexibility", "stretch", "pilates")
_INSUFFICIENT: tuple[None, str, dict[str, Any]] = (None, "insufficient", {})


def _measured(
    val: float, unit: str, direction: str, metric: str
) -> tuple[float, str, dict[str, Any]]:
    return val, "measured", {"unit": unit, "direction": direction, "metric": metric}


def _effective_sets_total(row: TrainingLoadRow) -> float:
    if not row.effective_hard_sets_json:
        return 0.0
    try:
        parsed = json.loads(row.effective_hard_sets_json)
    except json.JSONDecodeError:
        return 0.0
    return float(sum(float(v or 0.0) for v in parsed.values())) if isinstance(parsed, dict) else 0.0


def _flexibility_activity_count(row: TrainingLoadRow) -> float:
    raw = row.by_sport or {}
    items = raw.get("items") if isinstance(raw, dict) else None
    sport_map = items if isinstance(items, dict) else raw
    return float(
        sum(1 for k in (sport_map or {}) if any(tok in str(k).lower() for tok in _FLEX_TOKENS))
    )


def _load_window(session: Session, start: dt.date, end: dt.date):  # noqa: ANN202
    dailies = load_standard_range(session, start, end)
    loads = list(session.exec(
        select(TrainingLoadRow).where(TrainingLoadRow.date >= start, TrainingLoadRow.date <= end)
    ).all())
    bms = list(session.exec(
        select(FitnessBenchmarkRow)
        .where(FitnessBenchmarkRow.test_date >= start, FitnessBenchmarkRow.test_date <= end)
        .order_by(FitnessBenchmarkRow.test_date.desc())  # type: ignore[attr-defined]
    ).all())
    e1rms = list(session.exec(
        select(ExerciseE1rmHistoryRow).where(
            ExerciseE1rmHistoryRow.date >= start, ExerciseE1rmHistoryRow.date <= end
        )
    ).all())
    return dailies, loads, bms, e1rms


def _measure_window(
    key: str, dailies: list[StandardDaily], loads: list[TrainingLoadRow],
    benchmarks: list[FitnessBenchmarkRow], e1rms: list[ExerciseE1rmHistoryRow],
    *, preferred_metric: str | None = None,
) -> tuple[float | None, str, dict[str, Any]]:
    if key == "cardio":
        efs = [float(r.aerobic_efficiency) for r in loads if r.aerobic_efficiency is not None]
        if preferred_metric != "rhr_bpm" and efs:
            return _measured(round(sum(efs) / len(efs), 3), "EF", "up", "aerobic_efficiency")
        rhrs = [float(d.resting_heart_rate) for d in dailies if d.resting_heart_rate is not None]
        if preferred_metric != "aerobic_efficiency" and rhrs:
            return _measured(round(sum(rhrs) / len(rhrs), 1), "bpm", "down", "rhr_bpm")
    elif key == "fatLossMuscle":
        if weights := [float(d.weight_kg) for d in dailies if d.weight_kg is not None]:
            return _measured(round(sum(weights) / len(weights), 2), "kg", "down", "weight_kg")
    elif key == "flexibility":
        flex_bm = [b for b in benchmarks if b.category == "flexibility"]
        if preferred_metric != "mobility_sessions" and flex_bm:
            b0 = flex_bm[0]
            return _measured(round(float(b0.value), 1), b0.unit or "cm", "up", b0.metric_key)
        mob_cnt = sum(_flexibility_activity_count(r) for r in loads)
        if preferred_metric in (None, "mobility_sessions") and mob_cnt > 0:
            return _measured(float(int(mob_cnt)), "次", "up", "mobility_sessions")
    elif key == "muscleEndurance":
        me_bm = [b for b in benchmarks if b.category == "muscular_endurance"]
        if preferred_metric != "effective_hard_sets" and me_bm:
            b0 = me_bm[0]
            return _measured(round(float(b0.value), 1), b0.unit or "次", "up", b0.metric_key)
        if (sets_sum := sum(_effective_sets_total(r) for r in loads)) > 0:
            return _measured(round(sets_sum, 1), "sets", "up", "effective_hard_sets")
    elif key == "maxStrength":
        if preferred_metric != "strength_volume_load" and e1rms:
            return _measured(round(max(float(e.e1rm_kg) for e in e1rms), 2), "kg", "up", "e1rm_kg")
        vols = [
            float(r.strength_volume_load_kg)
            for r in loads
            if r.strength_volume_load_kg is not None and r.strength_volume_load_kg > 0
        ]
        if vols:
            return _measured(round(sum(vols), 1), "kg", "up", "strength_volume_load")
    return _INSUFFICIENT


def load_goal_progress(
    session: Session, start: dt.date, end: dt.date, *, prev_start: dt.date | None = None
) -> dict[str, Any]:
    """五项长期实测目标进展（结构化，供日报/周报/月报共用）。"""
    span_days = (end - start).days + 1
    prev_start = prev_start or (start - dt.timedelta(days=span_days))
    prev_end = prev_start + dt.timedelta(days=span_days - 1)
    cur_win = _load_window(session, start, end)
    prev_win = _load_window(session, prev_start, prev_end)
    policy, weights = get_season_policy(end), season_weights_for(end)

    out: dict[str, Any] = {}
    for key, spec in GOAL_SPEC.items():
        value, source, cur_over = _measure_window(key, *cur_win)
        baseline, _, _ = _measure_window(key, *prev_win, preferred_metric=cur_over.get("metric"))
        delta = round(value - baseline, 2) if (value is not None and baseline is not None) else None
        limitations = (
            ["本期该指标无实测数据，无法评估进展"] if value is None
            else (["缺少上一等长区间同口径基线，暂不显示变化量"] if baseline is None else [])
        )
        out[key] = {
            **spec, **cur_over, "value": value, "baseline": baseline, "delta": delta,
            "source": source if value is not None else "insufficient",
            "weight": round(float(weights.get(key, 0.0)), 4),
            "season": policy.season, "policy_version": policy.version,
            "baseline_start": prev_start.isoformat(), "baseline_end": prev_end.isoformat(),
            "range_start": start.isoformat(), "range_end": end.isoformat(),
            "limitations": limitations,
        }
    return out
