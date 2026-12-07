"""基准测试与复合力量 e1RM 历史追踪服务（v4.0）。"""

from __future__ import annotations

import datetime as dt
import json
import logging
import uuid
from pathlib import Path
from typing import Any

from sqlmodel import Session, select

from app.config import Settings
from app.db.models import AthleteProfileRow, ExerciseE1rmHistoryRow, FitnessBenchmarkRow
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
    schedule_benchmark_test_workout,
)

__all__ = [
    "auto_derive_benchmarks",
    "list_benchmarks",
    "recompute_e1rm_history",
    "record_benchmark",
    "schedule_benchmark_test_workout",
]
from app.storage.config_store import KEY_TRAINING_PROFILE, get_config, save_profile_settings
from app.storage.standard_store import load_standard_range

logger = logging.getLogger("hs.services.benchmark")

_SYNC_PROFILE_KEYS: frozenset[str] = frozenset(
    {"lthr_bpm", "lt_pace_sec_per_km", "vo2max_field", "pullup_stage", "pullup_hang_sec"}
)


def _sync_benchmark_to_profile(
    session: Session, *, metric_key: str, value: float, test_date: dt.date
) -> None:
    if metric_key not in _SYNC_PROFILE_KEYS:
        return
    if metric_key in ("lthr_bpm", "pullup_stage", "pullup_hang_sec"):
        val_clean: int | float = int(round(value))
    else:
        val_clean = round(float(value), 2)
    save_profile_settings(session, **{metric_key: val_clean})

    latest_prof = session.exec(
        select(AthleteProfileRow).order_by(  # type: ignore[attr-defined]
            AthleteProfileRow.version.desc(), AthleteProfileRow.assessed_at.desc()
        )
    ).first()
    if latest_prof is not None:
        if metric_key == "lthr_bpm":
            latest_prof.lthr_bpm = int(val_clean)
        elif metric_key == "lt_pace_sec_per_km":
            latest_prof.lt_pace_sec_per_km = float(val_clean)
        elif metric_key == "vo2max_field":
            latest_prof.vo2max_field = float(val_clean)
        latest_prof.profile_calibrated_at = dt.datetime.combine(test_date, dt.time(12, 0))
        session.add(latest_prof)


