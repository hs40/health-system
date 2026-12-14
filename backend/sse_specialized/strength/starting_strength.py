"""S2.2 Starting Strength 3e 杠铃新手线性进阶与 18 项动作错误诊断。"""

from __future__ import annotations

from sse._catalog_loader import load_catalog as load_core_catalog
from sse_specialized.contracts import GuardrailViolationError
from sse_specialized.strength.schemas import (
    BarbellExercise,
    BarbellNLPDirective,
    BarbellNLPStateInput,
)

# Starting Strength 18 项动作错误诊断代码库（SQ_01~05 / BP_01~04 / DL_01~04 / OHP_01~03 / PC_01~02）
FORM_FAULT_CODES: dict[str, dict[str, str]] = {
    "SQ_01": {
        "name": "浅蹲/未低于平行线",
        "severity": "WARN",
        "cue": "髋折痕低于髌骨上缘再蹬起",
    },
    "SQ_02": {
        "name": "膝内扣（Knee Valgus）",
        "severity": "WARN",
        "cue": "主动外展膝盖对准脚尖方向",
    },
    "SQ_03": {
        "name": "屁股眨眼/下背圆屈",
        "severity": "WARN",
        "cue": "Valsalva 憋气锁定下背伸展",
    },
    "SQ_04": {
        "name": "重心前移至脚尖",
        "severity": "WARN",
        "cue": "杠铃杆轨迹垂直足中 Mid-foot",
    },
    "SQ_05": {
        "name": "颈部过伸抬头",
        "severity": "INFO",
        "cue": "视线固定前方地面 1.2-1.5 米",
    },
    "BP_01": {
        "name": "无拇指半握（自杀握法）",
        "severity": "BLOCK",
        "cue": "立即改为全握！严禁无拇指托杠",
    },
    "BP_02": {
        "name": "腕关节过度背伸塌陷",
        "severity": "WARN",
        "cue": "杠铃落于掌根大鱼际正上方",
    },
    "BP_03": {
        "name": "手肘外展 90 度",
        "severity": "WARN",
        "cue": "上臂与躯干呈约 45-75 度夹角",
    },
    "BP_04": {
        "name": "臀部离开凳面",
        "severity": "WARN",
        "cue": "双足蹬地但臀大肌紧贴卧推凳",
    },
    "DL_01": {
        "name": "圆背硬拉（腰椎屈曲）",
        "severity": "BLOCK",
        "cue": "立即停组！挺胸锁定下背再拉",
    },
    "DL_02": {
        "name": "杠铃远离小腿胫骨",
        "severity": "WARN",
        "cue": "杠铃全程贴近胫骨大腿中线",
    },
    "DL_03": {
        "name": "拉前先蹲臀位过低",
        "severity": "WARN",
        "cue": "肩胛骨正对杠铃，胫骨触杠",
    },
    "DL_04": {
        "name": "锁定阶段过度后仰顶腰",
        "severity": "WARN",
        "cue": "夹臀完成锁定，切勿反弓腰椎",
    },
    "OHP_01": {
        "name": "借力微蹲（变成推借）",
        "severity": "WARN",
        "cue": "膝髋锁死，不得屈膝借力",
    },
    "OHP_02": {
        "name": "绕头前推弧度过大",
        "severity": "WARN",
        "cue": "微仰头让开路径，过额后钻头",
    },
    "OHP_03": {
        "name": "肘尖落后于杠铃",
        "severity": "WARN",
        "cue": "底位手肘略微前探至杠铃前方",
    },
    "PC_01": {
        "name": "提前屈臂拉杠",
        "severity": "WARN",
        "cue": "三关节充分爆发前手臂保持伸直",
    },
    "PC_02": {
        "name": "单组超 3 次/疲劳形变",
        "severity": "BLOCK",
        "cue": "爆发翻仅限 1-3 次/组",
    },
}


def check_core_movement_blacklist(exercise_id: str) -> None:
    """校验是否命中高危黑名单动作（半蹲/下斜卧推/颈后推举/吊环臂屈伸）。"""
    cat = load_core_catalog("core_exercises_80")
    for item in cat.get("exercises", []):
        if item.get("exercise_id") == exercise_id and item.get("blacklisted"):
            raise GuardrailViolationError(
                "SS3-BLACKLIST",
                f"动作 {exercise_id}（{item.get('name_zh')}）属于黑名单高危动作，已阻止下发。",
                safe_fallback="使用全幅度平行以下深蹲 / 平板卧推 / 颈前过头推举替代",
            )


