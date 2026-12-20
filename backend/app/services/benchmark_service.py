"""基准测试与复合力量 e1RM 历史追踪服务（v4.0）。"""

from __future__ import annotations

import datetime as dt
import json
import logging
import uuid
from bisect import bisect_right
from pathlib import Path
from typing import Any

from sqlmodel import Session, select

from app.config import Settings
from app.db.models import AthleteProfileRow, ExerciseE1rmHistoryRow, FitnessBenchmarkRow
from app.domain.dates import local_today
from app.domain.strength.assessment import (
    allometric_strength,
    build_recommended_test_workouts,
    estimate_e1rm,
    evaluate_field_benchmarks,
)
from app.domain.strength.exercises import (
    MODE_BODYWEIGHT,
    MODE_MACHINE,
    classify,
    effective_e1rm_load,
    is_compound_key,
)
from app.services.benchmark_auto_service import (
    activity_date_of as _activity_date,
)
from app.services.benchmark_auto_service import (
    auto_derive_benchmarks,
    iter_raw_activity_files,
    schedule_benchmark_test_workout,
)
from app.storage.config_store import (
    KEY_TRAINING_PROFILE,
    effective_training_profile,
    get_config,
    save_profile_settings,
)
from app.storage.standard_store import load_standard_range

logger = logging.getLogger("hs.services.benchmark")
_SYNC_PROFILE_KEYS = frozenset(
    {"lthr_bpm", "lt_pace_sec_per_km", "vo2max_field", "pullup_stage", "pullup_hang_sec"}
)
_INT_PROFILE_KEYS = frozenset({"lthr_bpm", "pullup_stage", "pullup_hang_sec"})

__all__ = [
    "auto_derive_benchmarks", "list_benchmarks", "recompute_e1rm_history",
    "record_benchmark", "schedule_benchmark_test_workout",
]


def _sync_benchmark_to_profile(
    session: Session, *, metric_key: str, value: float, test_date: dt.date
) -> None:
    if metric_key not in _SYNC_PROFILE_KEYS:
        return
    val_clean: int | float = (
        int(round(value)) if metric_key in _INT_PROFILE_KEYS else round(float(value), 2)
    )
    save_profile_settings(session, **{metric_key: val_clean})
    latest_prof = session.exec(
        select(AthleteProfileRow).order_by(  # type: ignore[attr-defined]
            AthleteProfileRow.version.desc(), AthleteProfileRow.assessed_at.desc()
        )
    ).first()
    if latest_prof is not None:
        if metric_key in ("lthr_bpm", "lt_pace_sec_per_km", "vo2max_field"):
            setattr(latest_prof, metric_key, val_clean)
        latest_prof.profile_calibrated_at = dt.datetime.combine(test_date, dt.time(12, 0))
        session.add(latest_prof)


def record_benchmark(
    session: Session, *, test_date: dt.date, category: str, metric_key: str, value: float,
    unit: str = "", body_weight_kg: float | None = None,
    notes: str | None = None, meta: dict[str, Any] | None = None,
) -> FitnessBenchmarkRow:
    """记录一次客观体能/跑力/柔韧基准测试，并自动校准关联档案参数。"""
    row = FitnessBenchmarkRow(
        id=f"bm-{test_date.isoformat()}-{uuid.uuid4().hex[:8]}", test_date=test_date,
        category=str(category).strip(), metric_key=str(metric_key).strip(),
        value=float(value), unit=str(unit or "").strip(),
        body_weight_kg=float(body_weight_kg) if body_weight_kg is not None else None,
        notes=notes, meta_json=json.dumps(meta, ensure_ascii=False) if meta else None,
        created_at=dt.datetime.now(),
    )
    session.add(row)
    _sync_benchmark_to_profile(
        session, metric_key=row.metric_key, value=row.value, test_date=row.test_date
    )
    session.commit()
    session.refresh(row)
    return row


def list_benchmarks(
    session: Session, *, category: str | None = None,
    limit: int = 50, settings: Settings | None = None,
) -> dict[str, Any]:
    """列出近期体能基准测试与自动推导结果，返回分项评估及缺失项推荐测试课。"""
    stmt = select(FitnessBenchmarkRow)
    if category:
        stmt = stmt.where(FitnessBenchmarkRow.category == category)
    rows = session.exec(
        stmt.order_by(  # type: ignore[attr-defined]
            FitnessBenchmarkRow.test_date.desc(), FitnessBenchmarkRow.created_at.desc()
        ).limit(max(1, min(200, int(limit))))
    ).all()
    all_rows = session.exec(
        select(FitnessBenchmarkRow).order_by(  # type: ignore[attr-defined]
            FitnessBenchmarkRow.test_date.asc(), FitnessBenchmarkRow.created_at.asc()
        )
    ).all()
    latest_by_metric: dict[str, float] = {}
    latest_bw: float | None = None
    for r in all_rows:
        latest_by_metric[r.metric_key] = float(r.value)
        if r.body_weight_kg is not None:
            latest_bw = float(r.body_weight_kg)

    age, sex, auto_derived = 40, "male", {}
    if settings is not None:
        prof = effective_training_profile(session, settings)
        age, sex = prof.age, prof.sex
        auto_derived = auto_derive_benchmarks(
            session, Path(settings.raw_data_dir), settings=settings
        )
        for mk, info in auto_derived.items():
            if info.get("value") is not None:
                latest_by_metric.setdefault(mk, float(info["value"]))
        for k, v in (
            ("pullup_stage", prof.pullup_stage), ("pullup_hang_sec", prof.pullup_hang_sec),
            ("lthr_bpm", prof.lthr_bpm), ("lt_pace_sec_per_km", prof.lt_pace_sec_per_km),
        ):
            if v is not None:
                latest_by_metric.setdefault(k, float(v))

    return {
        "items": [
            {
                "id": r.id, "test_date": r.test_date.isoformat(), "category": r.category,
                "metric_key": r.metric_key, "value": float(r.value), "unit": r.unit,
                "body_weight_kg": r.body_weight_kg, "notes": r.notes,
            }
            for r in rows
        ],
        "latest_by_metric": latest_by_metric,
        "evaluation": evaluate_field_benchmarks(
            latest_by_metric, age=age, sex=sex, body_weight_kg=latest_bw
        ),
        "auto_derived": auto_derived,
        "recommended_tests": build_recommended_test_workouts(auto_derived) if auto_derived else [],
    }


