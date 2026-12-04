"""历史运动能力分层回溯与基线总结（纯计算、无 IO）。

分层策略（用户确认）：
1. **近 8–12 周窗口（默认 84 天）**：评估当前真实起步强度、周频次、心肺配速/心率与哑铃力量状态；
2. **全历史峰值层**：识别历史最高有氧距离、历史最佳静息心率、峰值 CTL，判断体能潜力与回归空间。
注意：所有产出均只含聚合指标，**严禁携带 activityId 或逐秒数组**。
"""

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

    recent_dailies = [d for d in dailies if recent_start <= d.date <= as_of]
    all_dailies = [d for d in dailies if d.date <= as_of]

    rhr_vals = [d.resting_heart_rate for d in recent_dailies if d.resting_heart_rate is not None]
    hrv_vals = [d.hrv_last_night_avg for d in recent_dailies if d.hrv_last_night_avg is not None]
    sleep_h_vals = [
        round(d.sleep_duration_sec / 3600.0, 2)
        for d in recent_dailies
        if d.sleep_duration_sec is not None and d.sleep_duration_sec > 0
    ]
    sleep_score_vals = [d.sleep_score for d in recent_dailies if d.sleep_score is not None]
    weight_vals = [d.weight_kg for d in recent_dailies if d.weight_kg is not None]

    # 活动汇总
    recent_counts: Counter[str] = Counter()
    recent_run_durations: list[float] = []
    recent_run_distances_km: list[float] = []
    recent_run_hrs: list[float] = []
    recent_run_paces: list[float] = []
    recent_str_durations: list[float] = []
    exercise_counter: Counter[str] = Counter()

    all_counts: Counter[str] = Counter()
    longest_run_km = 0.0
    longest_run_min = 0.0

    for day, acts in activities_by_day.items():
        if day > as_of:
            continue
        in_recent = day >= recent_start
        for a in acts:
            if not isinstance(a, dict):
                continue
            type_key = str((a.get("activityType") or {}).get("typeKey") or "other")
            bucket = _sport_bucket(type_key)
            dur_sec = float(a.get("durationSeconds") or a.get("duration") or 0.0)
            dur_min = dur_sec / 60.0 if dur_sec > 0 else 0.0
            dist_m = float(a.get("distance") or 0.0)
            dist_km = dist_m / 1000.0 if dist_m > 0 else 0.0
            avg_hr = a.get("averageHR")

            all_counts[bucket] += 1
            if bucket == "running":
                longest_run_km = max(longest_run_km, dist_km)
                longest_run_min = max(longest_run_min, dur_min)

            if not in_recent:
                continue

            recent_counts[bucket] += 1
            if bucket == "running" and dur_min > 0:
                recent_run_durations.append(dur_min)
                if dist_km > 0:
                    recent_run_distances_km.append(dist_km)
                    if dist_km >= 1.0:
                        recent_run_paces.append(dur_min / dist_km)
                if avg_hr is not None and float(avg_hr) > 0:
                    recent_run_hrs.append(float(avg_hr))
            elif bucket == "strength" and dur_min > 0:
                recent_str_durations.append(dur_min)
                for ex in a.get("summarizedExerciseSets") or []:
                    if not isinstance(ex, dict):
                        continue
                    cat = str(ex.get("category") or "")
                    sub = str(ex.get("subCategory") or "")
                    if cat:
                        exercise_counter[f"{cat}/{sub}" if sub else cat] += int(
                            ex.get("sets") or 1
                        )

    recent_total_sessions = (
        recent_counts["running"]
        + recent_counts["strength"]
        + recent_counts["mobility"]
        + recent_counts["cardio_other"]
    )
    load_now = load_metrics_on(loads, as_of)

    # 历史最佳 28 天 RHR 与峰值负荷
    best_rhr_28d: float | None = None
    all_rhr_sorted = sorted(
        [(d.date, d.resting_heart_rate) for d in all_dailies if d.resting_heart_rate is not None],
        key=lambda x: x[0],
    )
    if len(all_rhr_sorted) >= 14:
        for i in range(13, len(all_rhr_sorted)):
            win = [v for _, v in all_rhr_sorted[max(0, i - 27) : i + 1]]
            avg_v = sum(win) / len(win)
            best_rhr_28d = avg_v if best_rhr_28d is None else min(best_rhr_28d, avg_v)

    peak_day_load = max(
        (float(v) for d, v in loads.items() if d <= as_of),
        default=0.0,
    )

    return {
        "as_of": as_of.isoformat(),
        "recent_window_days": recent_days,
        "history_days": len(all_dailies),
        "recent": {
            "weekly_avg_sessions": round(recent_total_sessions / weeks, 1),
            "sessions_by_sport": dict(recent_counts),
            "running": {
                "count": recent_counts["running"],
                "weekly_avg_km": round(sum(recent_run_distances_km) / weeks, 1),
                "avg_distance_km": (
                    round(sum(recent_run_distances_km) / len(recent_run_distances_km), 2)
                    if recent_run_distances_km
                    else None
                ),
                "longest_km": (
                    round(max(recent_run_distances_km), 2) if recent_run_distances_km else None
                ),
                "avg_duration_min": (
                    round(sum(recent_run_durations) / len(recent_run_durations), 1)
                    if recent_run_durations
                    else None
                ),
                "avg_hr": (
                    round(sum(recent_run_hrs) / len(recent_run_hrs), 1)
                    if recent_run_hrs
                    else None
                ),
                "avg_pace_min_per_km": (
                    round(sum(recent_run_paces) / len(recent_run_paces), 2)
                    if recent_run_paces
                    else None
                ),
            },
            "strength": {
                "count": recent_counts["strength"],
                "avg_duration_min": (
                    round(sum(recent_str_durations) / len(recent_str_durations), 1)
                    if recent_str_durations
                    else None
                ),
                "top_exercises": [k for k, _ in exercise_counter.most_common(6)],
            },
            "mobility_count": recent_counts["mobility"],
            "recovery": {
                "rhr_avg": round(sum(rhr_vals) / len(rhr_vals), 1) if rhr_vals else None,
                "hrv_avg": round(sum(hrv_vals) / len(hrv_vals), 1) if hrv_vals else None,
                "sleep_hours_avg": (
                    round(sum(sleep_h_vals) / len(sleep_h_vals), 1) if sleep_h_vals else None
                ),
                "sleep_score_avg": (
                    round(sum(sleep_score_vals) / len(sleep_score_vals), 1)
                    if sleep_score_vals
                    else None
                ),
                "weight_latest_kg": round(weight_vals[-1], 1) if weight_vals else None,
            },
            "load_state": load_now,
        },
        "all_time_peaks": {
            "total_activities_by_sport": dict(all_counts),
            "longest_run_km": round(longest_run_km, 2) if longest_run_km > 0 else None,
            "longest_run_min": round(longest_run_min, 1) if longest_run_min > 0 else None,
            "best_28d_rhr": round(best_rhr_28d, 1) if best_rhr_28d is not None else None,
            "peak_day_load": round(peak_day_load, 1),
        },
    }


