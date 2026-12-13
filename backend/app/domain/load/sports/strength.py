"""训练负荷域 —— 力量训练原始负荷（Volume Load 总吨位 + 17 肌群有效硬组数 + 8 模式）。"""

from __future__ import annotations

from typing import Any

from app.domain.load.types import RawLoad
from app.domain.strength import exercises

FORMULA = exercises.FORMULA
UNIT = exercises.UNIT
SPORTS: frozenset[str] = frozenset({"strength_training"})


def compute(
    activity: dict[str, Any],
    *,
    body_weight_kg: float | None = None,
    e1rm_map: dict[str, float] | None = None,
    **_unused: Any,
) -> RawLoad:
    """由一条力量活动 payload 计算 Volume Load (kg) 与 17 肌群 / 8 模式有效组数。"""
    activity_id = str(activity.get("activityId") or "")
    type_key = str((activity.get("activityType") or {}).get("typeKey") or "strength_training")
    sets = activity.get("summarizedExerciseSets") or []
    inputs: dict[str, Any] = {
        "sets_count": len(sets) if isinstance(sets, list) else 0,
        "body_weight_kg": body_weight_kg,
        "isometric_sec_per_rep": exercises.ISOMETRIC_SEC_PER_REP,
    }
    if not isinstance(sets, list) or not sets:
        inputs["not_computable"] = "缺少动作明细（summarizedExerciseSets）"
        return RawLoad(activity_id, type_key, 0.0, UNIT, FORMULA, inputs)

    value, detail = exercises.compute_volume_load(sets, body_weight_kg, e1rm_map=e1rm_map)
    inputs.update(detail)
    if unknown := exercises.unknown_keys(sets):
        inputs["unknown_exercises"] = unknown
    if value <= 0:
        if detail.get("not_computable"):
            reason = "；".join(detail["not_computable"])
        elif unknown:
            names = "、".join(str(u["key"]) for u in unknown[:5])
            reason = f"含未登记动作（{names}），待补充动作口径后计入"
        else:
            reason = "所有动作均已剔除或无有效组次"
        inputs["not_computable"] = reason
    return RawLoad(activity_id, type_key, value, UNIT, FORMULA, inputs)
