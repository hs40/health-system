"""历史策略手动恢复前 7 项检查（纯逻辑、无 IO）。"""

from __future__ import annotations

from app.domain.strategy_validator import BOUNDARY_CASES, validate_strategy

_REQUIRED_CHECKS = (
    "target_complete",
    "target_verified",
    "safety_boundary_ok",
    "data_definition_compatible",
    "dependencies_available",
    "no_known_defects",
    "decision_impact_acceptable",
)


def check_restorable(
    *,
    target: dict,
    available_metrics: set[str] | None,
    safety_boundary_ok: bool = True,
    known_defect_reasons: list[str] | None = None,
    replay_total: int = 0,
    replay_matched: int = 0,
    min_replay_match: float = 0.80,
) -> dict:
    """恢复前 7 项检查：返回逐项结果、是否允许恢复与冲突说明。"""
    defects = list(known_defect_reasons or [])
    payload = target or {}
    report = validate_strategy(
        payload,
        cases=list(BOUNDARY_CASES),
        available_metrics=available_metrics,
        replay_total=replay_total,
        replay_matched=replay_matched,
        min_replay_match=min_replay_match,
    )
    by_key = {c.key: c for c in report.checks}
    deps_c, safe_c = by_key.get("deps"), by_key.get("safety")

    target_complete = bool(payload.get("season") and payload.get("focus"))
    deps_ok = bool(deps_c and deps_c.passed)
    safety_ok = bool(safety_boundary_ok and safe_c and safe_c.passed)
    data_compat = bool(report.passed and deps_ok)
    no_defects = not defects
    decision_ok = bool(report.passed)

    results = {
        "target_complete": target_complete,
        "target_verified": bool(report.passed),
        "safety_boundary_ok": safety_ok,
        "data_definition_compatible": data_compat,
        "dependencies_available": deps_ok,
        "no_known_defects": no_defects,
        "decision_impact_acceptable": decision_ok,
    }
    deps_msg = deps_c.detail if deps_c else "依赖校验未执行"
    safe_msg = safe_c.detail if safe_c else "安全检查未执行"
    fail_msg = "；".join(report.failures or ["运行校验未通过"])
    conflict_rules = (
        (target_complete, "目标版本内容不完整（缺少 season/focus），无法证明可恢复"),
        (deps_ok, f"当前策略依赖不可用：{deps_msg}"),
        (safety_ok, f"当前安全边界不允许或硬约束校验未通过：{safe_msg}"),
        (data_compat, "当前数据定义与目标版本不兼容（结构/依赖校验未通过）"),
        (no_defects, "目标版本存在已知缺陷：" + "；".join(defects)),
        (decision_ok, f"恢复后可能影响关键训练决策：{fail_msg}"),
    )
    return {
        "allowed": all(results[k] for k in _REQUIRED_CHECKS),
        "checks": results,
        "conflicts": [msg for ok, msg in conflict_rules if not ok],
        "validation": report.to_dict(),
    }


__all__ = ["check_restorable"]
