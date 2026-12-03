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
from app.domain.training_profile import DEFAULT_GOAL_PRIORITIES, TrainingProfile, zone_bounds
from app.schemas.domain import StrengthSet, TrainingSession, WeekPlanDay
from app.schemas.enums import SessionStatus, Sport

_LOAD_FACTORS = [1.00, 1.10, 1.20, 0.80, 1.05, 1.15, 1.25, 0.85, 1.10, 1.20, 1.30, 0.75]
_EVAL_WEEKS = {4, 8, 12}

_PHASE_FOCUS = {
    "base": "有氧心肺底座 + 居家复合增肌 + 休息日全身柔韧",
    "build": "间歇/阈值心肺强化 + 肌耐力与减脂增肌 + 柔韧维持",
    "peak": "心肺专项峰值 + 最大力量与柔韧巩固",
    "deload": "减量恢复、深度柔韧拉伸与能力再评估",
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
    sessions_per_week: int = 6,
    night_shift_days: set[str] | None = None,
    adherence_note: str = "",
) -> list[dict[str, Any]]:
    """生成 12 周宏观周期大纲（严格围绕 5 大目标与 3跑+3力+1柔韧结构）。"""
    night_set = {dt.date.fromisoformat(s) for s in (night_shift_days or set())}
    weeks: list[dict[str, Any]] = []
    for i in range(12):
        ws = start_monday + dt.timedelta(days=7 * i)
        phase = phase_of_week(i)
        policy = build_season_policy(ws)
        nights_in_week = sum(1 for k in range(7) if (ws + dt.timedelta(days=k)) in night_set)

        if phase == "deload":
            run_n, str_n, mob_n = 2, 2, 1
            key_wo = "轻松跑 40min ×2 + 轻负荷力量 ×2 + 40min 深度全身柔韧拉伸"
        else:
            if nights_in_week == 0 and sessions_per_week >= 6:
                run_n, str_n, mob_n = 3, 3, 1
            elif nights_in_week == 1 and sessions_per_week >= 6:
                run_n, str_n, mob_n = 3, 3, 0
            else:
                avail = max(3, 7 - nights_in_week)
                run_n = min(3, max(2, (avail + 1) // 2))
                str_n = max(1, min(2, avail - run_n))
                mob_n = 0

            if phase == "base":
                key_wo = "4×3min Z3 巡航间歇 + Z2 有氧跑 ×2 + 复合增肌 ×3（含课后拉伸）"
            elif phase == "build":
                key_wo = "5×4min Z3 有氧间歇 + Z2 长/轻松跑 + 哑铃超级组 ×3（含课后拉伸）"
            else:
                key_wo = "5×5min Z4 阈值间歇 + Z2 耐力跑 + 大重量低次数复合力量（含课后拉伸）"

        weeks.append(
            {
                "week_index": i + 1,
                "week_start": ws.isoformat(),
                "week_end": (ws + dt.timedelta(days=6)).isoformat(),
                "phase": phase,
                "focus": _PHASE_FOCUS[phase],
                "season": policy.season,
                "season_focus": (
                    f"心肺优先（{policy.season}期）· 3跑+3力+1休息日柔韧（夜班动态保护）"
                ),
                "long_term_priority": list(DEFAULT_GOAL_PRIORITIES),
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
            cooldown=[{"name": "力量课后全身柔韧静态拉伸（胸背髋腿）", "duration_sec": 600}],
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
    sessions_target: int = 6,
    profile: TrainingProfile | None = None,
) -> list[WeekPlanDay]:
    """按周阶段 + 夜班保护生成安全、符合 5 大优先级的 7 天精细课表。

    配比口径：
    - 常规无夜班周（``sessions_target>=6``）：3 跑 + 3 力量 + 1 休息日柔韧（隔天交替）；
    - 1 天夜班周：夜班日主动休息，其余 6 天保 3 跑 + 3 力量（夜班次日禁排 Z4/Z5）；
    - ≥2 天夜班周：夜班日全休息，按第一优先级保心肺跑（3 跑 + 1~2 力量）；
    - 第 4/8/12 减量周：2 轻松跑 + 2 轻力量 + 1 深度全身柔韧 + 2 休息。
    """
    prof = profile or TrainingProfile()
    nights = night_shift_days or set()
    dates = [week_start + dt.timedelta(days=i) for i in range(7)]

    night_set = {dt.date.fromisoformat(s) for s in nights}
    post_night_set = {d + dt.timedelta(days=1) for d in night_set}
    non_night = [i for i, d in enumerate(dates) if d not in night_set]

    chosen: dict[int, tuple[str, int]] = {}
    if phase == "deload":
        deload_slots = [
            ("run_easy", 40),
            ("strength", 40),
            ("mobility", 40),
            ("run_easy", 40),
            ("strength", 40),
        ]
        if len(non_night) == 7:
            picked = [0, 1, 2, 4, 5]
        elif len(non_night) == 6:
            picked = [non_night[0], non_night[1], non_night[2], non_night[4], non_night[5]]
        else:
            picked = non_night[: len(deload_slots)]
        for idx, slot in zip(picked, deload_slots, strict=False):
            chosen[idx] = slot
    elif len(non_night) == 7 and sessions_target >= 6:
        # 常规无夜班周：3跑 + 3力 + 1休息日柔韧，严格隔天交替
        interval_idx = 2 if dates[0] in post_night_set else 0
        easy_idx = 0 if interval_idx == 2 else 2
        chosen[interval_idx] = ("run_interval", 46)
        chosen[easy_idx] = ("run_easy", 45)
        chosen[4] = ("run_long", 52)
        chosen[1] = ("strength", 46)
        chosen[3] = ("strength_max", 48)
        chosen[5] = ("strength", 46)
        chosen[6] = ("mobility", 40)
    else:
        # 有夜班或平稳过渡周：先按奇偶位在非夜班日交替排 跑 / 力，保第 1 优先级心肺
        cap = (
            len(non_night)
            if sessions_target >= 6
            else min(len(non_night), max(3, sessions_target))
        )
        picked = non_night[:cap]
        run_days = [picked[k] for k in range(0, len(picked), 2)][:3]
        str_days = [picked[k] for k in range(1, len(picked), 2)][:3]
        # 若有富余非夜班日且跑不足3次（如连续两天夜班导致奇数位置多），补足跑次上限3
        for idx in picked:
            if len(run_days) < 3 and idx not in run_days and idx not in str_days:
                run_days.append(idx)

        interval_idx = next((idx for idx in run_days if dates[idx] not in post_night_set), None)
        for pos, idx in enumerate(run_days):
            if idx == interval_idx:
                chosen[idx] = ("run_interval", 46)
            elif pos == len(run_days) - 1:
                chosen[idx] = ("run_long", 52)
            else:
                chosen[idx] = ("run_easy", 45)

        max_str_idx = next((idx for idx in str_days if dates[idx] not in post_night_set), None)
        for idx in str_days:
            chosen[idx] = ("strength_max", 48) if idx == max_str_idx else ("strength", 46)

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
            note = "夜班休息日：安排主动休息，可做 10–15min 轻度柔韧放松"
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
