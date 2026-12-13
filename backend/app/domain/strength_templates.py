"""三阶器材力量与三维核心训练模板（纯计算、无 IO）。"""

from __future__ import annotations

import datetime as dt

from app.domain import equipment
from app.domain import rule_registry as rr
from app.domain.prescription import complete_steps
from app.domain.strength.exercises import effective_e1rm_load
from app.domain.training_profile import EquipmentTier, TrainingProfile
from app.domain.warmup_templates import build_ramp_warmup, build_static_cooldown
from app.schemas.domain import StrengthSet, TrainingSession
from app.schemas.enums import SessionStatus, Sport

_POST = ("HAMSTRINGS", "GLUTES")
_CORE_SPECS: dict[tuple[str, str], tuple[tuple[str, int | None, int, bool], ...]] = {
    ("deload", "*"): (
        ("死虫式核心抗伸展（每侧）", 2, 10, False), ("侧桥支撑（每侧 20s 等长）", 2, 20, False),
    ),
    ("peak", "A"): (("毛巾滑地俯卧屈髋", None, 12, False), ("单手单腿哑铃抗旋提拉", 3, 8, True)),
    ("peak", "*"): (
        ("单腿直腿臀桥（每侧）", 3, 10, False),
        ("侧桥下腿内收屈膝抗侧屈（每侧 30s）", 3, 30, False),
    ),
    ("build", "A"): (
        ("宽距平板鸟狗式对侧手脚抬（每侧）", 3, 10, False),
        ("半跪姿哑铃斜向下劈抗旋（每侧）", 3, 10, True),
    ),
    ("build", "*"): (
        ("毛巾滑地仰卧屈膝（后链+核心）", 3, 10, False),
        ("侧桥抬上侧腿（每侧 30s 等长）", 3, 30, False),
    ),
    ("base", "A"): (
        ("死虫式核心抗伸展（每侧）", 3, 12, False), ("基础侧桥支撑（每侧 20s 等长）", 2, 20, False),
    ),
    ("base", "*"): (
        ("夹巾臀桥（髋柱协同）", 3, 12, False), ("仰卧屈膝夹巾 90° 转髋（每侧）", 2, 8, False),
    ),
}
_LOAD_MATCHERS = {
    "press": (("BENCH_PRESS", "FLOOR_PRESS", "CHEST_PRESS"), True),
    "ohp": (("SHOULDER_PRESS", "OVERHEAD_PRESS"), True),
    "row_bi": (("ROW", "BENT_OVER"), True),
    "row_uni": (("ONE_ARM", "SINGLE_ARM", "ROW"), False),
    "squat": (("GOBLET_SQUAT", "SQUAT"), True),
    "split": (("SPLIT_SQUAT", "LUNGE", "BULGARIAN"), True),
    "rdl": (("ROMANIAN_DEADLIFT", "DEADLIFT", "HINGE"), True),
}
_PU_STAGES = {
    2: ("单杠踩凳反手跳上顶峰悬吊+4-5s慢离心下放", 3, 4, 120),
    3: ("单杠反/正手全幅度引体向上（禁晃荡借力）", 3, 5, 150),
}


def _s(ex: str, sets: int, reps: int, load: float | None = None, rest: int = 90) -> StrengthSet:
    return StrengthSet(exercise=ex, sets=sets, reps=reps, load_kg=load, rest_sec=rest)


def _pullup(
    prof: TrainingProfile, sets_n: int, phase: str,
    stage_ov: int | None, hang_ov: int | None,
) -> StrengthSet:
    if not prof.has_pullup_bar:
        return _s(
            "站姿双哑铃严格推举", sets_n, 8 if phase == "peak" else 10,
            equipment.snap_load_kg(8.0, prof.dumbbell_weights_kg), 90,
        )
    st = int(stage_ov if stage_ov is not None else (prof.pullup_stage or 1))
    dl = phase == "deload"
    if prof.equipment_tier is EquipmentTier.TIER3_GYM and st >= 3:
        return _s(
            "正手严格引体向上（全幅度下巴过杠）", sets_n,
            6 if phase == "peak" else 8, None, 150 if phase == "peak" else 90,
        )
    if st <= 1:
        base_h = int(hang_ov if hang_ov is not None else (prof.pullup_hang_sec or 25))
        hang_s = max(25, min(55, base_h + (0 if dl else 5)))
        return _s(f"单杠直臂死挂({hang_s}s)+肩胛引体激活", max(2, sets_n), 6 if dl else 8, None, 75)
    if st in _PU_STAGES:
        ex, r_dl, r_nm, rest = _PU_STAGES[st]
        return _s(ex, sets_n, r_dl if dl else r_nm, None, rest)
    return _s(
        "单杠负重引体向上（脚踝夹哑铃）", sets_n, 5,
        equipment.snap_load_kg(4.0, prof.dumbbell_weights_kg), 180,
    )


