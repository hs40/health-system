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


def _pullup_exercise_for_stage(profile: TrainingProfile, sets_n: int, phase: str) -> StrengthSet:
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

    stage = int(profile.pullup_stage or 1)
    if profile.equipment_tier is EquipmentTier.TIER3_GYM and stage >= 3:
        return StrengthSet(
            exercise="正手严格引体向上（全幅度下巴过杠）",
            sets=sets_n,
            reps=6 if phase == "peak" else 8,
            load_kg=None,
            rest_sec=150 if phase == "peak" else 90,
        )
    if stage <= 1:
        hang_s = max(
            25, min(55, int(profile.pullup_hang_sec or 25) + (5 if phase != "deload" else 0))
        )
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
                exercise="死虫式核心抗伸展（每侧）", sets=2, reps=10, load_kg=None, rest_sec=45
            ),
            StrengthSet(
                exercise="侧桥支撑（每侧 20s 等长）", sets=2, reps=20, load_kg=None, rest_sec=45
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
                exercise="单腿直腿臀桥（每侧）", sets=3, reps=10, load_kg=None, rest_sec=45
            ),
            StrengthSet(
                exercise="侧桥下腿内收屈膝抗侧屈（每侧 30s）",
                sets=3,
                reps=30,
                load_kg=None,
                rest_sec=45,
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
                exercise="毛巾滑地仰卧屈膝（后链+核心）", sets=3, reps=10, load_kg=None, rest_sec=45
            ),
            StrengthSet(
                exercise="侧桥抬上侧腿（每侧 30s 等长）", sets=3, reps=30, load_kg=None, rest_sec=45
            ),
        ]
    # base
    if variant == "A":
        return [
            StrengthSet(
                exercise="死虫式核心抗伸展（每侧）", sets=3, reps=12, load_kg=None, rest_sec=60
            ),
            StrengthSet(
                exercise="基础侧桥支撑（每侧 20s 等长）", sets=2, reps=20, load_kg=None, rest_sec=45
            ),
        ]
    return [
        StrengthSet(exercise="夹巾臀桥（髋柱协同）", sets=3, reps=12, load_kg=None, rest_sec=45),
        StrengthSet(
            exercise="仰卧屈膝夹巾 90° 转髋（每侧）", sets=2, reps=8, load_kg=None, rest_sec=45
        ),
    ]


