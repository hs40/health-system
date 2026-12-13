"""S2.4 Contreras 八大动作模式结构平衡审计与单侧换边规范。"""

from __future__ import annotations

from sse.load.strength import audit_structural_balance_8
from sse_specialized._catalog_loader import load_catalog
from sse_specialized.strength.schemas import StructuralBalanceAuditReport


def audit_contreras_balance(
    pattern_sets: dict[str, float],
    *,
    proximal_hamstring_sets: float = 0.0,
    distal_hamstring_sets: float = 0.0,
    exercise_ids: list[str] | None = None,
) -> StructuralBalanceAuditReport:
    """包装核心 8 模式拮抗肌审计，并核查保加利亚分腿蹲等单侧动作 60s 换边休息规则。"""
    base = audit_structural_balance_8(
        pattern_sets,
        proximal_hamstring_sets=proximal_hamstring_sets,
        distal_hamstring_sets=distal_hamstring_sets,
    )
    warnings = list(base.warnings)
    inter_side_rest: int | None = None

    if exercise_ids:
        cat = load_catalog("strength_exercises_unified")
        by_id = {ex["exercise_id"]: ex for ex in cat.get("exercises", [])}
        for ex_id in exercise_ids:
            ex = by_id.get(ex_id)
            if ex is None:
                continue
            flags = ex.get("safety_flags") or {}
            rest_s = int(flags.get("inter_side_rest_sec") or 0)
            if rest_s > 0:
                inter_side_rest = max(inter_side_rest or 0, rest_s)
                warnings.append(
                    f"{ex.get('name_zh', ex_id)} 触发单侧换边保护：左右腿交换间隙需休 {rest_s} 秒。"
                )

    return StructuralBalanceAuditReport(
        imbalanced_pairs=list(base.imbalanced_pairs),
        missing_hamstring_loci=list(base.missing_hamstring_loci),
        warnings=warnings,
        inter_side_rest_sec=inter_side_rest,
    )
