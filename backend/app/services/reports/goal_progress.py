"""五项长期实测目标进展（v4.0 日报/周报/月报共用口径）。

严格实测原则（蓝图 §2.3 / §4.4 / §6）：
- **绝不读取** ``TrainingSessionRow``（计划草稿）；
- 五项目标与 ``season_policy`` 保持一致：
  1. ``cardio``          心肺耐力   实测跑力 EF（无室外跑时回退区间平均静息心率 RHR）；
  2. ``fatLossMuscle``   减脂塑形   实测体重均值 + 周变化率；
  3. ``flexibility``     柔韧度     实测体前屈/踝背屈基准测试或实际拉伸/瑜伽活动次数；
  4. ``muscleEndurance`` 肌肉耐力   实测肌耐力基准分或实测有效硬组数（17 肌群累计）；
  5. ``maxStrength``     最大力量   实测复合动作 e1RM（无 e1RM 时用实测力量 IWVL）。
- 基线 = 紧邻的前一个等长区间；无该区间数据时 baseline/delta 为 None，不编造 0。
"""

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
        "label": "心肺功能",
        "unit": "EF",
        "direction": "up",
        "hint": "优先采用实测跑步效率系数 EF；无室外跑时回退区间平均静息心率",
    },
    "fatLossMuscle": {
        "label": "减脂增肌",
        "unit": "kg",
        "direction": "down",
        "hint": "区间平均体重（配合体脂/力量有效硬组数评估体成分）",
    },
    "flexibility": {
        "label": "柔韧度",
        "unit": "cm",
        "direction": "up",
        "hint": "坐位体前屈/踝背屈实测值（或实测柔韧拉伸训练次数）",
    },
    "muscleEndurance": {
        "label": "肌肉耐力",
        "unit": "sets",
        "direction": "up",
        "hint": "肌耐力测试分或实测 17 肌群有效硬组数（>=60% 1RM / >=12次）",
    },
    "maxStrength": {
        "label": "最大力量",
        "unit": "kg",
        "direction": "up",
        "hint": "实测复合动作 e1RM（r_eff <= 10）；无满足条件组次时取实测力量 IWVL",
    },
}


def _loads_by_date(
    session: Session, start: dt.date, end: dt.date
) -> dict[dt.date, TrainingLoadRow]:
    rows = session.exec(
        select(TrainingLoadRow)
        .where(TrainingLoadRow.date >= start, TrainingLoadRow.date <= end)
    ).all()
    return {r.date: r for r in rows}


def _benchmarks_in_range(
    session: Session, start: dt.date, end: dt.date
) -> list[FitnessBenchmarkRow]:
    return list(
        session.exec(
            select(FitnessBenchmarkRow)
            .where(
                FitnessBenchmarkRow.test_date >= start,
                FitnessBenchmarkRow.test_date <= end,
            )
            .order_by(FitnessBenchmarkRow.test_date.desc())  # type: ignore[attr-defined]
        ).all()
    )


def _e1rms_in_range(
    session: Session, start: dt.date, end: dt.date
) -> list[ExerciseE1rmHistoryRow]:
    return list(
        session.exec(
            select(ExerciseE1rmHistoryRow)
            .where(
                ExerciseE1rmHistoryRow.date >= start,
                ExerciseE1rmHistoryRow.date <= end,
            )
        ).all()
    )


def _effective_sets_total(row: TrainingLoadRow) -> float:
    raw = row.effective_hard_sets_json
    if not raw:
        return 0.0
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return 0.0
    if not isinstance(parsed, dict):
        return 0.0
    return float(sum(float(v or 0.0) for v in parsed.values()))


def _flexibility_activity_count(row: TrainingLoadRow) -> float:
    by_sport = row.by_sport or {}
    cnt = 0.0
    for k in by_sport:
        kl = str(k).lower()
        if any(tok in kl for tok in ("yoga", "mobility", "flexibility", "stretch", "pilates")):
            cnt += 1.0
    return cnt


