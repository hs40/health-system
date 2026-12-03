"""12 周周期化与周课表确定性模板（纯计算、无 IO）。

严格落实用户约束：
- 5 大目标优先级：心肺功能 > 减脂增肌 > 柔韧度 > 肌肉耐力 > 最大力量；
- 每周 4–5 练，每次 40–60 分钟（不区分工作日与周末，尊重夜班轮班标记）；
- 3:1 周期化（每 4 周减量恢复与评估）；
- 兼容 Garmin Venu 3（间歇 RepeatGroupDTO、精确 bpm、哑铃 7 档、柔韧拉伸）。
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from app.domain.prescription import complete_steps
from app.domain.season_policy import build_season_policy
from app.domain.training_profile import TrainingProfile, zone_bounds
from app.schemas.domain import StrengthSet, TrainingSession, WeekPlanDay
from app.schemas.enums import SessionStatus, Sport

_LOAD_FACTORS = [1.00, 1.10, 1.20, 0.80, 1.05, 1.15, 1.25, 0.85, 1.10, 1.20, 1.30, 0.75]
_EVAL_WEEKS = {4, 8, 12}

_PHASE_FOCUS = {
    "base": "有氧心肺底座 + 居家复合增肌 + 全身柔韧建立",
    "build": "间歇/阈值心肺强化 + 肌耐力与减脂增肌并进",
    "peak": "心肺专项峰值 + 最大力量与柔韧巩固",
    "deload": "减量恢复、柔韧拉伸与能力再评估",
}


def phase_of_week(index: int) -> str:
    if (index + 1) % 4 == 0:
        return "deload"
    if index < 4:
        return "base"
    if index < 8:
        return "build"
    return "peak"


def build_macro_weeks(
    start_monday: dt.date,
    *,
    sessions_per_week: int = 5,
    adherence_note: str = "",
) -> list[dict[str, Any]]:
    """生成 12 周宏观周期大纲。"""
    weeks: list[dict[str, Any]] = []
    for i in range(12):
        ws = start_monday + dt.timedelta(days=7 * i)
        phase = phase_of_week(i)
        policy = build_season_policy(ws)
        if phase == "deload":
            run_n, str_n, mob_n = 2, 1, 1
            key_wo = "轻松跑 40min + 40min 深度全身柔韧拉伸"
        elif phase == "base":
            run_n = 2 if sessions_per_week <= 4 else 3
            str_n, mob_n = 2, 0
            key_wo = "Z2 有氧耐力跑 45–50min + 复合增肌循环"
        elif phase == "build":
            run_n = 3 if sessions_per_week >= 5 else 2
            str_n, mob_n = 2, 0
            key_wo = "5×4min Z3/Z4 有氧间歇跑 + 超级组肌耐力"
        else:
            run_n = 3 if sessions_per_week >= 5 else 2
            str_n, mob_n = 2, 0
            key_wo = "5×5min Z3/Z4 阈值间歇 + 大重量低次数复合力量"

        weeks.append(
            {
                "week_index": i + 1,
                "week_start": ws.isoformat(),
                "week_end": (ws + dt.timedelta(days=6)).isoformat(),
                "phase": phase,
                "focus": _PHASE_FOCUS[phase],
                "season": policy.season,
                "season_focus": policy.focus,
                "long_term_priority": list(policy.long_term_priority),
                "target_load_factor": _LOAD_FACTORS[i],
                "evaluation_due": (i + 1) in _EVAL_WEEKS,
                "running_sessions": run_n,
                "strength_sessions": str_n,
                "mobility_sessions": mob_n,
                "key_workout": key_wo,
                "adaptation_note": adherence_note if i == 0 and adherence_note else "",
            }
        )
    return weeks


def _session_run_easy(day: dt.date, minutes: int, prof: TrainingProfile) -> TrainingSession:
    z2 = zone_bounds("Z2", prof) or (129, 142)
    return TrainingSession(
        id=f"session-{day.isoformat()}",
        date=day,
        sport=Sport.RUNNING,
        name=f"有氧基础轻松跑 {minutes}min @{z2[0]}~{z2[1]}",
        target_hr_zone="Z2",
        duration_min=minutes,
        warmup=[{"name": "动态热身与慢跑激活", "duration_sec": 300}],
        main=[
            {
                "name": f"Z2 稳定有氧跑 ({z2[0]}~{z2[1]} bpm)",
                "duration_sec": max(1200, minutes * 60 - 660),
                "hr_zone": 2,
                "hr_low": z2[0],
                "hr_high": z2[1],
            }
        ],
        cooldown=[{"name": "跑后下肢拉伸与柔韧放松", "duration_sec": 360}],
        status=SessionStatus.DRAFT,
    )


def _session_run_interval(
    day: dt.date, phase: str, prof: TrainingProfile
) -> TrainingSession:
    z2 = zone_bounds("Z2", prof) or (129, 142)
    z3 = zone_bounds("Z3", prof) or (142, 154)
    z4 = zone_bounds("Z4", prof) or (154, 167)
    if phase == "base":
        # 基础期：4×3min Z3 巡航间歇，建立心肺节奏感
        repeat_n, work_sec, rec_sec, z_num, bounds = 4, 180, 120, 3, z3
        label = f"4×3min @{bounds[0]}~{bounds[1]} 有氧节奏跑"
        total_min = 42
    elif phase == "build":
        repeat_n, work_sec, rec_sec, z_num, bounds = 5, 240, 120, 3, z3
        label = f"5×4min @{bounds[0]}~{bounds[1]} 有氧间歇跑"
        total_min = 46
    else:
        repeat_n, work_sec, rec_sec, z_num, bounds = 5, 300, 120, 4, z4
        label = f"5×5min @{bounds[0]}~{bounds[1]} VO2max 间歇跑"
        total_min = 50
    return TrainingSession(
        id=f"session-{day.isoformat()}",
        date=day,
        sport=Sport.RUNNING,
        name=label,
        target_hr_zone=f"Z{z_num}",
        duration_min=total_min,
        warmup=[{"name": "热身慢跑与髋踝激活", "duration_sec": 480}],
        main=[
            {
                "repeat": repeat_n,
                "steps": [
                    {
                        "kind": "interval",
                        "name": f"高配速间歇 ({bounds[0]}~{bounds[1]} bpm)",
                        "duration_sec": work_sec,
                        "hr_zone": z_num,
                        "hr_low": bounds[0],
                        "hr_high": bounds[1],
                    },
                    {
                        "kind": "recovery",
                        "name": f"慢跑恢复 ({z2[0]}~{z2[1]} bpm)",
                        "duration_sec": rec_sec,
                        "hr_zone": 2,
                        "hr_low": z2[0],
                        "hr_high": z2[1],
                    },
                ],
            }
        ],
        cooldown=[{"name": "冷身慢走与全身静态拉伸", "duration_sec": 420}],
        status=SessionStatus.DRAFT,
    )


def _session_strength(
    day: dt.date, phase: str, prof: TrainingProfile, *, focus_max: bool = False
) -> TrainingSession:
    weights = sorted(prof.dumbbell_weights_kg)
    w_mid = weights[min(len(weights) - 1, 3)] if weights else 5.5
    w_heavy = weights[-1] if weights else 9.5
    if focus_max or phase == "peak":
        # 兼顾第5优先级最大力量：高档位、较低次数
        w_used = w_heavy
        sets_n, reps_n, rest_s = 4, 8, 90
        title = "居家哑铃复合力量与核心 48min"
        dur = 48
    elif phase == "deload":
        w_used = weights[min(len(weights) - 1, 1)] if weights else 3.0
        sets_n, reps_n, rest_s = 2, 10, 60
        title = "居家轻负荷恢复力量与拉伸 40min"
        dur = 40
    else:
        w_used = w_mid
        sets_n, reps_n, rest_s = 3, 12, 60
        title = "居家哑铃减脂增肌与肌耐力循环 45min"
        dur = 45

    strength = [
        StrengthSet(
            exercise="双哑铃高脚杯/箱式深蹲",
            sets=sets_n,
            reps=reps_n,
            load_kg=w_used,
            rest_sec=rest_s,
        ),
        StrengthSet(
            exercise="双哑铃罗马尼亚硬拉",
            sets=sets_n,
            reps=reps_n,
            load_kg=w_used,
            rest_sec=rest_s,
        ),
        StrengthSet(
            exercise="哑铃地板卧推/俯卧撑",
            sets=sets_n,
            reps=reps_n,
            load_kg=w_used,
            rest_sec=rest_s,
        ),
        StrengthSet(
            exercise="双哑铃俯身划船",
            sets=sets_n,
            reps=reps_n,
            load_kg=w_used,
            rest_sec=rest_s,
        ),
        StrengthSet(
            exercise="核心平板支撑/死虫交替",
            sets=sets_n,
            reps=12,
            load_kg=None,
            rest_sec=45,
        ),
    ]
    return complete_steps(
        TrainingSession(
            id=f"session-{day.isoformat()}",
            date=day,
            sport=Sport.STRENGTH,
            name=title,
            target_hr_zone="Z2",
            duration_min=dur,
            warmup=[{"name": "肩髋激活与徒手热身", "duration_sec": 360}],
            main=[],
            cooldown=[{"name": "全身柔韧静态拉伸（胸背髋腿）", "duration_sec": 480}],
            strength=strength,
            status=SessionStatus.DRAFT,
        )
    )


def _session_mobility(day: dt.date, minutes: int = 40) -> TrainingSession:
    return TrainingSession(
        id=f"session-{day.isoformat()}",
        date=day,
        sport=Sport.MOBILITY,
        name=f"全身柔韧度与关节活动度专项 {minutes}min",
        target_hr_zone="Z1",
        duration_min=minutes,
        warmup=[{"name": "腹式呼吸与颈肩胸椎灵活性", "duration_sec": 360}],
        main=[
            {"name": "髋屈肌、腘绳肌与内收肌深层拉伸", "duration_sec": 900},
            {"name": "胸椎旋转、肩关节与下肢筋膜放松", "duration_sec": 900},
        ],
        cooldown=[{"name": "呼吸冥想与身心放松", "duration_sec": 240}],
        status=SessionStatus.DRAFT,
    )


def build_week_days_template(
    week_start: dt.date,
    *,
    phase: str = "base",
    night_shift_days: set[str] | None = None,
    sessions_target: int = 5,
    profile: TrainingProfile | None = None,
) -> list[WeekPlanDay]:
    """按周阶段 + 夜班保护生成安全、符合 5 大优先级的 7 天精细课表。"""
    prof = profile or TrainingProfile()
    nights = night_shift_days or set()
    dates = [week_start + dt.timedelta(days=i) for i in range(7)]

    # 识别可排训练日（非夜班、且尽可能避开夜班次日做高强度）
    night_set = {dt.date.fromisoformat(s) for s in nights}
    post_night_set = {d + dt.timedelta(days=1) for d in night_set}

    if phase == "deload":
        planned_slots = [
            ("run_easy", 40),
            ("mobility", 40),
            ("strength", 40),
            ("run_easy", 40),
        ]
    elif sessions_target <= 4:
        planned_slots = [
            ("run_interval", 45),
            ("strength", 45),
            ("run_easy", 45),
            ("strength_max", 48),
        ]
    else:
        planned_slots = [
            ("run_interval", 46),
            ("strength", 45),
            ("run_easy", 45),
            ("strength_max", 48),
            ("run_long", 55),
        ]

    # 优先选「非夜班且非夜班次日」放强度/重点课，并按均匀间隔选日以分散同类负荷
    clean_days = [i for i, d in enumerate(dates) if d not in night_set and d not in post_night_set]
    post_days = [i for i, d in enumerate(dates) if d not in night_set and d in post_night_set]
    available = sorted(clean_days + post_days)

    if len(available) > len(planned_slots):
        # 优先在 7 天中留出中间休息日（如 [0,1,2,4,5] 或 [0,2,4,5]）
        step = len(available) / len(planned_slots)
        picked_indices = [
            available[min(len(available) - 1, int(round(k * step)))]
            for k in range(len(planned_slots))
        ]
        dedup: list[int] = []
        for idx in picked_indices:
            if idx not in dedup:
                dedup.append(idx)
        for idx in available:
            if len(dedup) >= len(planned_slots):
                break
            if idx not in dedup:
                dedup.append(idx)
        selected_days = sorted(dedup[: len(planned_slots)])
    else:
        selected_days = available

    chosen: dict[int, tuple[str, int]] = {}
    clean_picked = [i for i in selected_days if i in clean_days]
    post_picked = [i for i in selected_days if i not in clean_days]
    # 强度课（run_interval / strength_max）优先放 clean_picked，不放夜班次日
    hard_slots = [s for s in planned_slots if s[0] in ("run_interval", "strength_max")]
    easy_slots = [s for s in planned_slots if s[0] not in ("run_interval", "strength_max")]
    ordered_slots = hard_slots + easy_slots
    ordered_days = clean_picked + post_picked

    for idx, slot in zip(ordered_days, ordered_slots, strict=False):
        if dates[idx] in post_night_set and slot[0] in ("run_interval", "strength_max"):
            chosen[idx] = ("run_easy", 40) if slot[0] == "run_interval" else ("mobility", 40)
        else:
            chosen[idx] = slot

    days: list[WeekPlanDay] = []
    for i, d in enumerate(dates):
        is_night = d in night_set
        slot = chosen.get(i)
        ts: TrainingSession | None = None
        note: str | None = None
        if slot is not None and not is_night:
            kind, mins = slot
            if kind == "run_interval":
                ts = _session_run_interval(d, phase, prof)
            elif kind in ("run_easy", "run_long"):
                ts = _session_run_easy(d, mins, prof)
            elif kind == "strength":
                ts = _session_strength(d, phase, prof, focus_max=False)
            elif kind == "strength_max":
                ts = _session_strength(d, phase, prof, focus_max=True)
            elif kind == "mobility":
                ts = _session_mobility(d, mins)
        elif is_night:
            note = "夜班日：安排主动休息，不排高负荷训练"
        else:
            note = "恢复日：可自由做 15–20min 轻度拉伸"

        days.append(
            WeekPlanDay(
                date=d,
                weekday=i,
                session=ts,
                is_night_shift=is_night,
                note=note,
            )
        )
    return days
