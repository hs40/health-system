"""三阶器材力量与三维核心训练模板（纯计算、无 IO）。

严格落实：
1. 六大基础动作模式（下肢推/髋铰链/水平推/水平拉/垂直推/垂直拉）+ 肩髋 Prehab；
2. 三维核心稳定（矢状抗伸展/额状抗侧屈/水平抗旋转）分周期序列，彻底替代单行合并占位；
3. Tier 1 单杠 4 阶 `0->1` 阶梯（第 1 阶从 25s 死挂 + 肩胛引体起步）；
4. Session A（maxStrength / 单侧或低次数高张力，150-180s 长休）
   与 Session B（肌肥大/肌耐力，45-75s 短休）分化。
"""

from __future__ import annotations

import datetime as dt

from app.domain import equipment
from app.domain import rule_registry as rr
from app.domain.prescription import complete_steps
from app.domain.training_profile import EquipmentTier, TrainingProfile
from app.domain.warmup_templates import build_ramp_warmup, build_static_cooldown
from app.schemas.domain import StrengthSet, TrainingSession
from app.schemas.enums import SessionStatus, Sport


def _pullup_exercise_for_stage(
    profile: TrainingProfile,
    sets_n: int,
    phase: str,
    *,
    stage_override: int | None = None,
    hang_sec_override: int | None = None,
) -> StrengthSet:
    """Tier 1 单杠 4 阶 `0->1` 渐进处方（第 1 阶默认 25s 悬吊起步）。"""
    if not profile.has_pullup_bar:
        w = equipment.snap_load_kg(8.0, profile.dumbbell_weights_kg)
        return StrengthSet(
            exercise="站姿双哑铃严格推举",
            sets=sets_n,
            reps=8 if phase == "peak" else 10,
            load_kg=w,
            rest_sec=90,
        )

    stage = int(stage_override if stage_override is not None else (profile.pullup_stage or 1))
    if profile.equipment_tier is EquipmentTier.TIER3_GYM and stage >= 3:
        return StrengthSet(
            exercise="正手严格引体向上（全幅度下巴过杠）",
            sets=sets_n,
            reps=6 if phase == "peak" else 8,
            load_kg=None,
            rest_sec=150 if phase == "peak" else 90,
        )
    if stage <= 1:
        base_hang = (
            int(hang_sec_override)
            if hang_sec_override is not None
            else int(profile.pullup_hang_sec or 25)
        )
        hang_s = max(25, min(55, base_hang + (5 if phase != "deload" else 0)))
        return StrengthSet(
            exercise=f"单杠直臂死挂({hang_s}s)+肩胛引体激活",
            sets=max(2, sets_n),
            reps=8 if phase != "deload" else 6,
            load_kg=None,
            rest_sec=75,
        )
    if stage == 2:
        return StrengthSet(
            exercise="单杠踩凳反手跳上顶峰悬吊+4-5s慢离心下放",
            sets=sets_n,
            reps=4 if phase != "deload" else 3,
            load_kg=None,
            rest_sec=120,
        )
    if stage == 3:
        return StrengthSet(
            exercise="单杠反/正手全幅度引体向上（禁晃荡借力）",
            sets=sets_n,
            reps=5 if phase != "deload" else 3,
            load_kg=None,
            rest_sec=150,
        )
    w_clip = equipment.snap_load_kg(4.0, profile.dumbbell_weights_kg)
    return StrengthSet(
        exercise="单杠负重引体向上（脚踝夹哑铃）",
        sets=sets_n,
        reps=5,
        load_kg=w_clip,
        rest_sec=180,
    )