def _measure_window(
    key: str,
    dailies: list[StandardDaily],
    loads: list[TrainingLoadRow],
    benchmarks: list[FitnessBenchmarkRow],
    e1rms: list[ExerciseE1rmHistoryRow],
    *,
    preferred_metric: str | None = None,
) -> tuple[float | None, str, dict[str, Any]]:
    """返回 ``(value, source, overrides)``；无实测数据时返回 ``(None, "insufficient", {})``。"""
    if key == "cardio":
        efs = [float(r.aerobic_efficiency) for r in loads if r.aerobic_efficiency is not None]
        if preferred_metric != "rhr_bpm" and efs:
            return round(sum(efs) / len(efs), 3), "measured", {
                "unit": "EF",
                "direction": "up",
                "metric": "aerobic_efficiency",
            }
        rhrs = [float(d.resting_heart_rate) for d in dailies if d.resting_heart_rate is not None]
        if preferred_metric != "aerobic_efficiency" and rhrs:
            return round(sum(rhrs) / len(rhrs), 1), "measured", {
                "unit": "bpm",
                "direction": "down",
                "metric": "rhr_bpm",
            }
        return None, "insufficient", {}

    if key == "fatLossMuscle":
        weights = [float(d.weight_kg) for d in dailies if d.weight_kg is not None]
        if weights:
            return round(sum(weights) / len(weights), 2), "measured", {
                "unit": "kg",
                "direction": "down",
                "metric": "weight_kg",
            }
        return None, "insufficient", {}

    if key == "flexibility":
        flex_bm = [b for b in benchmarks if b.category == "flexibility"]
        if preferred_metric != "mobility_sessions" and flex_bm:
            b0 = flex_bm[0]
            return round(float(b0.value), 1), "measured", {
                "unit": b0.unit or "cm",
                "direction": "up",
                "metric": b0.metric_key,
            }
        mob_cnt = sum(_flexibility_activity_count(r) for r in loads)
        if preferred_metric is None and mob_cnt > 0:
            return float(int(mob_cnt)), "measured", {
                "unit": "次",
                "direction": "up",
                "metric": "mobility_sessions",
            }
        if preferred_metric == "mobility_sessions" and mob_cnt > 0:
            return float(int(mob_cnt)), "measured", {
                "unit": "次",
                "direction": "up",
                "metric": "mobility_sessions",
            }
        return None, "insufficient", {}

    if key == "muscleEndurance":
        me_bm = [b for b in benchmarks if b.category == "muscular_endurance"]
        if preferred_metric != "effective_hard_sets" and me_bm:
            b0 = me_bm[0]
            return round(float(b0.value), 1), "measured", {
                "unit": b0.unit or "次",
                "direction": "up",
                "metric": b0.metric_key,
            }
        sets_sum = sum(_effective_sets_total(r) for r in loads)
        if sets_sum > 0:
            return round(sets_sum, 1), "measured", {
                "unit": "sets",
                "direction": "up",
                "metric": "effective_hard_sets",
            }
        return None, "insufficient", {}

    if key == "maxStrength":
        if preferred_metric != "strength_iwvl" and e1rms:
            peak = max(float(e.e1rm_kg) for e in e1rms)
            return round(peak, 2), "measured", {
                "unit": "kg",
                "direction": "up",
                "metric": "e1rm_kg",
            }
        iwvls = [float(r.iwvl_load) for r in loads if r.iwvl_load is not None and r.iwvl_load > 0]
        if iwvls:
            return round(sum(iwvls), 1), "measured", {
                "unit": "IWVL",
                "direction": "up",
                "metric": "strength_iwvl",
            }
        return None, "insufficient", {}

    return None, "insufficient", {}


def load_goal_progress(
    session: Session, start: dt.date, end: dt.date, *, prev_start: dt.date | None = None
) -> dict[str, Any]:
    """五项长期实测目标进展（结构化，供日报/周报/月报共用）。"""
    span_days = (end - start).days + 1
    if prev_start is None:
        prev_start = start - dt.timedelta(days=span_days)
    prev_end = prev_start + dt.timedelta(days=span_days - 1)

    cur_dailies = load_standard_range(session, start, end)
    prev_dailies = load_standard_range(session, prev_start, prev_end)

    cur_loads_map = _loads_by_date(session, start, end)
    prev_loads_map = _loads_by_date(session, prev_start, prev_end)
    cur_loads = list(cur_loads_map.values())
    prev_loads = list(prev_loads_map.values())

    cur_bms = _benchmarks_in_range(session, start, end)
    prev_bms = _benchmarks_in_range(session, prev_start, prev_end)

    cur_e1rms = _e1rms_in_range(session, start, end)
    prev_e1rms = _e1rms_in_range(session, prev_start, prev_end)

    season_policy = get_season_policy(end)
    weights = season_weights_for(end)

    out: dict[str, Any] = {}
    for key, spec in GOAL_SPEC.items():
        value, source, cur_over = _measure_window(
            key, cur_dailies, cur_loads, cur_bms, cur_e1rms
        )
        metric_used = cur_over.get("metric")
        baseline, _, _ = _measure_window(
            key,
            prev_dailies,
            prev_loads,
            prev_bms,
            prev_e1rms,
            preferred_metric=metric_used,
        )
        delta = round(value - baseline, 2) if (value is not None and baseline is not None) else None
        limitations: list[str] = []
        if value is None:
            limitations.append("本期该指标无实测数据，无法评估进展")
        if baseline is None and value is not None:
            limitations.append("缺少上一等长区间同口径基线，暂不显示变化量")
        out[key] = {
            **spec,
            **cur_over,
            "value": value,
            "baseline": baseline,
            "delta": delta,
            "source": source if value is not None else "insufficient",
            "weight": round(float(weights.get(key, 0.0)), 4),
            "season": season_policy.season,
            "policy_version": season_policy.version,
            "baseline_start": prev_start.isoformat(),
            "baseline_end": prev_end.isoformat(),
            "range_start": start.isoformat(),
            "range_end": end.isoformat(),
            "limitations": limitations,
        }
    return out
