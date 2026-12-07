"""12+1 周季节周期化与周课表确定性模板（纯计算、无 IO）。

严格落实 v4.0 科学规范：
- 5 大目标全年均值：心肺 0.35 > 减脂增肌 0.25 > 柔韧度 0.18（恒定）> 肌耐力 0.12 > 最大力量 0.10；
- 四季（12+1 周 = 52 周/年）：
  W1-W12 按 3:1 波浪（W12 指数减量 0.68，削减 47.7%），W13 为季节过渡周（0.50）；
- 每周 4–5 练，每次 40–60 分钟，任何季节每周均保底保留「有氧 + 力量/核心 + 柔韧拉伸」三模块；
- 真实消费 ``_LOAD_FACTORS`` 及 ``acwr / tsb / rest_days_streak`` 闭环反馈调节；
- 兼容 Garmin Venu 3（RAMP 动态热身、间歇 RepeatGroupDTO、精准 bpm、Tier 1 单杠 4 阶）。
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from app.domain.indoor_cardio import build_no_equipment_indoor_cardio
from app.domain.season_policy import Season, build_season_policy
from app.domain.strength_templates import build_strength_session
from app.domain.training_profile import EquipmentTier, TrainingProfile, zone_bounds
from app.domain.warmup_templates import (
    build_ramp_warmup,
    build_rest_day_flexibility_note,
    build_static_cooldown,
)
from app.schemas.domain import TrainingSession, WeekPlanDay
from app.schemas.enums import SessionStatus, Sport

_LOAD_FACTORS = [
    1.00,
    1.10,
    1.20,
    0.80,
    1.05,
    1.15,
    1.25,
    0.85,
    1.10,
    1.20,
    1.30,
    0.68,
    0.50,
]
_EVAL_WEEKS = {4, 8, 12}

_PHASE_FOCUS = {
    "base": "有氧底座 + 解剖适应与单杠悬吊 + 矢状核心 + 练后柔韧",
    "build": "乳酸阈巡航 + 增肌/肌耐力分化 + 抗旋核心 + 柔韧巩固",
    "peak": "心肺峰值 + 单侧/最大力量降次升强 + 柔韧与指数减量准备",
    "deload": "3:1 减量恢复、深度柔韧拉伸与 W4/8/12 基准评估",
    "transition": "W13 季节过渡：积极再生（45–50% 负荷）与跨季模式预适应",
}


def phase_of_week(index: int) -> str:
    """0 基周序号（0..12）映射到阶段名。"""
    if index >= 12:
        return "transition"
    if (index + 1) % 4 == 0:
        return "deload"
    if index < 4:
        return "base"
    if index < 8:
        return "build"
    return "peak"


def _seasonal_session_split(season: str, phase: str, avail: int) -> tuple[int, int, int]:
    """严格遵循四季目标权重动态分配有氧与力量课次配比。"""
    if phase == "transition":
        return 2, 1, 1
    if phase == "deload":
        return 2, 1, 1
    if season == Season.WINTER.value:
        # 冬季向力量与减脂增肌倾斜：4练=3力+1有氧（练2休1+练2休2），5练=3力+2有氧
        return (2, 3, 0) if avail >= 5 else (1, 3, 0)
    if season == Season.AUTUMN.value:
        # 秋季心肺冲高（0.46），力量精简维持
        return (3, 2, 0) if avail >= 5 else (3, 1, 0)
    return (3, 2, 0) if avail >= 5 else (2, 2, 0)


def build_macro_weeks(
    start_monday: dt.date,
    *,
    sessions_per_week: int = 5,
    night_shift_days: set[str] | None = None,
    adherence_note: str = "",
    season_override: Season | None = None,
) -> list[dict[str, Any]]:
    """生成 12+1 周（13 周）四季周期大纲。"""
    _ = night_shift_days
    weeks: list[dict[str, Any]] = []
    avail = min(5, max(4, sessions_per_week))
    for i in range(13):
        ws = start_monday + dt.timedelta(days=7 * i)
        phase = phase_of_week(i)
        policy = build_season_policy(
            ws,
            override=Season.TRANSITIONAL if phase == "transition" else season_override,
        )
        run_n, str_n, mob_n = _seasonal_session_split(policy.season, phase, avail)
        lf = _LOAD_FACTORS[i]

        if phase == "transition":
            key_wo = "W13 季节过渡：Z1-Z2 轻松恢复跑 ×2 + 2 组维持力量 ×1 + 深度柔韧再生 ×1"
        elif phase == "deload":
            key_wo = (
                f"W{i + 1} 减量与基准测试：轻松跑 ×{run_n} + 轻负荷力量 ×{str_n}"
                " + 40min 深度柔韧（含 Cooper/俯卧撑/引体/ROM 标定）"
            )
        elif phase == "base":
            key_wo = (
                f"Z2 底座跑+Strides / 法特莱克（系数 {lf:.2f}）+ 力量 ×{str_n}"
                "（含单杠死挂阶梯 + 练后静拉）"
            )
        elif phase == "build":
            key_wo = (
                f"阈值巡航/渐进长跑（系数 {lf:.2f}）+ A/B/C 三分化力量 ×{str_n}"
                "（90-120s 组休控均心率 <110 bpm）"
            )
        else:
            key_wo = (
                f"VO2max 间歇（系数 {lf:.2f}）+ 高张力单侧/单杠 ×{str_n}"
                "（150-180s 组休，19:30 前完课）"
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
                    f"{policy.season}季权重 · 每周 {run_n + str_n + mob_n} 练"
                    f"（{run_n}有氧+{str_n}力{'+1柔韧' if mob_n else ''}，全课练后含静拉）"
                ),
                "season_weights": dict(policy.goal_weights),
                "long_term_priority": list(policy.long_term_priority),
                "target_load_factor": lf,
                "evaluation_due": (i + 1) in _EVAL_WEEKS,
                "running_sessions": run_n,
                "strength_sessions": str_n,
                "mobility_sessions": mob_n,
                "key_workout": key_wo,
                "adaptation_note": adherence_note if i == 0 and adherence_note else "",
            }
        )
    return weeks


def _clamp_dur(minutes: int, prof: TrainingProfile, *, floor: int | None = None) -> int:
    lo = floor if floor is not None else prof.session_min_minutes
    return max(lo, min(prof.session_max_minutes, int(round(minutes))))


def _session_run_easy(
    day: dt.date,
    minutes: int,
    prof: TrainingProfile,
    *,
    with_strides: bool = False,
    progressive_long: bool = False,
) -> TrainingSession:
    z2 = zone_bounds("Z2", prof) or (129, 142)
    z3 = zone_bounds("Z3", prof) or (142, 154)
    dur = _clamp_dur(minutes, prof, floor=35 if minutes < 40 else prof.session_min_minutes)
    warm_s = 300
    cool_s = 450
    main_s = max(900, dur * 60 - warm_s - cool_s)

    if progressive_long and dur >= 48:
        base_s = int(round(main_s * 0.68))
        tempo_s = max(300, main_s - base_s)
        main_steps = [
            {
                "name": f"前半程 Z2 稳态底座跑 ({z2[0]}~{z2[1]} bpm，步频 176+)",
                "duration_sec": base_s,
                "hr_zone": 2,
                "hr_low": z2[0],
                "hr_high": z2[1],
            },
            {
                "name": f"后半程平滑渐进至 Z3 节奏 ({z3[0]}~{z3[1]} bpm)",
                "duration_sec": tempo_s,
                "hr_zone": 3,
                "hr_low": z3[0],
                "hr_high": z3[1],
            },
        ]
        title = f"周末渐进耐力长跑 {dur}min @{z2[0]}~{z3[1]}"
    elif with_strides:
        stride_total = 240
        easy_s = max(900, main_s - stride_total)
        main_steps = [
            {
                "name": f"轻松有氧跑 ({z2[0]}~{z2[1]} bpm，目标步频 176-180 spm)",
                "duration_sec": easy_s,
                "hr_zone": 2,
                "hr_low": z2[0],
                "hr_high": z2[1],
            },
            {
                "repeat": 4,
                "steps": [
                    {
                        "kind": "interval",
                        "name": "20s 大步幅流畅加速 (Strides)",
                        "duration_sec": 20,
                        "hr_zone": 4,
                    },
                    {"kind": "recovery", "name": "40s 慢走恢复", "duration_sec": 40, "hr_zone": 1},
                ],
            },
        ]
        title = f"有氧轻松跑+Strides {dur}min @{z2[0]}~{z2[1]}"
    else:
        main_steps = [
            {
                "name": f"轻松有氧跑 ({z2[0]}~{z2[1]} bpm，谈话自如)",
                "duration_sec": main_s,
                "hr_zone": 2,
                "hr_low": z2[0],
                "hr_high": z2[1],
            }
        ]
        title = f"有氧基础轻松跑 {dur}min @{z2[0]}~{z2[1]}"

    return TrainingSession(
        id=f"session-{day.isoformat()}",
        date=day,
        sport=Sport.RUNNING,
        name=title,
        target_hr_zone="Z2",
        duration_min=dur,
        warmup=build_ramp_warmup("run_easy", profile=prof, total_sec=warm_s),
        main=main_steps,
        cooldown=build_static_cooldown("running", total_sec=cool_s),
        status=SessionStatus.DRAFT,
    )


def _session_run_interval(
    day: dt.date, phase: str, prof: TrainingProfile, *, load_factor: float = 1.0
) -> TrainingSession:
    z2 = zone_bounds("Z2", prof) or (129, 142)
    z3 = zone_bounds("Z3", prof) or (142, 154)
    z4 = zone_bounds("Z4", prof) or (154, 167)
    bonus = 1 if load_factor >= 1.15 else (0 if load_factor >= 1.0 else -1)

    if phase == "base":
        # 课型 B：等时法特莱克（3-5 轮）
        repeat_n = max(6, min(10, 7 + bonus))
        work_sec, rec_sec, z_num, bounds = 60, 120, 3, z3
        label = f"{repeat_n}×1min @{bounds[0]}~{bounds[1]} 法特莱克变速跑"
        total_min = _clamp_dur(15 + repeat_n * 3, prof)
    elif phase == "build":
        # 课型 C：乳酸阈巡航（T 总量 <= 24 min，高强合规）
        repeat_n = max(3, min(4, 3 + (1 if bonus > 0 else 0)))
        work_sec, rec_sec, z_num, bounds = 360, 120, 4, z4
        label = f"{repeat_n}×6min @{bounds[0]}~{bounds[1]} 乳酸阈巡航跑"
        total_min = _clamp_dur(16 + repeat_n * 8, prof)
    else:
        # 课型 D：VO2max 间歇（严格 <= 20 min 高强）
        repeat_n = max(3, min(5, 4 + bonus))
        work_sec, rec_sec, z_num, bounds = 240, 150, 4, z4
        label = f"{repeat_n}×4min @{bounds[0]}~{bounds[1]} VO2max 间歇跑"
        total_min = _clamp_dur(16 + int(round(repeat_n * 6.5)), prof)

    return TrainingSession(
        id=f"session-{day.isoformat()}",
        date=day,
        sport=Sport.RUNNING,
        name=label,
        target_hr_zone=f"Z{z_num}",
        duration_min=total_min,
        warmup=build_ramp_warmup("run_interval", profile=prof, total_sec=480),
        main=[
            {
                "repeat": repeat_n,
                "steps": [
                    {
                        "kind": "interval",
                        "name": f"主段强刺激 ({bounds[0]}~{bounds[1]} bpm)",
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
        cooldown=build_static_cooldown("running", total_sec=480),
        status=SessionStatus.DRAFT,
    )


def _session_strength(
    day: dt.date,
    phase: str,
    prof: TrainingProfile,
    *,
    focus_max: bool = False,
    session_variant: str = "A",
    load_factor: float = 1.0,
) -> TrainingSession:
    return build_strength_session(
        day,
        phase,
        prof,
        focus_max=focus_max,
        session_variant=session_variant,
        load_factor=load_factor,
    )


def _session_mobility(day: dt.date, minutes: int = 40) -> TrainingSession:
    return TrainingSession(
        id=f"session-{day.isoformat()}",
        date=day,
        sport=Sport.MOBILITY,
        name=f"全身柔韧度与关节活动度专项 {minutes}min",
        target_hr_zone="Z1",
        duration_min=minutes,
        warmup=[{"name": "腹式三腔呼吸与颈肩胸椎灵活性", "duration_sec": 300}],
        main=[
            {"name": "髋屈肌、腘绳肌与内收肌 AIS+30s×4 静力拉伸", "duration_sec": 960},
            {"name": "胸椎旋转、肩关节与下肢避炎泡沫轴放松", "duration_sec": 900},
        ],
        cooldown=[{"name": "仰卧束角式呼吸放松（副交感再生）", "duration_sec": 240}],
        status=SessionStatus.DRAFT,
    )


def build_week_days_template(
    week_start: dt.date,
    *,
    phase: str = "base",
    night_shift_days: set[str] | None = None,
    sessions_target: int = 5,
    profile: TrainingProfile | None = None,
    week_index: int = 1,
    load_factor: float | None = None,
    season_override: Season | None = None,
    acwr: float | None = None,
    tsb: float | None = None,
    rest_days_streak: int = 0,
    prefer_indoor_winter: bool = False,
) -> list[WeekPlanDay]:
    """按四季权重 + 12+1 波浪系数 + 疲劳闭环 + 夜班/防失眠硬护栏生成 7 天精细课表。"""
    prof = profile or TrainingProfile()
    idx = max(0, min(len(_LOAD_FACTORS) - 1, int(week_index) - 1))
    eff_phase = phase
    eff_factor = float(load_factor) if load_factor is not None else _LOAD_FACTORS[idx]

    # 停训 >=14 天回退 Base 低起点；高 ACWR/深负 TSB 主动降载
    if rest_days_streak >= 14 and eff_phase not in ("deload", "transition"):
        eff_phase = "base"
        eff_factor = min(eff_factor, 0.85)
    elif (acwr is not None and acwr >= 1.30) or (tsb is not None and tsb < -20.0):
        eff_factor = max(0.75, eff_factor - 0.20)
        if eff_phase in ("build", "peak"):
            eff_phase = "deload"

    policy = build_season_policy(
        week_start,
        override=Season.TRANSITIONAL if eff_phase == "transition" else season_override,
    )
    nights = night_shift_days or set()
    dates = [week_start + dt.timedelta(days=i) for i in range(7)]
    night_set = {dt.date.fromisoformat(s) for s in nights}
    post_night_set = {d + dt.timedelta(days=1) for d in night_set}

    easy_min = _clamp_dur(44 * min(1.15, max(0.88, eff_factor)), prof)
    long_min = _clamp_dur(50 * min(1.18, max(0.90, eff_factor)), prof)
    is_winter = policy.season == Season.WINTER.value

    chosen: dict[int, tuple[str, int]] = {}
    if eff_phase == "transition":
        chosen = {
            0: ("run_easy", 35),
            2: ("strength", 40),
            4: ("mobility", 40),
            5: ("run_easy", 35),
        }
    elif eff_phase == "deload":
        chosen = {
            0: ("run_easy", 40),
            1: ("strength", 40),
            3: ("mobility", 40),
            5: ("run_easy", 40),
        }
    elif is_winter:
        # 冬季主线 4 练：严格「练2休1 + 练2休2」
        # （一力A / 二有氧 / 三休 / 四力B / 五休 / 六力C），杜绝连练>=3天
        # 冬季 5 练：周日弹性追加第 2 次二区有氧长跑或室内长课
        chosen[0] = ("strength_a", 46)
        chosen[1] = ("indoor_easy" if prefer_indoor_winter else "run_easy_strides", easy_min)
        chosen[3] = ("strength_b", 46)
        chosen[5] = (
            ("strength_c_max", 48)
            if dates[5] not in post_night_set
            else ("strength_c", 46)
        )
        if sessions_target >= 5:
            chosen[6] = ("indoor_long" if prefer_indoor_winter else "run_long", long_min)
    elif sessions_target >= 5:
        run_slots = [1, 3, 6]
        iv_cands = [i for i in (3, 1) if dates[i] not in post_night_set]
        iv_idx = iv_cands[0] if iv_cands else None
        for i in run_slots:
            if i == iv_idx:
                chosen[i] = (
                    "indoor_interval" if prefer_indoor_winter else "run_interval",
                    _clamp_dur(46 * min(1.12, eff_factor), prof),
                )
            elif i == 6:
                chosen[i] = ("indoor_long" if prefer_indoor_winter else "run_long", long_min)
            else:
                chosen[i] = (
                    "indoor_easy" if prefer_indoor_winter else "run_easy_strides",
                    easy_min,
                )
        chosen[0] = ("strength_a", 46)
        chosen[5] = (
            ("strength_c_max", 48)
            if dates[5] not in post_night_set
            else ("strength_b", 46)
        )
    else:
        # 非冬季 4 练：2 有氧 + 2 力 + 3 休（严格练2休1+练2休2）
        chosen[0] = ("strength_a", 46)
        chosen[1] = (
            ("indoor_easy" if prefer_indoor_winter else "run_interval", 45)
            if (dates[1] not in post_night_set and eff_phase != "base")
            else ("indoor_easy" if prefer_indoor_winter else "run_easy_strides", easy_min)
        )
        chosen[3] = ("strength_b", 46)
        chosen[5] = ("indoor_long" if prefer_indoor_winter else "run_long", long_min)

    days: list[WeekPlanDay] = []
    for i, d in enumerate(dates):
        is_night = d in night_set
        slot = chosen.get(i)
        ts: TrainingSession | None = None
        note: str | None = None
        if slot is not None:
            kind, mins = slot
            if kind == "run_interval":
                ts = _session_run_interval(d, eff_phase, prof, load_factor=eff_factor)
            elif kind == "run_easy":
                ts = _session_run_easy(d, mins, prof)
            elif kind == "run_easy_strides":
                ts = _session_run_easy(d, mins, prof, with_strides=True)
            elif kind == "run_long":
                ts = _session_run_easy(
                    d,
                    mins,
                    prof,
                    progressive_long=(eff_phase in ("build", "peak") and d not in post_night_set),
                )
            elif kind in ("indoor_easy", "indoor_long", "indoor_interval"):
                mode_hint = (
                    "long_indoor"
                    if kind == "indoor_long"
                    else ("fartlek_esd" if kind == "indoor_interval" else None)
                )
                target_z = "Z3" if (kind == "indoor_interval" and d not in post_night_set) else "Z2"
                ts = build_no_equipment_indoor_cardio(
                    d,
                    duration_min=mins,
                    profile=prof,
                    target_zone=target_z,
                    adjusted=False,
                    mode_hint=mode_hint,
                )
            elif kind in ("strength", "strength_a"):
                ts = _session_strength(
                    d, eff_phase, prof, focus_max=False, session_variant="A", load_factor=eff_factor
                )
            elif kind == "strength_b":
                ts = _session_strength(
                    d, eff_phase, prof, focus_max=False, session_variant="B", load_factor=eff_factor
                )
            elif kind in ("strength_c", "strength_c_max", "strength_max"):
                is_max_c = kind in ("strength_c_max", "strength_max") and (
                    prof.equipment_tier != EquipmentTier.TIER1_HOME
                    or eff_phase in ("build", "peak")
                    or policy.goal_weights.get("maxStrength", 0) >= 0.15
                )
                ts = _session_strength(
                    d,
                    eff_phase,
                    prof,
                    focus_max=is_max_c,
                    session_variant="C",
                    load_factor=eff_factor,
                )
            elif kind == "mobility":
                ts = _session_mobility(d, mins)

        if is_night:
            note = "夜班日（Day 0）：建议 19:30 前完成且单次 <=45min；下夜班次日已自动避开高强度"
        elif d in post_night_set:
            note = "下夜班次日：已避开高强度间歇与大重量，下班后可优先 20min 或 90min 暗室补觉"
        elif ts is not None and ts.sport is Sport.STRENGTH:
            note = (
                "力量日：工作日须 19:30 前完课，增肌组休 90–120s / 最大力量 120–180s，"
                "控均心率 <110 bpm"
            )
        elif ts is None:
            note = build_rest_day_flexibility_note()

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