def _core_sets_for_phase(
    phase: str, variant: str, sets_n: int, profile: TrainingProfile
) -> list[StrengthSet]:
    """[Verstegen] 三维支柱核心序列（独立拆项，禁止合并命名混淆等长/动态语义）。"""
    w_chop = (
        equipment.snap_load_kg(4.0, profile.dumbbell_weights_kg)
        if profile.dumbbell_weights_kg
        else 4.0
    )
    if phase == "deload" or phase == "transition":
        return [
            StrengthSet(
                exercise="死虫式核心抗伸展（每侧）", sets=2, reps=10, load_kg=None, rest_sec=60
            ),
            StrengthSet(
                exercise="侧桥支撑（每侧 20s 等长）", sets=2, reps=20, load_kg=None, rest_sec=60
            ),
        ]
    if phase == "peak":
        if variant == "A":
            return [
                StrengthSet(
                    exercise="毛巾滑地俯卧屈髋",
                    sets=min(4, sets_n),
                    reps=12,
                    load_kg=None,
                    rest_sec=60,
                ),
                StrengthSet(
                    exercise="单手单腿哑铃抗旋提拉", sets=3, reps=8, load_kg=w_chop, rest_sec=60
                ),
            ]
        return [
            StrengthSet(
                exercise="单腿直腿臀桥（每侧）", sets=3, reps=10, load_kg=None, rest_sec=60
            ),
            StrengthSet(
                exercise="侧桥下腿内收屈膝抗侧屈（每侧 30s）",
                sets=3,
                reps=30,
                load_kg=None,
                rest_sec=60,
            ),
        ]
    if phase == "build":
        if variant == "A":
            return [
                StrengthSet(
                    exercise="宽距平板鸟狗式对侧手脚抬（每侧）",
                    sets=3,
                    reps=10,
                    load_kg=None,
                    rest_sec=60,
                ),
                StrengthSet(
                    exercise="半跪姿哑铃斜向下劈抗旋（每侧）",
                    sets=3,
                    reps=10,
                    load_kg=w_chop,
                    rest_sec=60,
                ),
            ]
        return [
            StrengthSet(
                exercise="毛巾滑地仰卧屈膝（后链+核心）", sets=3, reps=10, load_kg=None, rest_sec=60
            ),
            StrengthSet(
                exercise="侧桥抬上侧腿（每侧 30s 等长）", sets=3, reps=30, load_kg=None, rest_sec=60
            ),
        ]
    # base
    if variant == "A":
        return [
            StrengthSet(
                exercise="死虫式核心抗伸展（每侧）", sets=3, reps=12, load_kg=None, rest_sec=60
            ),
            StrengthSet(
                exercise="基础侧桥支撑（每侧 20s 等长）", sets=2, reps=20, load_kg=None, rest_sec=60
            ),
        ]
    return [
        StrengthSet(exercise="夹巾臀桥（髋柱协同）", sets=3, reps=12, load_kg=None, rest_sec=60),
        StrengthSet(
            exercise="仰卧屈膝夹巾 90° 转髋（每侧）", sets=2, reps=8, load_kg=None, rest_sec=60
        ),
    ]


def _strength_volume_tier(load_factor: float, *, is_deload: bool) -> tuple[int, int, int, int]:
    """按目标负荷系数划分 4 档力量容量梯度 -> (main_sets, acc_sets, rep_delta, duration_min)。"""
    if is_deload:
        return 2, 2, 0, 40
    if load_factor < 0.95:
        return 3, 2, 0, 42
    if load_factor < 1.10:
        return 3, 3, 0, 46
    if load_factor < 1.20:
        return 4, 3, 0, 50
    return 4, 4, 2, 54


def _resolve_dumbbell_load(
    match_tokens: tuple[str, ...],
    target_pct: float,
    fallback_kg: float,
    e1rm_map: dict[str, float] | None,
    prof: TrainingProfile,
    *,
    bilateral: bool = True,
    body_weight_kg: float | None = None,
) -> float:
    """若有匹配动作历史 e1RM，按目标 %1RM 反算并吸附至家中 8 档真实哑铃片；无则回退档案默认档。"""
    weights = sorted(prof.dumbbell_weights_kg)
    if not e1rm_map or not weights:
        return fallback_kg

    matched_key: str | None = None
    matched_e1rm: float | None = None
    for k, val in e1rm_map.items():
        if val is None or float(val) <= 0:
            continue
        upper = k.upper()
        if any(tok in upper for tok in match_tokens):
            matched_key = k
            matched_e1rm = float(val)
            break

    if matched_key is None or matched_e1rm is None:
        return fallback_kg

    from app.domain.strength.exercises import effective_e1rm_load

    _, include_bw, bw_factor = effective_e1rm_load(
        matched_key,
        None,
        body_weight_kg,
        max_single_dumbbell_kg=float(weights[-1]),
    )
    target_total = matched_e1rm * float(target_pct)
    if include_bw and body_weight_kg and body_weight_kg > 0:
        target_ext = max(weights[0], target_total - float(body_weight_kg) * bw_factor)
    else:
        target_ext = target_total

    per_hand = (target_ext / 2.0) if (bilateral and prof.dumbbell_is_pair) else target_ext
    return equipment.snap_load_kg(per_hand, weights)


def _bump_set(sets_val: int, *, active: bool, cap: int = 5) -> int:
    return min(cap, sets_val + 1) if active else sets_val


