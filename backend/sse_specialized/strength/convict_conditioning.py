"""S2.3 《囚徒健身》CC1 六十式 + 爆发力法则 + CC2 门控校验。"""

from __future__ import annotations

from sse_specialized.contracts import GuardrailViolationError
from sse_specialized.strength.schemas import BodyweightDirective, BodyweightProgressionInput

RULE_OF_SIX_ALLOWED_TOTALS = {6, 12, 18}


def check_cc1_unlock(chain: str, target_step: int, progress: dict[str, int]) -> None:
    """CC1 六大动作链解锁门控：桥需深蹲&举腿>=6；倒立撑需俯卧撑>=6。"""
    if target_step < 1:
        return
    c = chain.lower()
    if c == "bridge":
        sq = int(progress.get("squat", 0))
        lr = int(progress.get("leg_raise", 0))
        if sq < 6 or lr < 6:
            raise GuardrailViolationError(
                "CC1-BRIDGE-GATE",
                f"开启《囚徒》桥系列需先达成深蹲>=6（当前 {sq}）与举腿>=6（当前 {lr}）。",
                safe_fallback="先巩固深蹲第6式与悬垂举腿第6式再解锁桥",
            )
    if c in ("handstand_pushup", "hspu"):
        pu = int(progress.get("pushup", 0))
        if pu < 6:
            raise GuardrailViolationError(
                "CC1-HSPU-GATE",
                f"开启倒立撑系列需先达成俯卧撑>=6（当前 {pu}）。",
                safe_fallback="继续推进俯卧撑链至第6式（窄距俯卧撑）",
            )


def check_cc2_gate(
    chain: str,
    progress: dict[str, int],
    *,
    clutch_flag_sec: float = 0.0,
) -> None:
    """CC2 进阶硬件门控：顺风旗推举需抓握>=10s；摔跤手桥需 CC1 桥第6式（Full Bridge）。"""
    c = chain.lower()
    if c == "press_flag" and clutch_flag_sec < 10.0:
        raise GuardrailViolationError(
            "CC2-FLAG-GATE",
            f"顺风旗推举要求抓握顺风旗稳定维持 >=10 秒（当前 {clutch_flag_sec:.1f}s）。",
            safe_fallback="先强化 Clutch Flag 静态悬停至 >=10s",
        )
    if c in ("neck_bridge", "wrestler_bridge") and int(progress.get("bridge", 0)) < 6:
        raise GuardrailViolationError(
            "CC2-NECK-GATE",
            "摔跤手颈桥必须先在 CC1 桥系列第 6 式（标准桥 Full Bridge）达标才可解锁。",
            safe_fallback="先巩固 CC1 桥第 6 式，且解锁后严格执行前后颈桥 1:1 平衡训练",
        )


_EXPLOSIVE_BASE_CHAIN_MAP: dict[str, str] = {
    "pushup": "pushup",
    "squat": "squat",
    "jump": "squat",
    "pullup": "pullup",
    "muscle_up": "pullup",
    "leg_raise": "leg_raise",
    "bridge": "bridge",
    "backflip": "bridge",
    "kip": "bridge",
    "handstand": "handstand_pushup",
    "hspu": "handstand_pushup",
}


def check_explosive_prerequisite(chain: str, progress: dict[str, int]) -> None:
    """爆发六艺全局前置锁：对应基础六艺未达 Step 5 禁止解锁爆发力动作。"""
    c = chain.lower()
    base_chain = next((v for k, v in _EXPLOSIVE_BASE_CHAIN_MAP.items() if k in c), None)
    if base_chain is None:
        return
    cur_step = int(progress.get(base_chain, 0))
    if cur_step < 5:
        raise GuardrailViolationError(
            "CC-EXPLOSIVE-PREREQ",
            f"爆发六艺 {chain} 要求对应基础六艺 {base_chain} >= Step 5（当前 Step {cur_step}）。",
            safe_fallback=f"先完成基础六艺 {base_chain} 第 5 式标准后再解锁爆发训练",
        )


def generate_explosive_workout(
    reps_per_set: int,
    sets: int,
    standing_rest_sec: int,
    *,
    is_timed_software: bool = False,
) -> dict[str, int | str | bool]:
    """爆发力链三大铁律：单组<=3次（Rule of Three）、总量<=18({6,12,18})、10-30s 站立间歇。"""
    if is_timed_software:
        return {
            "mode": "timed_software_5_to_10_min",
            "duration_min": 5,
            "rule_of_three_exempt": True,
        }
    if reps_per_set > 3:
        raise GuardrailViolationError(
            "CC-RULE-OF-THREE",
            f"爆发力训练严格遵循三原则（<=3 次/组），当前 {reps_per_set} 次违反募集原则。",
            safe_fallback="下调为 2-3 次/组，保持最大爆发速度",
        )
    total_reps = reps_per_set * sets
    if total_reps not in RULE_OF_SIX_ALLOWED_TOTALS:
        raise GuardrailViolationError(
            "CC-RULE-OF-SIX",
            f"爆发力单动作总次数 {total_reps} 超出六原则（6/12/18，最大上限 18 次）。",
            safe_fallback="调整为 6 组 × 2 次（12 次）或 6 组 × 3 次（18 次）",
        )
    if not (10 <= standing_rest_sec <= 30):
        raise GuardrailViolationError(
            "CC-STANDING-REST",
            f"爆发力组间休息必须维持 10-30 秒站立休息（当前 {standing_rest_sec}s）。",
            safe_fallback="设置组间站立休息 20 秒",
        )
    return {
        "mode": "explosive_rule_of_three_six",
        "reps_per_set": reps_per_set,
        "sets": sets,
        "total_reps": total_reps,
        "standing_rest_sec": standing_rest_sec,
    }


def evaluate_bodyweight_step(inp: BodyweightProgressionInput) -> BodyweightDirective:
    """统一执行 PARC 晋级门控 + CC1/CC2 链解锁 + 爆发力/单侧60s休息审计。"""
    check_cc1_unlock(inp.chain, inp.target_step, inp.cc1_progress)
    check_cc2_gate(inp.chain, inp.cc1_progress, clutch_flag_sec=inp.clutch_flag_sec)

    exp_rx: dict[str, int | str | bool] | None = None
    if inp.is_explosive_chain or inp.is_timed_software:
        exp_rx = generate_explosive_workout(
            inp.explosive_reps_per_set,
            inp.explosive_sets,
            inp.standing_rest_sec,
            is_timed_software=inp.is_timed_software,
        )
        if inp.is_explosive_chain and not inp.is_timed_software:
            check_explosive_prerequisite(inp.chain, inp.cc1_progress)

    warnings: list[str] = []
    if inp.chain.lower() in ("neck_bridge", "wrestler_bridge"):
        warnings.append("CC2 颈桥平衡原则：前颈桥与后颈桥训练量必须严格保持 1:1 平衡。")
    if not inp.parc.can_upgrade:
        warnings.append("PARC 晋级未全部达标：" + ", ".join(inp.parc.missing_criteria))

    inter_side: int | None = None
    if any("bulgarian" in ex.lower() for ex in inp.selected_exercises):
        inter_side = 60
        warnings.append("检测到保加利亚分腿蹲：双腿换边之间必须安排 60 秒休息以防单侧过劳。")

    return BodyweightDirective(
        chain=inp.chain,
        target_step=inp.target_step,
        can_upgrade=inp.parc.can_upgrade,
        missing_criteria=inp.parc.missing_criteria,
        explosive_prescription=exp_rx,
        inter_side_rest_sec=inter_side,
        warnings=warnings,
    )