def build_fallback_capability_assessment(summary: dict[str, Any]) -> dict[str, Any]:
    """当大模型不可用时，基于本地统计生成的结构化运动能力档案。"""
    rec = summary.get("recent") or {}
    run = rec.get("running") or {}
    str_info = rec.get("strength") or {}
    load_state = rec.get("load_state") or {}
    ctl = float(load_state.get("ctl") or 0.0)
    weekly_freq = float(rec.get("weekly_avg_sessions") or 0.0)

    if (run.get("weekly_avg_km") or 0) >= 20 or ctl >= 35:
        aerobic_level = "中阶有氧基础（可承受规律有氧与阈值间歇）"
        run_easy_min = 45
    elif (run.get("count") or 0) >= 4 or ctl >= 15:
        aerobic_level = "初-中阶恢复/建立期（宜先稳固 Z2 有氧再逐步加入间歇）"
        run_easy_min = 40
    else:
        aerobic_level = "有氧重建起步期（建议从 40min Z2 低冲击跑起步）"
        run_easy_min = 40

    if (str_info.get("count") or 0) >= 8:
        strength_level = "具备持续力量训练习惯（适合 3–4 组复合动作 + 渐进超负荷）"
    elif (str_info.get("count") or 0) >= 2:
        strength_level = "规律居家力量基础（建议哑铃中等档位 8–12RM 复合循环）"
    else:
        strength_level = "力量激活起步期（建议轻中等哑铃+自重，优先建立动作稳定）"

    mob_cnt = int(rec.get("mobility_count") or 0)
    flexibility_level = (
        "有定期柔韧训练" if mob_cnt >= 4 else "柔韧专项偏少，需在每周课表强制嵌入拉伸"
    )

    return {
        "aerobic_level": aerobic_level,
        "strength_level": strength_level,
        "flexibility_level": flexibility_level,
        "starting_guidelines": {
            "weekly_sessions_target": 5 if weekly_freq >= 4.0 else 4,
            "easy_run_duration_min": run_easy_min,
            "interval_ready": (run.get("count") or 0) >= 4 and ctl >= 15,
            "dumbbell_start_note": "优先 4.0 / 8.0 kg 复合推拉蹲起步，按 2.5–9.5 kg 八档稳步进阶",
        },
        "strengths": [
            f"近 12 周平均每周训练 {weekly_freq:.1f} 次，当前体能基线 CTL={ctl:.1f}",
        ],
        "weaknesses": [
            "柔韧度专项记录偏少" if mob_cnt < 4 else "需关注高强度与恢复平衡",
        ],
        "summary": (
            f"基于近 {summary.get('recent_window_days', 84)} 天与"
            f"全历史 {summary.get('history_days', 0)} 天数据回溯："
            f"{aerobic_level}；{strength_level}。当前 CTL={ctl:.1f}。"
        ),
        "recommendations": [
            "严格围绕「心肺 > 减脂增肌 > 柔韧 > 肌耐力 > 最大力量」安排"
            "每周 4–5 练（2–3 跑 + 2 力量，留足 2–3 天休息，每次 40–60min）",
            "力量日建议 19:30 前完成、组间休 60–90s；禁止连续两天力量或高强度跑次日力量",
            "每次力量课末尾保留 10min 全身柔韧拉伸，减量周加入独立 40min 深度拉伸课",
            "夜班当日及次日避免安排 Z4/Z5 高强度间歇或大重量力竭组",
        ],
        "source": "fallback_rule",
    }