def _extract_best_e1rms(
    sets: list[dict[str, Any]], bw: float | None, max_db_kg: float
) -> dict[str, tuple[float, float | None, float, int, float]]:
    best: dict[str, tuple[float, float | None, float, int, float]] = {}
    for item in classify(list(sets)):
        key, reps_tot = str(item.get("exercise_key") or ""), int(item.get("reps") or 0)
        if item.get("tier") != "counted" or not is_compound_key(key, item) or reps_tot <= 0:
            continue
        reps_per_set = max(1, round(reps_tot / max(1, int(item.get("sets") or 1))))
        rir_val, mode = float(item.get("rir") or 0.0), item.get("mode")
        w_kg: float | None = None
        if mode == MODE_MACHINE:
            max_g, vol_g = float(item.get("maxWeight") or 0.0), float(item.get("volume") or 0.0)
            if max_g > 0:
                w_kg = max_g / 1000.0
            elif vol_g > 0:
                w_kg = vol_g / 1000.0 / reps_tot
        elif mode == MODE_BODYWEIGHT:
            added_g = float(item.get("maxWeight") or 0.0)
            w_kg = (added_g / 1000.0) if added_g > 0 else 0.0

        eff_ext_kg, is_bw, eff_bw_factor = effective_e1rm_load(
            item, w_kg, bw, max_single_dumbbell_kg=max_db_kg
        )
        e1rm, reason = estimate_e1rm(
            eff_ext_kg, reps_per_set, rir=rir_val, is_compound=True,
            is_bodyweight=is_bw, body_weight_kg=bw, bw_factor=eff_bw_factor,
        )
        if e1rm is None or reason is not None:
            continue
        eff_src = (
            round(bw * eff_bw_factor + (eff_ext_kg or 0.0), 2)
            if (is_bw and bw is not None) else (eff_ext_kg or 0.0)
        )
        if key not in best or e1rm > best[key][0]:
            best[key] = (e1rm, allometric_strength(e1rm, bw), eff_src, reps_per_set, rir_val)
    return best


def recompute_e1rm_history(
    session: Session, raw_root: Path, *,
    start: dt.date | None = None, end: dt.date | None = None,
    max_single_dumbbell_kg: float | None = None,
) -> dict[str, int]:
    """扫描本地 raw 力量活动，按 r_eff <= 10 + 复合动作门控重算 exercise_e1rm_history。"""
    if not (Path(raw_root) / "garmin" / "activities").exists():
        return {"scanned_days": 0, "upserted": 0}
    if max_single_dumbbell_kg is None:
        raw_w = (get_config(session, KEY_TRAINING_PROFILE) or {}).get("dumbbell_weights_kg")
        max_single_dumbbell_kg = (
            max(float(w) for w in raw_w) if isinstance(raw_w, list) and raw_w else 9.5
        )

    dailies = load_standard_range(session, dt.date(1970, 1, 1), end or local_today())
    bw_by_date = {d.date: float(d.weight_kg) for d in dailies if d.weight_kg is not None}
    bw_dates = sorted(bw_by_date)
    scanned = upserted = 0
    for file_day, acts in iter_raw_activity_files(raw_root, start=start, end=end):
        scanned += 1
        for act in acts or ():
            if not isinstance(act, dict):
                continue
            tk = str((act.get("activityType") or {}).get("typeKey") or "").lower()
            if "strength" not in tk:
                continue
            act_id, sets = str(act.get("activityId") or ""), act.get("summarizedExerciseSets") or []
            if not act_id or not isinstance(sets, list) or not sets:
                continue
            day = _activity_date(act, file_day)
            idx = bisect_right(bw_dates, day) - 1
            bw = bw_by_date[bw_dates[idx]] if idx >= 0 else None
            for ex_key, (e1rm, allo, src_w, src_reps, src_rir) in _extract_best_e1rms(
                sets, bw, float(max_single_dumbbell_kg)
            ).items():
                row = session.exec(
                    select(ExerciseE1rmHistoryRow).where(
                        ExerciseE1rmHistoryRow.activity_id == act_id,
                        ExerciseE1rmHistoryRow.exercise_key == ex_key,
                    )
                ).first()
                if row is None:
                    row = ExerciseE1rmHistoryRow(
                        id=f"e1rm-{act_id}-{ex_key[:40]}", date=day, activity_id=act_id,
                        exercise_key=ex_key, e1rm_kg=e1rm, allometric_score=allo,
                        source_weight_kg=src_w, source_reps=src_reps, source_rir=src_rir,
                        created_at=dt.datetime.now(),
                    )
                else:
                    row.date, row.e1rm_kg, row.allometric_score = day, e1rm, allo
                    row.source_weight_kg, row.source_reps, row.source_rir = src_w, src_reps, src_rir
                session.add(row)
                upserted += 1

    session.commit()
    return {"scanned_days": scanned, "upserted": upserted}
