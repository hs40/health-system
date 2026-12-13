"""器材配置纯函数（力量处方用）：档位说明、负重吸附、双侧合计、引体四阶与双渐进。"""

from __future__ import annotations

from collections.abc import Sequence

_PULLUP_STAGE_RULES: dict[int, tuple[str, str, str]] = {
    1: (
        "单杠静止悬吊累计达标 >= 40s 且肩胛下沉控制稳定",
        "跳起 5–8s 慢速离心下放（3 组 × 4–5 次）",
        "先用悬吊累积握力与肩胛控制（目标 >= 40s）",
    ),
    2: (
        "可连续完成 3 组 × 5 次 >= 7s 匀速慢离心下放",
        "弹力带辅助全行程引体",
        "继续巩固 5–8s 慢离心下放与顶端停留 2s",
    ),
    3: (
        "严格无助力标准引体 >= 3 次",
        "正式进入 Stage 4 严格引体双渐进容量累积",
        "保持弹力带低阻渐减 + 组首试 1–2 次严格引体",
    ),
}


def _fmt(kg: float) -> str:
    return f"{kg:g}"


def describe(weights_kg: Sequence[float], *, is_pair: bool) -> str:
    """生成供 LLM 提示使用的单行器材说明。"""
    tiers = "/".join(_fmt(w) for w in weights_kg)
    if is_pair:
        return (
            f"徒手（自重）+ 成对可调哑铃（单只档位 {tiers} kg；"
            "双臂动作双手各持同重一只，双侧合计＝单只×2）"
        )
    return f"徒手（自重）+ 单只可调哑铃（档位 {tiers} kg）"


def snap_load_kg(load_kg: float, weights_kg: Sequence[float]) -> float:
    """吸附到最接近的可用单只档位。"""
    if not weights_kg:
        return float(load_kg)
    return float(min(weights_kg, key=lambda w: abs(float(w) - float(load_kg))))


def pair_total_kg(per_side_kg: float, *, is_pair: bool) -> float:
    return float(per_side_kg) * (2 if is_pair else 1)


def next_pullup_stage(
    current_stage: int,
    *,
    hang_sec: float | None = None,
    neg_eccentric_sec: float | None = None,
    strict_reps: int | None = None,
) -> dict[str, object]:
    """Tier 1 居家引体四阶进阶判断。"""
    st = max(1, min(4, int(current_stage)))
    if st == 4:
        return {
            "current_stage": 4,
            "next_stage": 4,
            "promote": False,
            "criterion": "已达 Stage 4（严格引体双渐进）",
            "next_focus": "按 3–8+ 次区间渐进，或 8+ 次后加轻负重",
        }
    ready = (
        (st == 1 and hang_sec is not None and float(hang_sec) >= 40.0)
        or (st == 2 and neg_eccentric_sec is not None and float(neg_eccentric_sec) >= 7.0)
        or (st == 3 and strict_reps is not None and int(strict_reps) >= 3)
    )
    criterion, ready_focus, hold_focus = _PULLUP_STAGE_RULES[st]
    return {
        "current_stage": st,
        "next_stage": st + 1 if ready else st,
        "promote": ready,
        "criterion": criterion,
        "next_focus": ready_focus if ready else hold_focus,
    }


def rep_ladder_step(
    current_reps: int,
    current_load_kg: float,
    weights_kg: Sequence[float],
    *,
    rep_low: int = 8,
    rep_high: int = 12,
) -> dict[str, float | int | str]:
    """哑铃双渐进推演：满高次数后升下一可用重量档并回落起点次数。"""
    tiers = sorted({float(w) for w in weights_kg})
    snapped = snap_load_kg(current_load_kg, tiers) if tiers else float(current_load_kg)
    reps = int(current_reps)
    if reps >= rep_high and tiers:
        if higher := [w for w in tiers if w > snapped + 1e-6]:
            nxt = higher[0]
            return {
                "action": "increase_weight",
                "target_load_kg": nxt,
                "target_reps": rep_low,
                "note": f"已满 {rep_high} 次且技术稳定，升档至单只 {_fmt(nxt)} kg × {rep_low} 次",
            }
        return {
            "action": "increase_density_or_tempo",
            "target_load_kg": snapped,
            "target_reps": reps + 1,
            "note": f"已达最大哑铃档位 {_fmt(snapped)} kg，改用离心 3s 放慢或缩短组休渐进",
        }
    return {
        "action": "add_reps",
        "target_load_kg": snapped,
        "target_reps": min(rep_high, max(rep_low, reps + 1)),
        "note": f"维持 {_fmt(snapped)} kg，优先把每组次数推向 {rep_high} 次上限",
    }
