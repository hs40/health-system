"""S2.5 《无器械健身》YAYOG 1e/2e 分级、阶梯定时与 133 动作树引擎。"""

from __future__ import annotations

from typing import Literal

from sse_specialized._catalog_loader import load_catalog
from sse_specialized.contracts import GuardrailViolationError
from sse_specialized.strength.schemas import (
    YayogDirective,
    YayogGateTestInput,
    YayogPlanRequest,
    YayogTier,
    YayogTimerMode,
)

LADDER_DURATIONS_2E: dict[YayogTier, int] = {
    YayogTier.BASIC: 270,        # 4.5 min
    YayogTier.FIRST_CLASS: 330,  # 5.5 min
    YayogTier.MASTER_CLASS: 390, # 6.5 min
    YayogTier.CHIEF_CLASS: 450,  # 7.5 min
}


def determine_yayog_tier(gate: YayogGateTestInput) -> YayogTier:
    """根据俯卧撑/引体/深蹲/平板撑四项准入测试判定等级（木桶最短板）。"""
    scores: list[int] = []
    # 推
    if gate.pushup_max >= 35:
        scores.append(4)
    elif gate.pushup_max >= 20:
        scores.append(3)
    elif gate.pushup_max >= 10:
        scores.append(2)
    else:
        scores.append(1)
    # 拉
    if gate.pullup_max >= 12:
        scores.append(4)
    elif gate.pullup_max >= 6:
        scores.append(3)
    elif gate.pullup_max >= 2:
        scores.append(2)
    else:
        scores.append(1)
    # 腿
    if gate.squat_max >= 60:
        scores.append(4)
    elif gate.squat_max >= 40:
        scores.append(3)
    elif gate.squat_max >= 25:
        scores.append(2)
    else:
        scores.append(1)
    # 核心
    if gate.plank_sec >= 120:
        scores.append(4)
    elif gate.plank_sec >= 90:
        scores.append(3)
    elif gate.plank_sec >= 45:
        scores.append(2)
    else:
        scores.append(1)

    m = min(scores)
    return {
        1: YayogTier.BASIC,
        2: YayogTier.FIRST_CLASS,
        3: YayogTier.MASTER_CLASS,
        4: YayogTier.CHIEF_CLASS,
    }[m]


def get_ladder_duration_sec(edition: Literal["1.0", "2.0"], tier: YayogTier) -> int:
    """2.0 版按 4 级区分阶梯时长（270/330/390/450s）；1.0 版统一 450s（7.5 分钟）。"""
    if edition == "1.0":
        return 450
    return LADDER_DURATIONS_2E[tier]


def autoregulate_interval_reps(
    logged_sets: list[int],
    *,
    to_failure: bool = False,
) -> Literal["UPGRADE_VARIATION", "HOLD", "DOWNGRADE_VARIATION"]:
    """间隔组自动调节：<6 次降阶，6-11 次维持，3 组均 >=12 次且未力竭自动升阶。"""
    if logged_sets and min(logged_sets[-3:]) < 6:
        return "DOWNGRADE_VARIATION"
    if not to_failure and len(logged_sets) >= 3 and all(r >= 12 for r in logged_sets[-3:]):
        return "UPGRADE_VARIATION"
    return "HOLD"


def substitute_yayog_exercise(current_node_id: str, target_node_id: str) -> dict[str, object]:
    """基于 133 动作树同类别等阶替换，禁止跨类别（如 push -> legs）。"""
    cat = load_catalog("yayog_133_exercises")
    nodes = {n["node_id"]: n for n in cat.get("nodes", [])}
    cur = nodes.get(current_node_id)
    tgt = nodes.get(target_node_id)
    if cur is None or tgt is None:
        raise ValueError(f"Unknown YAYOG node_id: {current_node_id} -> {target_node_id}")
    if cur["category"] != tgt["category"]:
        raise GuardrailViolationError(
            "YAYOG-CROSS-CATEGORY",
            f"禁止跨类别替换（{cur['category']} -> {tgt['category']}），仅允许同类别内升降阶。",
            safe_fallback=f"请在 {cur['category']} 动作链中选择上下相邻阶位",
        )
    return dict(tgt)


def generate_yayog_week(req: YayogPlanRequest) -> YayogDirective:
    """生成 YAYOG 第 1-6 周（4天线性）或第 7-10 周（5天 DUP，周五 20min Stapper）。"""
    tier = req.tier or (
        determine_yayog_tier(req.gate_test) if req.gate_test else YayogTier.FIRST_CLASS
    )
    ladder_sec = get_ladder_duration_sec(req.edition, tier)
    autoreg = (
        autoregulate_interval_reps(req.logged_interval_sets)
        if req.logged_interval_sets is not None
        else None
    )

    t_lad = YayogTimerMode.LADDER.value
    t_int = YayogTimerMode.DENSITY_INTERVAL.value
    t_sup = YayogTimerMode.SUPERSET.value
    t_tab = YayogTimerMode.TABATA.value
    if req.week_number <= 2:
        mode: Literal["LP_4D", "DUP_5D"] = "LP_4D"
        days: list[dict[str, object]] = [
            {"day": 1, "focus": "push", "timer": t_lad, "duration_sec": ladder_sec},
            {"day": 2, "focus": "legs", "timer": t_lad, "duration_sec": ladder_sec},
            {"day": 3, "focus": "pull", "timer": t_lad, "duration_sec": ladder_sec},
            {"day": 4, "focus": "core", "timer": t_lad, "duration_sec": ladder_sec},
        ]
    elif req.week_number <= 4:
        mode = "LP_4D"
        days = [
            {"day": 1, "focus": "push", "timer": t_int, "duration_sec": 720},
            {"day": 2, "focus": "legs", "timer": t_int, "duration_sec": 720},
            {"day": 3, "focus": "pull", "timer": t_int, "duration_sec": 720},
            {"day": 4, "focus": "core", "timer": t_int, "duration_sec": 720},
        ]
    elif req.week_number <= 6:
        mode = "LP_4D"
        days = [
            {"day": 1, "focus": "push", "timer": t_sup, "duration_sec": 900},
            {"day": 2, "focus": "legs", "timer": t_sup, "duration_sec": 900},
            {"day": 3, "focus": "pull", "timer": t_sup, "duration_sec": 900},
            {"day": 4, "focus": "core", "timer": t_sup, "duration_sec": 900},
        ]
    else:
        mode = "DUP_5D"
        days = [
            {"day": 1, "focus": "push", "timer": t_lad, "duration_sec": ladder_sec},
            {"day": 2, "focus": "legs", "timer": t_int, "duration_sec": 720},
            {"day": 3, "focus": "pull", "timer": t_sup, "duration_sec": 900},
            {"day": 4, "focus": "core", "timer": t_tab, "duration_sec": 240},
            {
                "day": 5,
                "focus": "full_body",
                "timer": YayogTimerMode.STAPPER.value,
                "duration_sec": 1200,
            },
        ]

    return YayogDirective(
        tier=tier,
        edition=req.edition,
        week_number=req.week_number,
        periodization_mode=mode,
        ladder_duration_sec=ladder_sec,
        autoregulation_action=autoreg,
        days=days,
    )
