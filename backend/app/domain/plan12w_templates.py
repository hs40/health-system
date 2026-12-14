"""12+1 周季节周期化与周课表确定性模板（纯计算、无 IO）。"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any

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
from sse.periodization import PeriodizationPhase, audit_concurrent_plan
from sse.schemas import PrimaryGoal


@dataclass(frozen=True, slots=True)
class WeekSchedulingSignals:
    acwr: float | None = None
    tsb: float | None = None
    monotony_7d: float | None = None
    rest_days_streak: int = 0
    ctl: float | None = None
    recent_run_avg_min: float | None = None
    recent_weekly_run_min: float | None = None
    outdoor_decoupling_pct: float | None = None
    ef_declining: bool = False
    chronic_recovery_poor: bool = False
    chronic_recovery_note: str = ""
    e1rm_map: dict[str, float] | None = None
    weak_muscles: tuple[str, ...] = ()
    body_weight_kg: float | None = None
    pullup_stage_override: int | None = None
    hang_sec_override: int | None = None


@dataclass(slots=True)
class WeekTemplateResult:
    days: list[WeekPlanDay]
    effective_phase: str
    effective_load_factor: float
    adaptation_reasons: list[str] = field(default_factory=list)
    cr_advisories: list[str] = field(default_factory=list)
    weekly_pattern_sets: dict[str, float] = field(default_factory=dict)


_LOAD_FACTORS = (1.00, 1.10, 1.20, 0.80, 1.05, 1.15, 1.25, 0.85, 1.10, 1.20, 1.30, 0.68, 0.50)
_EVAL_WEEKS = {4, 8, 12}
_BUILD_IV = ((3, 300, 120), (3, 360, 120), (4, 330, 120), (4, 360, 120))
_FATIGUE_RULES = (
    (1.45, -28.0, 0.25, 0.70, "高疲劳警戒"),
    (1.30, -20.0, 0.20, 0.75, "疲劳累积降载"),
)
_PHASE_META = {
    "base": (
        "有氧底座 + 解剖适应与单杠悬吊 + 矢状核心 + 练后柔韧",
        "Z2 底座跑+Strides / 法特莱克（系数 {lf:.2f}）+ 力量 ×{str_n}（含单杠死挂阶梯 + 练后静拉）",
    ),
    "build": (
        "乳酸阈巡航 + 增肌/肌耐力分化 + 抗旋核心 + 柔韧巩固",
        "阈值巡航/渐进长跑（系数 {lf:.2f}）+ A/B/C 三分化力量 ×{str_n}"
        "（90-120s 组休控均心率 <110 bpm）",
    ),
    "peak": (
        "心肺峰值 + 单侧/最大力量降次升强 + 柔韧与指数减量准备",
        "VO2max 间歇（系数 {lf:.2f}）+ 高张力单侧/单杠 ×{str_n}"
        "（150-180s 组休，建议 19:30 前完成）",
    ),
    "deload": (
        "3:1 减量恢复、深度柔韧拉伸与 W4/8/12 基准评估",
        "W{w} 减量与基准测试：轻松跑 ×{run_n} + 轻负荷力量 ×{str_n}"
        " + 40min 深度柔韧（含 Cooper/俯卧撑/引体/ROM 标定）",
    ),
    "transition": (
        "W13 季节过渡：积极再生（45–50% 负荷）与跨季模式预适应",
        "W13 季节过渡：Z1-Z2 轻松恢复跑 ×2 + 2 组维持力量 ×1 + 深度柔韧再生 ×1",
    ),
}
_STATIC_SLOTS = {
    "transition": {0: ("run_easy", 35), 2: ("strength", 40),
                   4: ("mobility", 40), 5: ("run_easy", 35)},
    "deload": {0: ("run_easy", 40), 1: ("strength", 40),
               3: ("mobility", 40), 5: ("run_easy", 40)},
}


def phase_of_week(index: int) -> str:
    if index >= 12:
        return "transition"
    if (index + 1) % 4 == 0:
        return "deload"
    return "base" if index < 4 else ("build" if index < 8 else "peak")


def _split(season: str, phase: str, avail: int) -> tuple[int, int, int]:
    if phase in ("transition", "deload"):
        return 2, 1, 1
    if season == Season.WINTER.value:
        return (2, 3, 0) if avail >= 5 else (1, 3, 0)
    if season == Season.AUTUMN.value:
        return (3, 2, 0) if avail >= 5 else (3, 1, 0)
    return (3, 2, 0) if avail >= 5 else (2, 2, 0)


_SSE_PHASE_MAP: dict[str, str] = {
    "base": PeriodizationPhase.PREPARATORY_GPP.value,
    "build": PeriodizationPhase.PREPARATORY_SPP.value,
    "peak": PeriodizationPhase.PRE_COMPETITIVE.value,
    "deload": PeriodizationPhase.PREPARATORY_SPP.value,
    "transition": PeriodizationPhase.TRANSITION.value,
}


def build_macro_weeks(
    start_monday: dt.date, *, sessions_per_week: int = 5, night_shift_days: set[str] | None = None,
    adherence_note: str = "", season_override: Season | None = None,
) -> list[dict[str, Any]]:
    """生成 12+1 周（13 周）四季周期大纲。"""
    _ = night_shift_days
    avail = min(5, max(4, sessions_per_week))
    weeks: list[dict[str, Any]] = []
    for i, lf in enumerate(_LOAD_FACTORS):
        ws, ph = start_monday + dt.timedelta(days=7 * i), phase_of_week(i)
        pol = build_season_policy(
            ws, override=Season.TRANSITIONAL if ph == "transition" else season_override
        )
        rn, sn, mn = _split(pol.season, ph, avail)
        focus, key_tpl = _PHASE_META[ph]
        weeks.append({
            "week_index": i + 1, "week_start": ws.isoformat(),
            "week_end": (ws + dt.timedelta(days=6)).isoformat(), "phase": ph,
            "sse_phase": _SSE_PHASE_MAP.get(ph, PeriodizationPhase.PREPARATORY_GPP.value),
            "loading_wave": "step_3_1", "focus": focus,
            "season": pol.season,
            "season_focus": (
                f"{pol.season}季权重 · 每周 {rn + sn + mn} 练"
                f"（{rn}有氧+{sn}力{'+1柔韧' if mn else ''}，全课练后含静拉）"
            ),
            "season_weights": dict(pol.goal_weights),
            "long_term_priority": list(pol.long_term_priority),
            "target_load_factor": lf, "evaluation_due": (i + 1) in _EVAL_WEEKS,
            "running_sessions": rn, "strength_sessions": sn, "mobility_sessions": mn,
            "key_workout": key_tpl.format(w=i + 1, run_n=rn, str_n=sn, lf=lf),
            "adaptation_note": adherence_note if i == 0 and adherence_note else "",
        })
    return weeks


def _clamp(m: int, prof: TrainingProfile, *, floor: int | None = None) -> int:
    return max(floor if floor is not None else prof.session_min_minutes,
               min(prof.session_max_minutes, int(round(m))))


def _step(
    name: str, sec: int, z: int, b: tuple[int, int] | None = None, *, kind: str | None = None
) -> dict[str, Any]:
    out: dict[str, Any] = {"name": name, "duration_sec": sec}
    if sec >= 90:
        out["hr_zone"] = z
        if b is not None:
            out["hr_low"], out["hr_high"] = b
    if kind is not None:
        out["kind"] = kind
    return out


def _no_hr_step(
    name: str, sec: int, *, pct_mas: float | None = None, kind: str | None = None
) -> dict[str, Any]:
    """<90s 或 >100% MAS 步骤：严禁心率控强，改用 %MAS / 体感速度锚点。"""
    out: dict[str, Any] = {"name": name, "duration_sec": sec}
    if pct_mas is not None:
        out["pct_mas"] = float(pct_mas)
    if kind is not None:
        out["kind"] = kind
    return out


def _mk_ts(
    day: dt.date, sp: Sport, name: str, z: str, dur: int,
    w: list[dict[str, Any]], m: list[dict[str, Any]], c: list[dict[str, Any]],
) -> TrainingSession:
    return TrainingSession(
        id=f"session-{day.isoformat()}", date=day, sport=sp, name=name, target_hr_zone=z,
        duration_min=dur, warmup=w, main=m, cooldown=c, status=SessionStatus.DRAFT,
    )


def _session_run_easy(
    day: dt.date, minutes: int, prof: TrainingProfile, *,
    with_strides: bool = False, progressive_long: bool = False, load_factor: float = 1.0,
) -> TrainingSession:
    z2, z3 = zone_bounds("Z2", prof) or (129, 142), zone_bounds("Z3", prof) or (142, 154)
    dur = _clamp(minutes, prof, floor=35 if minutes < 40 else prof.session_min_minutes)
    main_s = max(900, dur * 60 - 750)
    if progressive_long and dur >= 46:
        r = next(
            (v for th, v in ((1.25, 0.38), (1.15, 0.35), (1.05, 0.30)) if load_factor >= th), 0.25
        )
        bs = int(round(main_s * (1.0 - r)))
        steps = [
            _step(f"前半程 Z2 稳态底座跑 ({z2[0]}~{z2[1]} bpm，步频 176+)", bs, 2, z2),
            _step(f"后半程平滑渐进至 Z3 节奏 ({z3[0]}~{z3[1]} bpm)", max(300, main_s - bs), 3, z3),
        ]
        title = f"周末渐进耐力长跑 {dur}min @{z2[0]}~{z3[1]}"
    elif with_strides:
        steps = [
            _step(
                f"轻松有氧跑 ({z2[0]}~{z2[1]} bpm，目标步频 176-180 spm)",
                max(900, main_s - 240), 2, z2,
            ),
            {"repeat": 4, "steps": [
                _no_hr_step(
                    "20s 大步幅流畅加速 (Strides @ 108% MAS / 轻快节奏)",
                    20, pct_mas=108.0, kind="interval",
                ),
                _no_hr_step("40s 慢走恢复（体感恢复）", 40, kind="recovery"),
            ]},
        ]
        title = f"有氧轻松跑+Strides {dur}min @{z2[0]}~{z2[1]}"
    else:
        steps = [_step(f"轻松有氧跑 ({z2[0]}~{z2[1]} bpm，谈话自如)", main_s, 2, z2)]
        title = f"有氧基础轻松跑 {dur}min @{z2[0]}~{z2[1]}"
    return _mk_ts(
        day, Sport.RUNNING, title, "Z2", dur,
        build_ramp_warmup("run_easy", profile=prof, total_sec=300), steps,
        build_static_cooldown("running", total_sec=450),
    )


def _session_run_interval(
    day: dt.date, phase: str, prof: TrainingProfile, *, load_factor: float = 1.0
) -> TrainingSession:
    z2, z3 = zone_bounds("Z2", prof) or (129, 142), zone_bounds("Z3", prof) or (142, 154)
    z4 = zone_bounds("Z4", prof) or (154, 167)
    td = (
        -1 if load_factor < 0.95
        else (0 if load_factor < 1.10 else (1 if load_factor < 1.20 else 2))
    )
    if phase == "base":
        rep, ws, rs, zn, b, kl = max(6, min(10, 7 + td)), 60, 120, 3, z3, "法特莱克变速跑"
    elif phase == "build":
        rep, ws, rs = _BUILD_IV[td + 1]
        zn, b, kl = 4, z4, "乳酸阈巡航跑"
    else:
        rep = max(3, min(5, 4 + (1 if td >= 2 else (0 if td >= 0 else -1))))
        ws = 240 if td < 1 else (270 if rep <= 4 else 240)
        rs, zn, b, kl = 150, 4, z4, "VO2max 间歇跑"
    wm = ws // 60 if ws % 60 == 0 else round(ws / 60.0, 1)
    dur = _clamp(16 + int(round(rep * (ws + rs) / 60.0)), prof)
    main_iv = (
        _no_hr_step(
            "60s 法特莱克快步冲刺（~102% MAS / 体感节奏，无心率强控）",
            ws, pct_mas=102.0, kind="interval",
        )
        if ws < 90
        else _step(f"主段强刺激 ({b[0]}~{b[1]} bpm)", ws, zn, b, kind="interval")
    )
    return _mk_ts(
        day, Sport.RUNNING, f"{rep}×{wm}min @{b[0]}~{b[1]} {kl}", f"Z{zn}", dur,
        build_ramp_warmup("run_interval", profile=prof, total_sec=480),
        [{"repeat": rep, "steps": [
            main_iv,
            _step(f"慢跑恢复 ({z2[0]}~{z2[1]} bpm)", rs, 2, z2, kind="recovery"),
        ]}], build_static_cooldown("running", total_sec=480),
    )


def _session_strength(
    day: dt.date, phase: str, prof: TrainingProfile, *, focus_max: bool = False,
    session_variant: str = "A", load_factor: float = 1.0,
    signals: WeekSchedulingSignals | None = None,
) -> TrainingSession:
    sig = signals or WeekSchedulingSignals()
    return build_strength_session(
        day, phase, prof, focus_max=focus_max, session_variant=session_variant,
        load_factor=load_factor, e1rm_map=sig.e1rm_map, weak_muscles=sig.weak_muscles,
        body_weight_kg=sig.body_weight_kg, pullup_stage_override=sig.pullup_stage_override,
        hang_sec_override=sig.hang_sec_override,
    )


def _session_mobility(day: dt.date, minutes: int = 40) -> TrainingSession:
    return _mk_ts(
        day, Sport.MOBILITY, f"全身柔韧度与关节活动度专项 {minutes}min", "Z1", minutes,
        [{"name": "腹式三腔呼吸与颈肩胸椎灵活性", "duration_sec": 300}],
        [{"name": "髋屈肌、腘绳肌与内收肌 AIS+30s×4 静力拉伸", "duration_sec": 960},
         {"name": "胸椎旋转、肩关节与下肢避炎泡沫轴放松", "duration_sec": 900}],
        [{"name": "仰卧束角式呼吸放松（副交感再生）", "duration_sec": 240}],
    )


def _adapt_signals(
    ph: str, f: float, sig: WeekSchedulingSignals, acwr: float | None, tsb: float | None, st: int,
) -> tuple[str, float, list[str], bool, bool]:
    rs: list[str] = []
    no_iv = no_z5 = False
    if st >= 14 and ph not in ("deload", "transition"):
        ph, f = "base", min(f, 0.85)
        rs.append(f"连续停训 {st} 天，回退基础期低起点（{f:.2f}×）")
    else:
        for a_th, t_th, drop, flr, lbl in _FATIGUE_RULES:
            if (acwr is not None and acwr >= a_th) or (tsb is not None and tsb < t_th):
                old_f, f = f, max(flr, round(f - drop, 2))
                if ph in ("build", "peak"):
                    ph = "deload"
                tail = "并提前切入减量周" if ph == "deload" else ""
                rs.append(
                    f"{lbl}（ACWR={acwr if acwr is not None else '—'}，"
                    f"TSB={tsb if tsb is not None else '—'}）：系数 {old_f:.2f}×→{f:.2f}×{tail}"
                )
                break
    if ph not in ("deload", "transition"):
        if sig.chronic_recovery_poor:
            old_f, f, no_z5 = f, max(0.75, round(f - 0.12, 2)), True
            rs.append(
                sig.chronic_recovery_note
                or f"近期恢复趋势偏弱：系数 {old_f:.2f}×→{f:.2f}× 并屏蔽极限间歇"
            )
        dec = sig.outdoor_decoupling_pct
        if (dec is not None and dec > 8.0) or sig.ef_declining:
            no_iv = True
            det = f"解耦率 {dec:.1f}% (>8%)" if dec and dec > 8.0 else "有氧效率 EF 连续下滑"
            rs.append(f"室外有氧{det}：本周暂停 Z4/Z5 间歇，夯实 Z2 有氧底座")
        if sig.weak_muscles:
            rs.append(f"肌群短板补偿（{'、'.join(sig.weak_muscles[:3])} +1 组）")
    return ph, f, rs, no_iv, no_z5


def _select_slots(
    ph: str, season: str, target: int, f: float, dates: list[dt.date], pn: set[dt.date],
    prof: TrainingProfile, easy_m: int, long_m: int, *, no_iv: bool, no_z5: bool,
) -> dict[int, tuple[str, int]]:
    if ph in _STATIC_SLOTS:
        return dict(_STATIC_SLOTS[ph])
    if season == Season.WINTER.value:
        out: dict[int, tuple[str, int]] = {
            0: ("strength_a", 46), 1: ("run_easy_strides", easy_m), 3: ("strength_b", 46),
            5: ("strength_c_max", 48) if dates[5] not in pn else ("strength_c", 46),
        }
        if target >= 5:
            out[6] = ("run_long", long_m)
        return out
    if target >= 5:
        ok = not no_iv and not (no_z5 and ph == "peak")
        iv_i = next((i for i in (3, 1) if dates[i] not in pn), None) if ok else None
        out = {
            0: ("strength_a", 46),
            5: ("strength_c_max", 48) if dates[5] not in pn else ("strength_b", 46),
        }
        for i in (1, 3, 6):
            out[i] = (
                ("run_interval", _clamp(round(46 * f), prof)) if i == iv_i
                else (("run_long", long_m) if i == 6 else ("run_easy_strides", easy_m))
            )
        return out
    ok = not no_iv and dates[1] not in pn and ph != "base" and not (no_z5 and ph == "peak")
    d1 = ("run_interval", _clamp(round(45 * f), prof)) if ok else ("run_easy_strides", easy_m)
    return {0: ("strength_a", 46), 1: d1, 3: ("strength_b", 46), 5: ("run_long", long_m)}


def _day_note(d: dt.date, ts: TrainingSession | None, is_n: bool, pn: set[dt.date]) -> str | None:
    if is_n:
        return "夜班日（Day 0）：建议 19:30 前完成且单次 <=45min；下夜班次日已自动避开高强度"
    if d in pn:
        return "下夜班次日：已避开高强度间歇与大重量，下班后可优先 20min 或 90min 暗室补觉"
    if ts is not None and ts.sport is Sport.STRENGTH:
        rests = [st.rest_sec for st in (ts.strength or []) if st.rest_sec > 0]
        r_txt = f"{min(rests)}–{max(rests)}s" if rests else "60–120s"
        return f"力量日：建议尽量安排在 19:30 前完成以利睡眠，本课动作组休 {r_txt}"
    return build_rest_day_flexibility_note() if ts is None else None


def _classify_strength_pattern(name: str) -> tuple[str | None, str]:
    """根据力量动作名识别 Contreras 8 大模式与腘绳肌近/远端属性。"""
    t = str(name or "")
    if any(k in t for k in ("卧推", "俯卧撑", "推胸", "飞鸟")):
        return "horizontal_push", "none"
    if any(k in t for k in ("划船", "俯身拉", "反向划船")):
        return "horizontal_pull", "none"
    if any(k in t for k in ("推举", "肩推")):
        return "vertical_push", "none"
    if any(k in t for k in ("引体", "下拉", "死挂", "悬吊")):
        return "vertical_pull", "none"
    if any(k in t for k in ("深蹲", "箭步", "分腿蹲", "弓步")):
        return "knee_dominant", "none"
    if any(k in t for k in ("硬拉", "臀桥", "早安")):
        return "hip_dominant", "proximal_hip_hinge"
    if any(k in t for k in ("屈膝", "滑地", "腿弯举", "北欧")):
        return "hip_dominant", "distal_knee_flexion"
    if any(k in t for k in ("侧桥", "抗旋", "斜向下劈", "转髋", "农夫走")):
        return "core_lateral_rotary", "none"
    if any(k in t for k in ("死虫", "平板", "卷腹")):
        return "core_linear", "none"
    return None, "none"


def _audit_week_concurrency(
    days: list[WeekPlanDay], sig: WeekSchedulingSignals,
) -> tuple[dict[str, float], list[str]]:
    pattern_sets: dict[str, float] = {}
    prox_ham = dist_ham = 0.0
    hi_run_count = hiit_count = 0
    for d in days:
        ts = d.session
        if ts is None:
            continue
        if ts.sport in (Sport.RUNNING, Sport.INDOOR_CARDIO) and (
            ts.target_hr_zone in ("Z3", "Z4", "Z5")
        ):
            hi_run_count += 1
            if ts.target_hr_zone in ("Z4", "Z5"):
                hiit_count += 1
        if ts.sport is Sport.STRENGTH:
            for st in ts.strength or []:
                pat, ham = _classify_strength_pattern(st.exercise)
                if pat:
                    pattern_sets[pat] = pattern_sets.get(pat, 0.0) + float(st.sets)
                if ham == "proximal_hip_hinge":
                    prox_ham += float(st.sets)
                elif ham == "distal_knee_flexion":
                    dist_ham += float(st.sets)
    curr_run_min = sum(
        float(d.session.duration_min or 0)
        for d in days if d.session and d.session.sport in (Sport.RUNNING, Sport.INDOOR_CARDIO)
    )
    audit = audit_concurrent_plan(
        primary_goal=PrimaryGoal.BODY_COMP_HEALTH,
        high_impact_endurance_per_week=hi_run_count,
        hiit_per_week=hiit_count,
        weekly_pattern_sets=pattern_sets,
        proximal_hamstring_sets=prox_ham,
        distal_hamstring_sets=dist_ham,
        prev_week_load=sig.recent_weekly_run_min,
        curr_week_load=curr_run_min if sig.recent_weekly_run_min else None,
    )
    return pattern_sets, [*audit.hard_blocks, *audit.violations, *audit.advisories]


def build_week_days_with_outcome(
    week_start: dt.date, *, phase: str = "base", night_shift_days: set[str] | None = None,
    sessions_target: int = 5, profile: TrainingProfile | None = None, week_index: int = 1,
    load_factor: float | None = None, season_override: Season | None = None,
    acwr: float | None = None, tsb: float | None = None, rest_days_streak: int = 0,
    prefer_indoor_winter: bool = False, signals: WeekSchedulingSignals | None = None,
) -> WeekTemplateResult:
    """按四季权重 + 12+1 多档波浪系数 + 体能/疲劳/恢复/e1RM/肌群信号生成 7 天精细课表。"""
    _ = prefer_indoor_winter
    prof = profile or TrainingProfile()
    idx = max(0, min(len(_LOAD_FACTORS) - 1, int(week_index) - 1))
    sig = signals or WeekSchedulingSignals(acwr=acwr, tsb=tsb, rest_days_streak=rest_days_streak)
    eff_ph, eff_f, rs, no_iv, no_z5 = _adapt_signals(
        phase, float(load_factor) if load_factor is not None else _LOAD_FACTORS[idx], sig,
        sig.acwr if sig.acwr is not None else acwr, sig.tsb if sig.tsb is not None else tsb,
        sig.rest_days_streak if sig.rest_days_streak > 0 else rest_days_streak,
    )
    pol = build_season_policy(
        week_start, override=Season.TRANSITIONAL if eff_ph == "transition" else season_override
    )
    dates = [week_start + dt.timedelta(days=i) for i in range(7)]
    n_set = {dt.date.fromisoformat(s) for s in (night_shift_days or set())}
    pn = {d + dt.timedelta(days=1) for d in n_set}
    base_e = (
        max(40.0, min(48.0, float(sig.recent_run_avg_min)))
        if sig.recent_run_avg_min is not None else 44.0
    )
    easy_m = min(_clamp(round(base_e * eff_f), prof, floor=40), min(58, prof.session_max_minutes))
    long_m = _clamp(round(max(base_e + 4.0, 48.0) * eff_f), prof, floor=42)
    chosen = _select_slots(
        eff_ph, pol.season, sessions_target, eff_f, dates, pn, prof, easy_m, long_m,
        no_iv=no_iv, no_z5=no_z5,
    )
    if (
        sig.recent_weekly_run_min is not None and sig.recent_weekly_run_min >= 70.0
        and eff_ph not in ("deload", "transition")
    ):
        rk = [k for k, (kd, _) in chosen.items() if kd.startswith("run_")]
        max_w = max(80, int(round(sig.recent_weekly_run_min * 1.10)))
        if rk and (cur := sum(chosen[k][1] for k in rk)) > max_w:
            sc = max_w / float(cur)
            for k in rk:
                chosen[k] = (chosen[k][0], _clamp(round(chosen[k][1] * sc), prof, floor=40))

    days: list[WeekPlanDay] = []
    for i, d in enumerate(dates):
        ts: TrainingSession | None = None
        if (slot := chosen.get(i)) is not None:
            kd, mins = slot
            if kd == "run_interval":
                ts = _session_run_interval(d, eff_ph, prof, load_factor=eff_f)
            elif kd.startswith("run_"):
                prog = (
                    kd == "run_long" and eff_ph in ("build", "peak")
                    and not no_iv and d not in pn
                )
                ts = _session_run_easy(
                    d, mins, prof, with_strides=(kd == "run_easy_strides"),
                    progressive_long=prog, load_factor=eff_f,
                )
            elif kd == "mobility":
                ts = _session_mobility(d, mins)
            elif kd.startswith("strength"):
                var = "B" if kd == "strength_b" else (
                    "C" if kd in ("strength_c", "strength_c_max", "strength_max") else "A"
                )
                is_max = kd in ("strength_c_max", "strength_max") and (
                    prof.equipment_tier != EquipmentTier.TIER1_HOME or eff_ph in ("build", "peak")
                    or pol.goal_weights.get("maxStrength", 0) >= 0.15
                )
                ts = _session_strength(
                    d, eff_ph, prof, focus_max=is_max, session_variant=var,
                    load_factor=eff_f, signals=sig,
                )
        is_n = d in n_set
        days.append(WeekPlanDay(date=d, weekday=i, session=ts, is_night_shift=is_n,
                                note=_day_note(d, ts, is_n, pn)))
    pattern_sets, cr_notes = _audit_week_concurrency(days, sig)
    return WeekTemplateResult(
        days=days, effective_phase=eff_ph, effective_load_factor=eff_f,
        adaptation_reasons=rs, cr_advisories=cr_notes, weekly_pattern_sets=pattern_sets,
    )


def build_week_days_template(week_start: dt.date, **kwargs: Any) -> list[WeekPlanDay]:
    return build_week_days_with_outcome(week_start, **kwargs).days