def _core_sets(phase: str, variant: str, sets_n: int, prof: TrainingProfile) -> list[StrengthSet]:
    w_c = equipment.snap_load_kg(4.0, prof.dumbbell_weights_kg) if prof.dumbbell_weights_kg else 4.0
    kp = "deload" if phase in ("deload", "transition") else (
        phase if phase in ("peak", "build") else "base"
    )
    rows = _CORE_SPECS.get((kp, variant)) or _CORE_SPECS[(kp, "*")]
    return [_s(e, min(4, sets_n) if n is None else n, r, w_c if uw else None, 60)
            for e, n, r, uw in rows]


def _vol_tier(lf: float, *, dl: bool) -> tuple[int, int, int, int]:
    if dl:
        return 2, 2, 0, 40
    for cut, tier in ((0.95, (3, 2, 0, 42)), (1.10, (3, 3, 0, 46)), (1.20, (4, 3, 0, 50))):
        if lf < cut:
            return tier
    return 4, 4, 2, 54


def _resolve_load(
    toks: tuple[str, ...], pct: float, fb: float, e1rm: dict[str, float] | None,
    prof: TrainingProfile, *, bi: bool, bw: float | None,
) -> float:
    ws = sorted(prof.dumbbell_weights_kg)
    if not e1rm or not ws:
        return fb
    hit = next(((k, float(v)) for k, v in e1rm.items()
                if v is not None and float(v) > 0 and any(t in k.upper() for t in toks)), None)
    if hit is None:
        return fb
    _, inc_bw, bw_f = effective_e1rm_load(hit[0], None, bw, max_single_dumbbell_kg=float(ws[-1]))
    tot = hit[1] * float(pct)
    ext = max(ws[0], tot - float(bw) * bw_f) if (inc_bw and bw and bw > 0) else tot
    return equipment.snap_load_kg((ext / 2.0) if (bi and prof.dumbbell_is_pair) else ext, ws)


