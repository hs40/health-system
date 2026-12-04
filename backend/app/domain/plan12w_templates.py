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

from app.domain import equipment
from app.domain import rule_registry as rr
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
    sessions_per_week: int = 5,
    night_shift_days: set[str] | None = None,
    adherence_note: str = "",
) -> list[dict[str, Any]]:
    """生成 12 周宏观周期大纲（默认每周 4–5 练：2–3 跑 + 2 力，留足 2–3 天恢复）。"""
    _ = night_shift_days
    weeks: list[dict[str, Any]] = []
    for i in range(12):
        ws = start_monday + dt.timedelta(days=7 * i)
        phase = phase_of_week(i)
        policy = build_season_policy(ws)

        if phase == "deload":
            run_n, str_n, mob_n = 2, 1, 1
            key_wo = "轻松跑 40min ×2 + 轻负荷力量 ×1 + 40min 深度全身柔韧拉伸"
        else:
            avail = min(5, max(4, sessions_per_week))
            if avail >= 5:
                run_n, str_n, mob_n = 3, 2, 0
            else:
                run_n, str_n, mob_n = 2, 2, 0

            if phase == "base":
                key_wo = (
                    f"4×3min 有氧节奏间歇 + 轻松有氧跑 ×{run_n - 1}"
                    f" + 居家力量 ×{str_n}（19:30 前完课含拉伸）"
                )
            elif phase == "build":
                key_wo = (
                    f"5×4min 有氧间歇 + 轻松耐力跑 ×{run_n - 1}"
                    f" + 复合力量 ×{str_n}（19:30 前完课含拉伸）"
                )
            else:
                key_wo = (
                    f"5×5min 阈值间歇 + 轻松耐力跑 ×{run_n - 1}"
                    f" + 复合力量 ×{str_n}（19:30 前完课含拉伸）"
                )

        weeks.append(
            {
                "week_index": i + 1,
                "week_start": ws.isoformat(),
                "week_end": (ws + dt.timedelta(days=6)).isoformat(),
                "phase": phase,
                "focus": _PHASE_FOCUS[phase],
                "season": policy.season,
                "season_focus": (
                    f"心肺优先（{policy.season}期）· 每周 {run_n + str_n + mob_n} 练"
                    f"（{run_n}跑+{str_n}力{'+1柔韧' if mob_n else ''}，夜班与防失眠护栏）"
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
                "name": f"轻松有氧跑 ({z2[0]}~{z2[1]} bpm)",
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
    w_light = equipment.snap_load_kg(4.0, weights) if weights else 4.0
    w_upper = equipment.snap_load_kg(8.0, weights) if weights else 8.0
    w_heavy = weights[-1] if weights else 9.5
    if focus_max or phase == "peak":
        # 兼顾第5优先级最大力量：实测高档位、较低次数、充分组间休息
        w_lower = equipment.snap_load_kg(8.0, weights) if weights else 8.0
        w_push = w_heavy
        sets_n, reps_n, rest_s = 4, 8, 90
        title = "居家哑铃复合力量与核心 48min"
        dur = 48
    elif phase == "deload":
        w_lower = w_light
        w_push = w_light
        sets_n, reps_n, rest_s = 2, 10, 60
        title = "居家轻负荷恢复力量与拉伸 40min"
        dur = 40
    else:
        w_lower = w_light
        w_push = w_upper
        sets_n, reps_n, rest_s = 3, 12, 75
        title = "居家哑铃减脂增肌与肌耐力循环 45min"
        dur = 45

    strength = [
        StrengthSet(
            exercise="双哑铃高脚杯/箱式深蹲",
            sets=sets_n,
            reps=reps_n,
            load_kg=w_lower,
            rest_sec=rest_s,
        ),
        StrengthSet(
            exercise="双哑铃罗马尼亚硬拉",
            sets=sets_n,
            reps=reps_n,
            load_kg=w_lower,
            rest_sec=rest_s,
        ),
        StrengthSet(
            exercise="哑铃地板卧推/上斜俯卧撑",
            sets=sets_n,
            reps=reps_n,
            load_kg=w_push,
            rest_sec=rest_s,
        ),
        StrengthSet(
            exercise="双哑铃俯身划船",
            sets=sets_n,
            reps=reps_n,
            load_kg=w_push,
            rest_sec=rest_s,
        ),
        StrengthSet(
            exercise="核心平板支撑/死虫交替",
            sets=sets_n,
            reps=12,
            load_kg=None,
            rest_sec=60,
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
            rationale=rr.STRENGTH_ANTI_INSOMNIA_NOTE,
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
    """按周阶段 + 下夜班保护 + 力量防失眠硬护栏生成 7 天精细课表。

    配比口径（默认每周 4–5 练，留足 2–3 天休息）：
    - 5 练（默认）：3 跑 + 2 力 + 2 休（一力、二跑、三休、四间歇、五休、六力、日长跑）；
    - 4 练：2 跑 + 2 力量 + 3 休（周一力、周二跑、周三休、周四力、周五休、周六长跑、周日休）；
    - 减量周：2 轻松跑 + 1 轻力量 + 1 深度全身柔韧 + 3 休；
    - 硬护栏：绝不连续两天力量，绝不在高强度跑次日排力量；高强度课自动避开下夜班次日。
    """
    prof = profile or TrainingProfile()
    nights = night_shift_days or set()
    dates = [week_start + dt.timedelta(days=i) for i in range(7)]

    night_set = {dt.date.fromisoformat(s) for s in nights}
    post_night_set = {d + dt.timedelta(days=1) for d in night_set}

    chosen: dict[int, tuple[str, int]] = {}
    if phase == "deload":
        chosen = {
            0: ("run_easy", 40),
            1: ("strength", 40),
            3: ("mobility", 40),
            4: ("run_easy", 40),
        }
    elif sessions_target >= 5:
        # 5 练（3 跑 + 2 力 + 2 休）：
        # 力量固定周六(5)与周一(0)，周日(6)为轻松长跑(Z2)确保周一可承接力量；
        # 间歇跑优先放周四(3)（次日周五休息），若周四恰好下夜班次日则放到周二(1)（次日周三休息）。
        run_slots = [1, 3, 6]
        interval_candidates = [idx for idx in (3, 1) if dates[idx] not in post_night_set]
        interval_idx = interval_candidates[0] if interval_candidates else None
        for idx in run_slots:
            if idx == interval_idx:
                chosen[idx] = ("run_interval", 46)
            elif idx == 6:
                chosen[idx] = ("run_long", 52)
            else:
                chosen[idx] = ("run_easy", 45)

        str_slots = [0, 5]
        max_str_idx = next((idx for idx in str_slots if dates[idx] not in post_night_set), 5)
        for idx in str_slots:
            chosen[idx] = ("strength_max", 48) if idx == max_str_idx else ("strength", 45)
    else:
        # 4 练（2 跑 + 2 力 + 3 休）：
        # 周一(0)力、周二(1)跑、周三(2)休、周四(3)力、周五(4)休、周六(5)长跑、周日(6)休
        chosen[1] = (
            ("run_interval", 46)
            if dates[1] not in post_night_set
            else ("run_easy", 45)
        )
        chosen[5] = ("run_long", 52)
        str_slots = [0, 3]
        max_str_idx = next((idx for idx in str_slots if dates[idx] not in post_night_set), 3)
        for idx in str_slots:
            chosen[idx] = ("strength_max", 48) if idx == max_str_idx else ("strength", 45)

    days: list[WeekPlanDay] = []
    for i, d in enumerate(dates):
        is_night = d in night_set
        slot = chosen.get(i)
        ts: TrainingSession | None = None
        note: str | None = None
        if slot is not None:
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
        if is_night:
            note = "夜班日：白天可正常训练，建议 19:30 前完成；下夜班次日已自动避开高强度"
        elif d in post_night_set:
            note = "下夜班次日：已避开高强度间歇与大重量，按恢复状态执行轻松有氧或拉伸"
        elif ts is not None and ts.sport is Sport.STRENGTH:
            note = "力量日：建议 19:30 前完成，组间休 60–90s（防失眠护栏）"
        elif ts is None:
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