def build_strength_session(
    day: dt.date,
    phase: str,
    prof: TrainingProfile,
    *,
    focus_max: bool = False,
    session_variant: str = "A",
    load_factor: float = 1.0,
    adjusted: bool = False,
    e1rm_map: dict[str, float] | None = None,
    weak_muscles: set[str] | frozenset[str] | None = None,
    body_weight_kg: float | None = None,
    pullup_stage_override: int | None = None,
    hang_sec_override: int | None = None,
) -> TrainingSession:
    """按器材梯队、周期阶段、4 档负荷系数、e1RM、肌群短板与 A/B/C 三分化模板构建力量课。

    - A 日：上肢推为主 + 辅助拉 + 补三头 + 抗旋核心
    - B 日：下肢后链 + 上肢垂直拉/单杠四阶 + 侧桥核心
    - C 日：全身增肌均衡 + 补胸背肩（周末或第三力量日）
    - 分目标组休：最大力量 120–180s、减脂增肌 60–120s、肌耐力 30–60s，严守 19:30 前完课。
    """
    weights = sorted(prof.dumbbell_weights_kg)
    w_light_def = equipment.snap_load_kg(4.0, weights) if weights else 4.0
    w_mid_def = equipment.snap_load_kg(6.5, weights) if weights else 6.5
    w_upper_def = equipment.snap_load_kg(8.0, weights) if weights else 8.0
    w_heavy_def = weights[-1] if weights else 9.5

    tier = prof.equipment_tier
    is_tier2_plus = tier in (EquipmentTier.TIER2_HOME_PLUS, EquipmentTier.TIER3_GYM)
    w_press_def = w_heavy_def if is_tier2_plus else w_upper_def
    w_hinge_def = w_heavy_def if is_tier2_plus else w_upper_def

    variant = (session_variant or "A").strip().upper()
    if variant not in ("A", "B", "C"):
        variant = "A"

    is_deload = phase in ("deload", "transition")
    is_max_day = (focus_max or phase == "peak") and not is_deload
    main_sets, acc_sets, rep_delta, base_dur = _strength_volume_tier(
        load_factor, is_deload=is_deload
    )
    weak = {m.upper() for m in (weak_muscles or ())} if not is_deload else set()

    target_pct = 0.60 if is_deload else (0.82 if is_max_day else 0.74)
    w_press_main = _resolve_dumbbell_load(
        ("BENCH_PRESS", "FLOOR_PRESS", "CHEST_PRESS"),
        target_pct,
        w_press_def,
        e1rm_map,
        prof,
        bilateral=True,
        body_weight_kg=body_weight_kg,
    )
    w_ohp = _resolve_dumbbell_load(
        ("SHOULDER_PRESS", "OVERHEAD_PRESS"),
        target_pct,
        w_mid_def,
        e1rm_map,
        prof,
        bilateral=True,
        body_weight_kg=body_weight_kg,
    )
    w_row_bi = _resolve_dumbbell_load(
        ("ROW", "BENT_OVER"),
        target_pct,
        w_upper_def,
        e1rm_map,
        prof,
        bilateral=True,
        body_weight_kg=body_weight_kg,
    )
    w_row_uni = _resolve_dumbbell_load(
        ("ONE_ARM", "SINGLE_ARM", "ROW"),
        target_pct,
        w_upper_def,
        e1rm_map,
        prof,
        bilateral=False,
        body_weight_kg=body_weight_kg,
    )
    w_squat = _resolve_dumbbell_load(
        ("GOBLET_SQUAT", "SQUAT"),
        target_pct,
        w_upper_def,
        e1rm_map,
        prof,
        bilateral=True,
        body_weight_kg=body_weight_kg,
    )
    w_split = _resolve_dumbbell_load(
        ("SPLIT_SQUAT", "LUNGE", "BULGARIAN"),
        target_pct,
        w_mid_def,
        e1rm_map,
        prof,
        bilateral=True,
        body_weight_kg=body_weight_kg,
    )
    w_rdl = _resolve_dumbbell_load(
        ("ROMANIAN_DEADLIFT", "DEADLIFT", "HINGE"),
        target_pct,
        w_hinge_def if is_max_day else w_upper_def,
        e1rm_map,
        prof,
        bilateral=True,
        body_weight_kg=body_weight_kg,
    )
    w_light = w_light_def
    w_mid = w_mid_def

    def _pullup(s_n: int) -> StrengthSet:
        return _pullup_exercise_for_stage(
            prof,
            s_n,
            phase,
            stage_override=pullup_stage_override,
            hang_sec_override=hang_sec_override,
        )

    if is_deload:
        dur = 40
        title = "轻负荷力量维持与核心拉伸 40min"
        strength = [
            StrengthSet(
                exercise="双哑铃高脚杯深蹲（2-1-2 节奏）",
                sets=2,
                reps=10,
                load_kg=w_light,
                rest_sec=90,
            ),
            StrengthSet(exercise="双哑铃罗马尼亚硬拉", sets=2, reps=10, load_kg=w_mid, rest_sec=90),
            StrengthSet(
                exercise="双哑铃地板卧推（底停 1s）", sets=2, reps=10, load_kg=w_mid, rest_sec=90
            ),
            _pullup(2),
            *_core_sets_for_phase(phase, variant, 2, prof),
        ]
    elif is_max_day:
        max_sets = (
            5 if load_factor >= 1.20 else (4 if (load_factor >= 1.10 or phase == "peak") else 3)
        )
        dur = min(prof.session_max_minutes, base_dur + 2)
        if tier is EquipmentTier.TIER3_GYM:
            title = f"健身房杠铃最大力量与核心 {dur}min"
            main_lifts = [
                StrengthSet(
                    exercise="低杠位杠铃背深蹲（破平行）",
                    sets=_bump_set(max_sets, active="QUADS" in weak),
                    reps=5,
                    load_kg=None,
                    rest_sec=180,
                ),
                StrengthSet(
                    exercise="杠铃传统硬拉（静止起始）",
                    sets=_bump_set(
                        max(2, max_sets - 1),
                        active="HAMSTRINGS" in weak or "GLUTES" in weak,
                    ),
                    reps=5,
                    load_kg=None,
                    rest_sec=180,
                ),
                StrengthSet(
                    exercise="杠铃平板卧推（触胸微停）",
                    sets=_bump_set(max_sets, active="CHEST" in weak),
                    reps=5,
                    load_kg=None,
                    rest_sec=150,
                ),
                _pullup(_bump_set(max_sets, active="LATS" in weak)),
            ]
        else:
            press_name = (
                "哑铃平板/上斜凳卧推（全幅度底停 1-2s）"
                if is_tier2_plus
                else "双哑铃地板卧推（底停 1-2s，肘外展 45-75°）"
            )
            title = f"居家单侧高张力力量与胸推强化 {dur}min"
            main_lifts = [
                StrengthSet(
                    exercise="保加利亚分腿蹲（底停 2s 消弹性，每侧）",
                    sets=_bump_set(max_sets, active="QUADS" in weak),
                    reps=6,
                    load_kg=w_split,
                    rest_sec=150,
                ),
                StrengthSet(
                    exercise="单腿哑铃罗马尼亚硬拉（每侧）",
                    sets=_bump_set(max_sets, active="HAMSTRINGS" in weak or "GLUTES" in weak),
                    reps=6,
                    load_kg=w_rdl,
                    rest_sec=150,
                ),
                StrengthSet(
                    exercise=press_name,
                    sets=_bump_set(max_sets, active="CHEST" in weak),
                    reps=6,
                    load_kg=w_press_main,
                    rest_sec=150,
                ),
                _pullup(_bump_set(max_sets, active="LATS" in weak)),
                StrengthSet(
                    exercise="站姿双哑铃严格推举（3-0-X 爆发向心）",
                    sets=_bump_set(max(3, max_sets - 1), active="SHOULDERS" in weak),
                    reps=6,
                    load_kg=w_ohp,
                    rest_sec=150,
                ),
            ]
        strength = [*main_lifts, *_core_sets_for_phase(phase, "A", max_sets, prof)]
    elif variant == "A":
        # Session A：上肢推为主（补胸/三头）+ 辅助拉 + 核心
        dur = min(prof.session_max_minutes, base_dur)
        bench_name = (
            "哑铃平板/30°上斜卧推（全幅度 3-1-1）"
            if is_tier2_plus
            else "双哑铃地板卧推（3-1-1 慢离心，底停 1s）"
        )
        title = f"居家上肢推力突破与三头强化（A日）{dur}min"
        strength = [
            StrengthSet(
                exercise="上斜/标准俯卧撑渐进（肘外展 45-60°，逐周降高度）",
                sets=_bump_set(main_sets, active="CHEST" in weak),
                reps=8 + rep_delta,
                load_kg=None,
                rest_sec=90,
            ),
            StrengthSet(
                exercise=bench_name,
                sets=_bump_set(main_sets, active="CHEST" in weak),
                reps=10,
                load_kg=w_press_main,
                rest_sec=120,
            ),
            StrengthSet(
                exercise="站姿双哑铃肩上推举",
                sets=_bump_set(acc_sets, active="SHOULDERS" in weak),
                reps=10,
                load_kg=w_ohp,
                rest_sec=90,
            ),
            StrengthSet(
                exercise="双哑铃俯身划船（肩胛后缩停 1s）",
                sets=_bump_set(acc_sets, active="LATS" in weak),
                reps=10,
                load_kg=w_row_bi,
                rest_sec=90,
            ),
            StrengthSet(
                exercise="窄距上斜俯卧撑 / 仰卧哑铃臂屈伸（补三头）",
                sets=_bump_set(acc_sets, active="TRICEPS" in weak),
                reps=12 + rep_delta,
                load_kg=w_light,
                rest_sec=90,
            ),
            *_core_sets_for_phase(phase, "A", main_sets, prof),
        ]
    elif variant == "B":
        # Session B：下肢后链 + 上肢垂直拉/单杠四阶 + 核心
        dur = min(prof.session_max_minutes, base_dur)
        title = f"居家下肢后链与单杠拉力（B日）{dur}min"
        strength = [
            StrengthSet(
                exercise="保加利亚分腿蹲（3-1-1 节奏，每侧）",
                sets=_bump_set(main_sets, active="QUADS" in weak),
                reps=8 + (1 if rep_delta else 0),
                load_kg=w_split,
                rest_sec=120,
            ),
            StrengthSet(
                exercise="双哑铃罗马尼亚硬拉（髋铰链主导）",
                sets=_bump_set(main_sets, active="HAMSTRINGS" in weak or "GLUTES" in weak),
                reps=10,
                load_kg=w_rdl,
                rest_sec=120,
            ),
            StrengthSet(
                exercise="单臂哑铃俯身划船（死点悬垂停 1s）",
                sets=_bump_set(max(acc_sets, 3), active="LATS" in weak),
                reps=10,
                load_kg=w_row_uni,
                rest_sec=90,
            ),
            _pullup(_bump_set(main_sets, active="LATS" in weak)),
            StrengthSet(
                exercise="哑铃颈后臂屈伸 / 弹力带三头下压",
                sets=_bump_set(acc_sets, active="TRICEPS" in weak),
                reps=12 + rep_delta,
                load_kg=w_light,
                rest_sec=90,
            ),
            *_core_sets_for_phase(phase, "B", main_sets, prof),
        ]
    else:
        # Session C：全身增肌均衡 + 补胸背肩（周末或第三力量日）
        dur = min(prof.session_max_minutes, base_dur)
        incline_name = (
            "哑铃 30° 上斜凳卧推（全幅度）"
            if is_tier2_plus
            else "垫肩微上斜哑铃卧推 / 俯卧撑支架推"
        )
        title = f"居家全身增肌均衡与胸背强化（C日）{dur}min"
        strength = [
            StrengthSet(
                exercise="高脚杯/双哑铃深蹲（3-1-1 控制）",
                sets=_bump_set(main_sets, active="QUADS" in weak),
                reps=10 + rep_delta,
                load_kg=w_squat,
                rest_sec=120,
            ),
            StrengthSet(
                exercise=incline_name,
                sets=_bump_set(main_sets, active="CHEST" in weak),
                reps=10,
                load_kg=w_press_main,
                rest_sec=120,
            ),
            StrengthSet(
                exercise="俯身哑铃划船 / 弹力带面拉（补上背与肩后束）",
                sets=_bump_set(acc_sets, active="LATS" in weak),
                reps=12,
                load_kg=w_row_bi,
                rest_sec=90,
            ),
            StrengthSet(
                exercise="站姿哑铃侧平举",
                sets=_bump_set(acc_sets, active="SHOULDERS" in weak),
                reps=12 + rep_delta,
                load_kg=w_light,
                rest_sec=90,
            ),
            *_core_sets_for_phase(phase, "B", main_sets, prof),
        ]

    if weak and not is_deload:
        dur = min(prof.session_max_minutes, dur + 2)

    name = f"调整：{title}" if adjusted else title
    return complete_steps(
        TrainingSession(
            id=f"session-{day.isoformat()}",
            date=day,
            sport=Sport.STRENGTH,
            name=name,
            target_hr_zone=None,
            duration_min=dur,
            warmup=build_ramp_warmup("strength", profile=prof, total_sec=360),
            main=[],
            cooldown=build_static_cooldown("strength", total_sec=600),
            strength=strength,
            rationale=rr.STRENGTH_ANTI_INSOMNIA_NOTE,
            status=SessionStatus.DRAFT,
            upload_allowed=True,
        )
    )
