"""器材配置（REQ-PLAN-003）：用户实有器材与档位，供力量处方使用。

核实记录（V8，2026-12-04 同步实测 8 档）：
- 用户实有**成对**可调哑铃（每档两只），单只档位为
  ``2.5 / 3 / 4 / 5.5 / 6.5 / 7 / 8 / 9.5 kg``，共 8 档；
- 另有**徒手**（自重）。
- Plan 原记录「2.5/4/5/7.5/9 kg、单只/成对待核实」**有误**，已按实测更正。

约定：``StrengthSet.load_kg`` 记**单只**重量；双臂动作（如哑铃卧推、推举）
双手各持同重一只，双侧合计为单只 ×2（见 ``pair_total_kg``）。

取值来源：``Settings.dumbbell_weights_kg`` / ``Settings.dumbbell_is_pair``，
本模块只提供纯函数（描述 / 吸附 / 合计），不重复存放配置值。
"""

from __future__ import annotations

from collections.abc import Sequence


def _fmt(kg: float) -> str:
    """去掉无意义的小数点（2.5 → "2.5"，3.0 → "3"）。"""
    return f"{kg:g}"


def describe(weights_kg: Sequence[float], *, is_pair: bool) -> str:
    """生成供 LLM 提示使用的器材说明（单行）。"""
    tiers = "/".join(_fmt(w) for w in weights_kg)
    if is_pair:
        return (
            f"徒手（自重）+ 成对可调哑铃（单只档位 {tiers} kg；"
            "双臂动作双手各持同重一只，双侧合计＝单只×2）"
        )
    return f"徒手（自重）+ 单只可调哑铃（档位 {tiers} kg）"


def snap_load_kg(load_kg: float, weights_kg: Sequence[float]) -> float:
    """把任意负重吸附到最接近的可用**单只**档位（校验/纠正模型输出用）。"""
    if not weights_kg:
        return float(load_kg)
    return float(min(weights_kg, key=lambda w: abs(float(w) - float(load_kg))))


def pair_total_kg(per_side_kg: float, *, is_pair: bool) -> float:
    """双臂动作的双侧总负重：成对时＝单只 ×2，单只时＝单只 ×1。"""
    return float(per_side_kg) * (2 if is_pair else 1)


def next_pullup_stage(
    current_stage: int,
    *,
    hang_sec: float | None = None,
    neg_eccentric_sec: float | None = None,
    strict_reps: int | None = None,
) -> dict[str, object]:
    """Tier 1 居家引体四阶进阶判断：

    Stage 1（静止悬吊/肩胛引体，>=40s） ->
    Stage 2（跳起 5–8s 慢离心下放，>=5x3 组） ->
    Stage 3（弹力带助力引体，>=6–8 次 x3 组） ->
    Stage 4（严格自重引体向上）。
    """
    st = max(1, min(4, int(current_stage)))
    if st == 1:
        ready = hang_sec is not None and float(hang_sec) >= 40.0
        return {
            "current_stage": 1,
            "next_stage": 2 if ready else 1,
            "promote": ready,
            "criterion": "单杠静止悬吊累计达标 >= 40s 且肩胛下沉控制稳定",
            "next_focus": "跳起 5–8s 慢速离心下放（3 组 × 4–5 次）"
            if ready
            else "先用悬吊累积握力与肩胛控制（目标 >= 40s）",
        }
    if st == 2:
        ready = neg_eccentric_sec is not None and float(neg_eccentric_sec) >= 7.0
        return {
            "current_stage": 2,
            "next_stage": 3 if ready else 2,
            "promote": ready,
            "criterion": "可连续完成 3 组 × 5 次 >= 7s 匀速慢离心下放",
            "next_focus": "弹力带辅助全行程引体"
            if ready
            else "继续巩固 5–8s 慢离心下放与顶端停留 2s",
        }
    if st == 3:
        ready = strict_reps is not None and int(strict_reps) >= 3
        return {
            "current_stage": 3,
            "next_stage": 4 if ready else 3,
            "promote": ready,
            "criterion": "严格无助力标准引体 >= 3 次",
            "next_focus": "正式进入 Stage 4 严格引体双渐进容量累积"
            if ready
            else "保持弹力带低阻渐减 + 组首试 1–2 次严格引体",
        }
    return {
        "current_stage": 4,
        "next_stage": 4,
        "promote": False,
        "criterion": "已达 Stage 4（严格引体双渐进）",
        "next_focus": "按 3–8+ 次区间渐进，或 8+ 次后加轻负重",
    }


def rep_ladder_step(
    current_reps: int,
    current_load_kg: float,
    weights_kg: Sequence[float],
    *,
    rep_low: int = 8,
    rep_high: int = 12,
) -> dict[str, float | int | str]:
    """8 档成对哑铃双渐进推演（先满高次数，再跳下一可用重量档并回落起点次数）。"""
    tiers = sorted({float(w) for w in weights_kg})
    snapped = snap_load_kg(current_load_kg, tiers) if tiers else float(current_load_kg)
    reps = int(current_reps)
    if reps >= rep_high and tiers:
        higher = [w for w in tiers if w > snapped + 1e-6]
        if higher:
            nxt_w = higher[0]
            return {
                "action": "increase_weight",
                "target_load_kg": nxt_w,
                "target_reps": rep_low,
                "note": f"已满 {rep_high} 次且技术稳定，升档至单只 {_fmt(nxt_w)} kg × {rep_low} 次",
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