def generate_ss_warmup_ladder(
    working_weight_kg: float,
    work_sets: int = 3,
    work_reps: int = 5,
) -> list[dict[str, float | int | str]]:
    """生成 Starting Strength 标志性热身阶梯：空杆 20kg × 2 × 5 起始，末组热身 1-2 次。"""
    ladder: list[dict[str, float | int | str]] = [
        {"stage": "warmup_bar", "weight_kg": 20.0, "sets": 2, "reps": 5},
    ]
    w = float(working_weight_kg)
    if w > 25.0:
        candidates = [
            (round((w * 0.45) / 2.5) * 2.5, 1, 5, "warmup_1"),
            (round((w * 0.65) / 2.5) * 2.5, 1, 3, "warmup_2"),
            (round((w * 0.85) / 2.5) * 2.5, 1, 2, "warmup_final"),
        ]
        seen = {20.0}
        for wt, s, r, label in candidates:
            wt = max(20.0, wt)
            if wt < w and wt not in seen:
                seen.add(wt)
                ladder.append({"stage": label, "weight_kg": wt, "sets": s, "reps": r})
        # 确保末组热身一定 <= 2 次且不等于工作组
        if len(ladder) > 1:
            ladder[-1]["reps"] = min(2, int(ladder[-1]["reps"]))
    ladder.append({"stage": "work", "weight_kg": round(w, 2), "sets": work_sets, "reps": work_reps})
    return ladder


def advance_nlp_state(inp: BarbellNLPStateInput) -> BarbellNLPDirective:
    """推动 Starting Strength NLP 三阶段状态机与微调递增（含 0.25-1.0kg 微量增重）。"""
    diagnostics = [
        {"code": c, **FORM_FAULT_CODES[c]}
        for c in inp.fault_codes
        if c in FORM_FAULT_CODES
    ]
    blocked = any(d["severity"] == "BLOCK" for d in diagnostics)
    notes: list[str] = []

    if inp.exercise is BarbellExercise.POWER_CLEAN:
        nlp_phase = 2
    elif inp.deadlift_stalled:
        nlp_phase = 2
        notes.append("硬拉进入停滞：建议切入 NLP Phase 2，隔次交替安排 Power Clean。")
    else:
        nlp_phase = 1

    is_upper = inp.exercise in (BarbellExercise.BENCH_PRESS, BarbellExercise.OVERHEAD_PRESS)
    micro_loading = False
    if blocked:
        inc = 0.0
        notes.append("存在 BLOCK 级技术错误，本次保持原重量先修正动作轨迹。")
    elif not inp.completed_all_reps:
        if inp.consecutive_stalls >= 3:
            reset_w = max(20.0, round((inp.working_weight_kg * 0.90) / 2.5) * 2.5)
            inc = round(reset_w - inp.working_weight_kg, 2)
            notes.append(
                f"连续 {inp.consecutive_stalls} 次未能完成目标次数：执行 -10% 重置"
                f"（{inp.working_weight_kg:g} -> {reset_w:g} kg）。"
            )
        else:
            inc = 0.0
            notes.append("未完成全部目标次数：维持当前负重（连续 3 次失败则回退 -10% 重置）。")
    elif is_upper and (inp.consecutive_stalls >= 1 or inp.working_weight_kg >= 50.0):
        # 上肢进入微调递增区间：0.25 - 1.0 kg
        inc = 0.5 if inp.exercise is BarbellExercise.OVERHEAD_PRESS else 1.0
        micro_loading = True
        notes.append(f"上肢开启微调小杠铃片递增（+{inc:g} kg，0.25-1.0 kg 规范）。")
    elif inp.exercise is BarbellExercise.DEADLIFT and inp.working_weight_kg < 100.0:
        inc = 5.0
    elif is_upper:
        inc = 2.5
    else:
        inc = 2.5

    next_w = round(inp.working_weight_kg + inc, 2)
    ladder = generate_ss_warmup_ladder(next_w, inp.sets, inp.reps_per_set)
    return BarbellNLPDirective(
        exercise=inp.exercise,
        nlp_phase=nlp_phase,
        next_weight_kg=next_w,
        increment_kg=inc,
        micro_loading_active=micro_loading,
        warmup_ladder=ladder,
        blocked=blocked,
        fault_diagnostics=diagnostics,
        notes=notes,
    )