def build_strength_session(
    day: dt.date,
    phase: str,
    prof: TrainingProfile,
    *,
    focus_max: bool = False,
    session_variant: str = "A",
    load_factor: float = 1.0,
    adjusted: bool = False,
) -> TrainingSession:
    """按器材梯队、周期阶段与 Session A/B 分化构建完整力量课。"""
    weights = sorted(prof.dumbbell_weights_kg)
    w_light = equipment.snap_load_kg(4.0, weights) if weights else 4.0
    w_mid = equipment.snap_load_kg(6.5, weights) if weights else 6.5
    w_upper = equipment.snap_load_kg(8.0, weights) if weights else 8.0
    w_heavy = weights[-1] if weights else 9.5

    tier = prof.equipment_tier
    is_deload = phase in ("deload", "transition")
    is_max_day = (focus_max or phase == "peak") and not is_deload
    climb_bonus = 1 if (not is_deload and load_factor >= 1.15) else 0

    if is_deload:
        sets_n = 2
        dur = 40
        title = "轻负荷力量维持与核心拉伸 40min"
        strength = [
            StrengthSet(
                exercise="双哑铃高脚杯深蹲（2-1-2 节奏）",
                sets=2,
                reps=10,
                load_kg=w_light,
                rest_sec=60,
            ),
            StrengthSet(exercise="双哑铃罗马尼亚硬拉", sets=2, reps=10, load_kg=w_mid, rest_sec=60),
            StrengthSet(
                exercise="双哑铃地板卧推（底停 1s）", sets=2, reps=10, load_kg=w_mid, rest_sec=60
            ),
            _pullup_exercise_for_stage(prof, 2, phase),
            *_core_sets_for_phase(phase, session_variant, 2, prof),
        ]
    elif is_max_day:
        # Session A 最大力量/单侧高张力主日：5-6 次、底停 1-2s、组休 150-180s（绝不 <120s）
        sets_n = 4 if (climb_bonus or phase == "peak") else 3
        dur = min(prof.session_max_minutes, 48 + (4 if sets_n >= 4 else 0))
        if tier is EquipmentTier.TIER3_GYM:
            title = f"健身房杠铃最大力量与核心 {dur}min"
            main_lifts = [
                StrengthSet(
                    exercise="低杠位杠铃背深蹲（破平行）",
                    sets=sets_n,
                    reps=5,
                    load_kg=None,
                    rest_sec=180,
                ),
                StrengthSet(
                    exercise="杠铃传统硬拉（静止起始）",
                    sets=max(2, sets_n - 1),
                    reps=5,
                    load_kg=None,
                    rest_sec=180,
                ),
                StrengthSet(
                    exercise="杠铃平板卧推（触胸微停）",
                    sets=sets_n,
                    reps=5,
                    load_kg=None,
                    rest_sec=150,
                ),
                _pullup_exercise_for_stage(prof, sets_n, phase),
            ]
        else:
            title = f"居家单侧高张力力量与单杠 {dur}min"
            main_lifts = [
                StrengthSet(
                    exercise="保加利亚分腿蹲（底停 2s 消弹性，每侧）",
                    sets=sets_n,
                    reps=6,
                    load_kg=w_mid,
                    rest_sec=150,
                ),
                StrengthSet(
                    exercise="单腿哑铃罗马尼亚硬拉（每侧）",
                    sets=sets_n,
                    reps=6,
                    load_kg=w_heavy,
                    rest_sec=150,
                ),
                StrengthSet(
                    exercise="双哑铃地板卧推（底停 1-2s，肘外展 45-75°）",
                    sets=sets_n,
                    reps=6,
                    load_kg=w_heavy,
                    rest_sec=150,
                ),
                _pullup_exercise_for_stage(prof, sets_n, phase),
                StrengthSet(
                    exercise="站姿双哑铃严格推举（3-0-X 爆发向心）",
                    sets=max(3, sets_n - 1),
                    reps=6,
                    load_kg=w_upper,
                    rest_sec=150,
                ),
            ]
        strength = [*main_lifts, *_core_sets_for_phase(phase, "A", sets_n, prof)]
    elif session_variant == "B" or phase == "build":
        # Session B：肌肥大（3-1-1 慢离心）+ 肌耐力短休循环（30-60s / 60-75s）
        sets_n = 3 + climb_bonus
        is_endur = session_variant == "B"
        reps_n = 15 if is_endur else 10
        rest_s = 45 if is_endur else 75
        dur = min(prof.session_max_minutes, 44 + (3 if climb_bonus else 0))
        title = (
            f"居家肌耐力循环与髋柱核心 {dur}min"
            if is_endur
            else f"居家哑铃减脂增肌（3-1-1 控制）{dur}min"
        )
        strength = [
            StrengthSet(
                exercise="双哑铃高脚杯深蹲（3-1-1 慢离心）",
                sets=sets_n,
                reps=reps_n,
                load_kg=w_light if is_endur else w_mid,
                rest_sec=rest_s,
            ),
            StrengthSet(
                exercise="双哑铃罗马尼亚硬拉",
                sets=sets_n,
                reps=reps_n,
                load_kg=w_mid if is_endur else w_upper,
                rest_sec=rest_s,
            ),
            StrengthSet(
                exercise="标准俯卧撑 / 上斜俯卧撑（肘外展 45-75°）"
                if is_endur
                else "双哑铃地板卧推",
                sets=sets_n,
                reps=reps_n if is_endur else 10,
                load_kg=None if is_endur else w_upper,
                rest_sec=rest_s,
            ),
            StrengthSet(
                exercise="单臂哑铃俯身划船（死点悬垂停 1s）",
                sets=sets_n,
                reps=12 if is_endur else 10,
                load_kg=w_upper,
                rest_sec=rest_s,
            ),
            *_core_sets_for_phase(phase, "B", sets_n, prof),
        ]
    else:
        # Base Session A：AA 解剖适应（2-1-2 节奏）+ 单杠第 1 阶
        sets_n = 3 + climb_bonus
        dur = min(prof.session_max_minutes, 45 + (3 if climb_bonus else 0))
        title = f"居家复合增肌与单杠基础 {dur}min"
        strength = [
            StrengthSet(
                exercise="双哑铃高脚杯深蹲（2-1-2 节奏）",
                sets=sets_n,
                reps=12,
                load_kg=w_light,
                rest_sec=75,
            ),
            StrengthSet(
                exercise="双哑铃罗马尼亚硬拉", sets=sets_n, reps=12, load_kg=w_mid, rest_sec=75
            ),
            StrengthSet(
                exercise="双哑铃地板卧推（底停 1s）",
                sets=sets_n,
                reps=10,
                load_kg=w_upper,
                rest_sec=75,
            ),
            _pullup_exercise_for_stage(prof, sets_n, phase),
            StrengthSet(
                exercise="站姿双哑铃推举",
                sets=max(2, sets_n - 1),
                reps=10,
                load_kg=w_mid,
                rest_sec=75,
            ),
            *_core_sets_for_phase(phase, "A", sets_n, prof),
        ]

    name = f"调整：{title}" if adjusted else title
    return complete_steps(
        TrainingSession(
            id=f"session-{day.isoformat()}",
            date=day,
            sport=Sport.STRENGTH,
            name=name,
            target_hr_zone="Z2",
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