def record_benchmark(
    session: Session,
    *,
    test_date: dt.date,
    category: str,
    metric_key: str,
    value: float,
    unit: str = "",
    body_weight_kg: float | None = None,
    notes: str | None = None,
    meta: dict[str, Any] | None = None,
) -> FitnessBenchmarkRow:
    """记录一次客观体能/跑力/柔韧基准测试，并自动校准关联档案参数。"""
    row = FitnessBenchmarkRow(
        id=f"bm-{test_date.isoformat()}-{uuid.uuid4().hex[:8]}",
        test_date=test_date,
        category=str(category).strip(),
        metric_key=str(metric_key).strip(),
        value=float(value),
        unit=str(unit or "").strip(),
        body_weight_kg=float(body_weight_kg) if body_weight_kg is not None else None,
        notes=notes,
        meta_json=json.dumps(meta, ensure_ascii=False) if meta else None,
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
    session: Session,
    *,
    category: str | None = None,
    limit: int = 50,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """列出近期体能基准测试与自动推导结果，返回分项评估及缺失项推荐测试课。"""
    stmt = select(FitnessBenchmarkRow)
    if category:
        stmt = stmt.where(FitnessBenchmarkRow.category == category)
    rows = list(
        session.exec(
            stmt.order_by(  # type: ignore[attr-defined]
                FitnessBenchmarkRow.test_date.desc(),
                FitnessBenchmarkRow.created_at.desc(),
            ).limit(max(1, min(200, int(limit))))
        ).all()
    )

    all_rows = list(
        session.exec(
            select(FitnessBenchmarkRow).order_by(  # type: ignore[attr-defined]
                FitnessBenchmarkRow.test_date.asc(),
                FitnessBenchmarkRow.created_at.asc(),
            )
        ).all()
    )
    latest_by_metric: dict[str, float] = {}
    latest_bw: float | None = None
    for r in all_rows:
        latest_by_metric[r.metric_key] = float(r.value)
        if r.body_weight_kg is not None:
            latest_bw = float(r.body_weight_kg)

    age = int(getattr(settings, "athlete_age", 40) or 40) if settings else 40
    sex = str(getattr(settings, "athlete_sex", "male") or "male") if settings else "male"
    auto_derived: dict[str, Any] = {}
    if settings is not None:
        from app.storage.config_store import effective_training_profile

        prof = effective_training_profile(session, settings)
        age = prof.age
        sex = prof.sex
        raw_root = Path(settings.raw_data_dir)
        auto_derived = auto_derive_benchmarks(session, raw_root, settings=settings)
        for mk, info in auto_derived.items():
            if info.get("value") is not None:
                latest_by_metric.setdefault(mk, float(info["value"]))
        latest_by_metric.setdefault("pullup_stage", float(prof.pullup_stage))
        latest_by_metric.setdefault("pullup_hang_sec", float(prof.pullup_hang_sec))
        if prof.lthr_bpm is not None:
            latest_by_metric.setdefault("lthr_bpm", float(prof.lthr_bpm))
        if prof.lt_pace_sec_per_km is not None:
            latest_by_metric.setdefault("lt_pace_sec_per_km", float(prof.lt_pace_sec_per_km))

    items = [
        {
            "id": r.id,
            "test_date": r.test_date.isoformat(),
            "category": r.category,
            "metric_key": r.metric_key,
            "value": float(r.value),
            "unit": r.unit,
            "body_weight_kg": r.body_weight_kg,
            "notes": r.notes,
        }
        for r in rows
    ]
    evaluation = evaluate_field_benchmarks(
        latest_by_metric, age=age, sex=sex, body_weight_kg=latest_bw
    )
    recommended_tests = build_recommended_test_workouts(auto_derived) if auto_derived else []
    return {
        "items": items,
        "latest_by_metric": latest_by_metric,
        "evaluation": evaluation,
        "auto_derived": auto_derived,
        "recommended_tests": recommended_tests,
    }


def recompute_e1rm_history(
    session: Session,
    raw_root: Path,
    *,
    start: dt.date | None = None,
    end: dt.date | None = None,
    max_single_dumbbell_kg: float | None = None,
) -> dict[str, int]:
    """扫描本地 raw 力量活动，按 ``r_eff <= 10`` + 复合动作门控重算 ``exercise_e1rm_history``。"""
    act_dir = Path(raw_root) / "garmin" / "activities"
    if not act_dir.exists():
        return {"scanned_days": 0, "upserted": 0}

    if max_single_dumbbell_kg is None:
        cfg_prof = get_config(session, KEY_TRAINING_PROFILE) or {}
        raw_weights = cfg_prof.get("dumbbell_weights_kg")
        if isinstance(raw_weights, list) and raw_weights:
            max_single_dumbbell_kg = max(float(w) for w in raw_weights)
        else:
            max_single_dumbbell_kg = 9.5

    dailies = load_standard_range(session, dt.date(1970, 1, 1), dt.date.today())
    bw_by_date = {d.date: float(d.weight_kg) for d in dailies if d.weight_kg is not None}
    sorted_bw_dates = sorted(bw_by_date)

    def _bw_on(day: dt.date) -> float | None:
        if day in bw_by_date:
            return bw_by_date[day]
        prev = [d for d in sorted_bw_dates if d <= day]
        return bw_by_date[prev[-1]] if prev else None

    scanned = 0
    upserted = 0
    for p in sorted(act_dir.glob("*.json")):
        try:
            file_day = dt.date.fromisoformat(p.stem)
        except ValueError:
            continue
        if start is not None and file_day < start:
            continue
        if end is not None and file_day > end:
            continue
        scanned += 1
        try:
            acts = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(acts, list):
            continue

        for act in acts:
            if not isinstance(act, dict):
                continue
            type_key = str((act.get("activityType") or {}).get("typeKey") or "")
            if "strength" not in type_key.lower():
                continue
            act_id = str(act.get("activityId") or "")
            sets = act.get("summarizedExerciseSets") or []
            if not act_id or not isinstance(sets, list) or not sets:
                continue
            day = _activity_date(act, file_day)
            bw = _bw_on(day)

            best_by_ex: dict[str, tuple[float, float | None, float, int, float]] = {}
            for item in classify(list(sets)):
                key = str(item.get("exercise_key") or "")
                if item.get("tier") != "counted" or not is_compound_key(key, item):
                    continue
                mode = item.get("mode")
                sets_n = max(1, int(item.get("sets") or 1))
                reps_tot = int(item.get("reps") or 0)
                if reps_tot <= 0:
                    continue
                reps_per_set = max(1, round(reps_tot / sets_n))
                rir_val = float(item.get("rir") or 0.0)
                w_kg: float | None = None
                is_bw = False
                if mode == MODE_MACHINE:
                    vol_g = float(item.get("volume") or 0.0)
                    max_g = float(item.get("maxWeight") or 0.0)
                    if max_g > 0:
                        w_kg = max_g / 1000.0
                    elif vol_g > 0 and reps_tot > 0:
                        w_kg = (vol_g / 1000.0) / float(reps_tot)
                elif mode == MODE_BODYWEIGHT:
                    added_g = float(item.get("maxWeight") or 0.0)
                    w_kg = (added_g / 1000.0) if added_g > 0 else 0.0

                eff_ext_kg, is_bw, eff_bw_factor = effective_e1rm_load(
                    item,
                    w_kg,
                    bw,
                    max_single_dumbbell_kg=float(max_single_dumbbell_kg),
                )
                e1rm, reason = estimate_e1rm(
                    eff_ext_kg,
                    reps_per_set,
                    rir=rir_val,
                    is_compound=True,
                    is_bodyweight=is_bw,
                    body_weight_kg=bw,
                    bw_factor=eff_bw_factor,
                )
                if e1rm is None or reason is not None:
                    continue
                allo = allometric_strength(e1rm, bw)
                prev_best = best_by_ex.get(key)
                eff_load_src = eff_ext_kg or 0.0
                if is_bw and bw is not None:
                    eff_load_src = round(
                        bw * eff_bw_factor + (eff_ext_kg or 0.0), 2
                    )
                if prev_best is None or e1rm > prev_best[0]:
                    best_by_ex[key] = (e1rm, allo, eff_load_src, reps_per_set, rir_val)

            for ex_key, (e1rm, allo, src_w, src_reps, src_rir) in best_by_ex.items():
                existing = session.exec(
                    select(ExerciseE1rmHistoryRow).where(
                        ExerciseE1rmHistoryRow.activity_id == act_id,
                        ExerciseE1rmHistoryRow.exercise_key == ex_key,
                    )
                ).first()
                if existing is not None:
                    existing.date = day
                    existing.e1rm_kg = e1rm
                    existing.allometric_score = allo
                    existing.source_weight_kg = src_w
                    existing.source_reps = src_reps
                    existing.source_rir = src_rir
                    session.add(existing)
                else:
                    session.add(
                        ExerciseE1rmHistoryRow(
                            id=f"e1rm-{act_id}-{ex_key[:40]}",
                            date=day,
                            activity_id=act_id,
                            exercise_key=ex_key,
                            e1rm_kg=e1rm,
                            allometric_score=allo,
                            source_weight_kg=src_w,
                            source_reps=src_reps,
                            source_rir=src_rir,
                            created_at=dt.datetime.now(),
                        )
                    )
                upserted += 1

    session.commit()
    return {"scanned_days": scanned, "upserted": upserted}
