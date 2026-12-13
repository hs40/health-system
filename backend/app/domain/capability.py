"""历史运动能力分层回溯与基线总结（纯计算、无 IO；不含 activityId 或逐秒数组）。"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from typing import Any

from app.domain.load.acwr import load_metrics_on
from app.schemas.domain import StandardDaily


def _sport_bucket(type_key: str) -> str:
    k = (type_key or "").lower()
    if "run" in k:
        return "running"
    if "strength" in k:
        return "strength"
    if any(t in k for t in ("yoga", "stretch", "mobility", "pilates")):
        return "mobility"
    if any(t in k for t in ("cardio", "cycling", "swim", "hiit", "hiking", "elliptical")):
        return "cardio_other"
    return "other"


def _avg(vals: list[float], digits: int = 1) -> float | None:
    return round(sum(vals) / len(vals), digits) if vals else None


def summarize_history(
    dailies: list[StandardDaily],
    activities_by_day: dict[dt.date, list[dict[str, Any]]],
    loads: dict[dt.date, float],
    *,
    as_of: dt.date,
    recent_days: int = 84,
) -> dict[str, Any]:
    """聚合近 12 周与全历史峰值运动数据，供 AI 运动能力评估使用。"""
    recent_start = as_of - dt.timedelta(days=recent_days - 1)
    weeks = max(1.0, recent_days / 7.0)
    all_dailies = [d for d in dailies if d.date <= as_of]
    recent_dailies = [d for d in all_dailies if d.date >= recent_start]

    rhr_vals = [float(v) for d in recent_dailies if (v := d.resting_heart_rate) is not None]
    hrv_vals = [float(v) for d in recent_dailies if (v := d.hrv_last_night_avg) is not None]
    sleep_h_vals = [
        round(d.sleep_duration_sec / 3600.0, 2)
        for d in recent_dailies
        if d.sleep_duration_sec is not None and d.sleep_duration_sec > 0
    ]
    sleep_score_vals = [float(d.sleep_score) for d in recent_dailies if d.sleep_score is not None]
    weight_vals = [d.weight_kg for d in recent_dailies if d.weight_kg is not None]

    recent_counts: Counter[str] = Counter()
    all_counts: Counter[str] = Counter()
    exercise_counter: Counter[str] = Counter()
    run_durs: list[float] = []
    run_dists: list[float] = []
    run_hrs: list[float] = []
    run_paces: list[float] = []
    str_durs: list[float] = []
    longest_run_km = longest_run_min = 0.0

    for day, acts in activities_by_day.items():
        if day > as_of:
            continue
        in_recent = day >= recent_start
        for a in acts:
            if not isinstance(a, dict):
                continue
            bucket = _sport_bucket(str((a.get("activityType") or {}).get("typeKey") or "other"))
            dur_sec = float(a.get("durationSeconds") or a.get("duration") or 0.0)
            dur_min = dur_sec / 60.0 if dur_sec > 0 else 0.0
            dist_m = float(a.get("distance") or 0.0)
            dist_km = dist_m / 1000.0 if dist_m > 0 else 0.0

            all_counts[bucket] += 1
            if bucket == "running":
                longest_run_km = max(longest_run_km, dist_km)
                longest_run_min = max(longest_run_min, dur_min)
            if not in_recent:
                continue

            recent_counts[bucket] += 1
            if bucket == "running" and dur_min > 0:
                run_durs.append(dur_min)
                if dist_km > 0:
                    run_dists.append(dist_km)
                    if dist_km >= 1.0:
                        run_paces.append(dur_min / dist_km)
                avg_hr = a.get("averageHR")
                if avg_hr is not None and float(avg_hr) > 0:
                    run_hrs.append(float(avg_hr))
            elif bucket == "strength" and dur_min > 0:
                str_durs.append(dur_min)
                for ex in a.get("summarizedExerciseSets") or []:
                    if isinstance(ex, dict) and (cat := str(ex.get("category") or "")):
                        sub = str(ex.get("subCategory") or "")
                        exercise_counter[f"{cat}/{sub}" if sub else cat] += int(ex.get("sets") or 1)

    recent_total = sum(
        recent_counts[k] for k in ("running", "strength", "mobility", "cardio_other")
    )
    all_rhr = sorted(
        [(d.date, d.resting_heart_rate) for d in all_dailies if d.resting_heart_rate is not None],
        key=lambda x: x[0],
    )
    best_rhr_28d: float | None = None
    if len(all_rhr) >= 14:
        wins = (all_rhr[max(0, i - 27) : i + 1] for i in range(13, len(all_rhr)))
        best_rhr_28d = min(sum(v for _, v in w) / len(w) for w in wins)
    peak_day_load = max((float(v) for d, v in loads.items() if d <= as_of), default=0.0)

    return {
        "as_of": as_of.isoformat(),
        "recent_window_days": recent_days,
        "history_days": len(all_dailies),
        "recent": {
            "weekly_avg_sessions": round(recent_total / weeks, 1),
            "sessions_by_sport": dict(recent_counts),
            "running": {
                "count": recent_counts["running"],
                "weekly_avg_km": round(sum(run_dists) / weeks, 1),
                "avg_distance_km": _avg(run_dists, 2),
                "longest_km": round(max(run_dists), 2) if run_dists else None,
                "avg_duration_min": _avg(run_durs, 1),
                "avg_hr": _avg(run_hrs, 1),
                "avg_pace_min_per_km": _avg(run_paces, 2),
            },
            "strength": {
                "count": recent_counts["strength"],
                "avg_duration_min": _avg(str_durs, 1),
                "top_exercises": [k for k, _ in exercise_counter.most_common(6)],
            },
            "mobility_count": recent_counts["mobility"],
            "recovery": {
                "rhr_avg": _avg(rhr_vals, 1),
                "hrv_avg": _avg(hrv_vals, 1),
                "sleep_hours_avg": _avg(sleep_h_vals, 1),
                "sleep_score_avg": _avg(sleep_score_vals, 1),
                "weight_latest_kg": round(weight_vals[-1], 1) if weight_vals else None,
            },
            "load_state": load_metrics_on(loads, as_of),
        },
        "all_time_peaks": {
            "total_activities_by_sport": dict(all_counts),
            "longest_run_km": round(longest_run_km, 2) if longest_run_km > 0 else None,
            "longest_run_min": round(longest_run_min, 1) if longest_run_min > 0 else None,
            "best_28d_rhr": round(best_rhr_28d, 1) if best_rhr_28d is not None else None,
            "peak_day_load": round(peak_day_load, 1),
        },
    }