def build_strength_session(
    day: dt.date, phase: str, prof: TrainingProfile, *,
    focus_max: bool = False, session_variant: str = "A", load_factor: float = 1.0,
    adjusted: bool = False, e1rm_map: dict[str, float] | None = None,
    weak_muscles: set[str] | frozenset[str] | None = None, body_weight_kg: float | None = None,
    pullup_stage_override: int | None = None, hang_sec_override: int | None = None,
) -> TrainingSession:
    """按器材梯队、周期阶段、4 档负荷系数、e1RM、肌群短板与 A/B/C 三分化模板构建力量课。"""
    ws = sorted(prof.dumbbell_weights_kg)
    snap = lambda kg: equipment.snap_load_kg(kg, ws) if ws else kg  # noqa: E731
    w_l, w_m, w_u, w_h = snap(4.0), snap(6.5), snap(8.0), (ws[-1] if ws else 9.5)
    tier = prof.equipment_tier
    is_t2 = tier in (EquipmentTier.TIER2_HOME_PLUS, EquipmentTier.TIER3_GYM)
    w_t2 = w_h if is_t2 else w_u
    var = (session_variant or "A").strip().upper()
    var = var if var in ("A", "B", "C") else "A"
    is_dl = phase in ("deload", "transition")
    is_max = (focus_max or phase == "peak") and not is_dl
    main_s, acc_s, rep_d, base_dur = _vol_tier(load_factor, dl=is_dl)
    weak = {m.upper() for m in (weak_muscles or ())} if not is_dl else set()
    pct = 0.60 if is_dl else (0.82 if is_max else 0.74)
    defs = {
        "press": w_t2, "ohp": w_m, "row_bi": w_u, "row_uni": w_u,
        "squat": w_u, "split": w_m, "rdl": w_t2 if is_max else w_u,
    }
    w = {
        k: _resolve_load(toks, pct, defs[k], e1rm_map, prof, bi=bi, bw=body_weight_kg)
        for k, (toks, bi) in _LOAD_MATCHERS.items()
    }
    pu = lambda n: _pullup(prof, n, phase, pullup_stage_override, hang_sec_override)  # noqa: E731
    b = lambda n, *ms: min(5, n + 1) if any(m in weak for m in ms) else n  # noqa: E731
    ms = 5 if load_factor >= 1.20 else (4 if (load_factor >= 1.10 or phase == "peak") else 3)

    press_n = (
        "哑铃平板/上斜凳卧推（全幅度底停 1-2s）" if is_t2
        else "双哑铃地板卧推（底停 1-2s，肘外展 45-75°）"
    )
    bench_n = (
        "哑铃平板/30°上斜卧推（全幅度 3-1-1）" if is_t2
        else "双哑铃地板卧推（3-1-1 慢离心，底停 1s）"
    )
    inc_n = "哑铃 30° 上斜凳卧推（全幅度）" if is_t2 else "垫肩微上斜哑铃卧推 / 俯卧撑支架推"
    d_norm = min(prof.session_max_minutes, base_dur)
    d_max = min(prof.session_max_minutes, base_dur + 2)

    key = (
        "dl" if is_dl else ("gym" if (is_max and tier is EquipmentTier.TIER3_GYM)
                            else ("max" if is_max else var))
    )
    tpls: dict[str, tuple[int, str, str, int, list[StrengthSet]]] = {
        "dl": (40, "轻负荷力量维持与核心拉伸 40min", var, 2, [
            _s("双哑铃高脚杯深蹲（2-1-2 节奏）", 2, 10, w_l), _s("双哑铃罗马尼亚硬拉", 2, 10, w_m),
            _s("双哑铃地板卧推（底停 1s）", 2, 10, w_m), pu(2),
        ]),
        "gym": (d_max, f"健身房杠铃最大力量与核心 {d_max}min", "A", ms, [
            _s("低杠位杠铃背深蹲（破平行）", b(ms, "QUADS"), 5, None, 180),
            _s("杠铃传统硬拉（静止起始）", b(max(2, ms - 1), *_POST), 5, None, 180),
            _s("杠铃平板卧推（触胸微停）", b(ms, "CHEST"), 5, None, 150), pu(b(ms, "LATS")),
        ]),
        "max": (d_max, f"居家单侧高张力力量与胸推强化 {d_max}min", "A", ms, [
            _s("保加利亚分腿蹲（底停 2s 消弹性，每侧）", b(ms, "QUADS"), 6, w["split"], 150),
            _s("单腿哑铃罗马尼亚硬拉（每侧）", b(ms, *_POST), 6, w["rdl"], 150),
            _s(press_n, b(ms, "CHEST"), 6, w["press"], 150), pu(b(ms, "LATS")),
            _s(
                "站姿双哑铃严格推举（3-0-X 爆发向心）",
                b(max(3, ms - 1), "SHOULDERS"), 6, w["ohp"], 150,
            ),
        ]),
        "A": (d_norm, f"居家上肢推力突破与三头强化（A日）{d_norm}min", "A", main_s, [
            _s("上斜/标准俯卧撑渐进（肘外展 45-60°，逐周降高度）", b(main_s, "CHEST"), 8 + rep_d),
            _s(bench_n, b(main_s, "CHEST"), 10, w["press"], 120),
            _s("站姿双哑铃肩上推举", b(acc_s, "SHOULDERS"), 10, w["ohp"]),
            _s("双哑铃俯身划船（肩胛后缩停 1s）", b(acc_s, "LATS"), 10, w["row_bi"]),
            _s("窄距上斜俯卧撑 / 仰卧哑铃臂屈伸（补三头）", b(acc_s, "TRICEPS"), 12 + rep_d, w_l),
        ]),
        "B": (d_norm, f"居家下肢后链与单杠拉力（B日）{d_norm}min", "B", main_s, [
            _s("保加利亚分腿蹲（3-1-1 节奏，每侧）", b(main_s, "QUADS"), 8 + (1 if rep_d else 0),
               w["split"], 120),
            _s("双哑铃罗马尼亚硬拉（髋铰链主导）", b(main_s, *_POST), 10, w["rdl"], 120),
            _s("单臂哑铃俯身划船（死点悬垂停 1s）", b(max(acc_s, 3), "LATS"), 10, w["row_uni"]),
            pu(b(main_s, "LATS")),
            _s("哑铃颈后臂屈伸 / 弹力带三头下压", b(acc_s, "TRICEPS"), 12 + rep_d, w_l),
        ]),
        "C": (d_norm, f"居家全身增肌均衡与胸背强化（C日）{d_norm}min", "B", main_s, [
            _s("高脚杯/双哑铃深蹲（3-1-1 控制）", b(main_s, "QUADS"), 10 + rep_d, w["squat"], 120),
            _s(inc_n, b(main_s, "CHEST"), 10, w["press"], 120),
            _s("俯身哑铃划船 / 弹力带面拉（补上背与肩后束）", b(acc_s, "LATS"), 12, w["row_bi"]),
            _s("站姿哑铃侧平举", b(acc_s, "SHOULDERS"), 12 + rep_d, w_l),
        ]),
    }
    dur, title, c_var, c_s, lifts = tpls[key]
    if weak and not is_dl:
        dur = min(prof.session_max_minutes, dur + 2)
    return complete_steps(TrainingSession(
        id=f"session-{day.isoformat()}", date=day, sport=Sport.STRENGTH,
        name=f"调整：{title}" if adjusted else title, target_hr_zone=None, duration_min=dur,
        warmup=build_ramp_warmup("strength", profile=prof, total_sec=360), main=[],
        cooldown=build_static_cooldown("strength", total_sec=600),
        strength=[*lifts, *_core_sets(phase, c_var, c_s, prof)],
        rationale=rr.STRENGTH_ANTI_INSOMNIA_NOTE, status=SessionStatus.DRAFT, upload_allowed=True,
    ))
