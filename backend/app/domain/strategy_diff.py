"""策略版本三层差异比较（摘要 / 关键差异 / 完整差异，含未变化项；纯逻辑无 IO）。"""

from __future__ import annotations

_KEY_PARAMS = (
    "endurance_ratio",
    "strength_ratio",
    "recovery_ratio",
    "weekly_load_factor",
    "intensity_ceiling",
)
_DICT_FIELDS = ("payload", "applicability_conditions", "safety_constraints")
_SCALAR_FIELDS = (
    "version_number",
    "status",
    "change_type",
    "change_reason",
    "evidence_summary",
    "expected_effect",
    "actual_effect",
    "validation_status",
    "created_by",
    "created_at",
    "effective_at",
)


def _cmp(name: str, a: object, b: object) -> dict:
    return {"field": name, "from": a, "to": b, "changed": a != b}


def _dict_cmp(a: dict, b: dict) -> dict:
    return {k: _cmp(k, a.get(k), b.get(k)) for k in sorted(set(a) | set(b))}


def diff_versions(a: dict, b: dict) -> dict:
    """比较旧版本 ``a`` 与新版本 ``b``，返回 summary / key_changes / full_diff 三层结构。"""
    pa, pb = a.get("payload") or {}, b.get("payload") or {}
    lim_a, lim_b = list(a.get("limitations") or []), list(b.get("limitations") or [])
    val_a, val_b = a.get("validation_result") or {}, b.get("validation_result") or {}
    return {
        "summary": {
            "change_overview": f"{a.get('version_number', '?')} → {b.get('version_number', '?')}",
            "change_type": b.get("change_type"),
            "change_reason": b.get("change_reason") or "",
            "actual_effect": b.get("actual_effect"),
            "expected_effect": b.get("expected_effect") or "",
            "main_risks": list(lim_b),
            "effective_at": b.get("effective_at"),
            "created_at": b.get("created_at"),
            "season_from": pa.get("season"),
            "season_to": pb.get("season"),
            "validation_status": b.get("validation_status"),
        },
        "key_changes": {
            "strategy_direction": _cmp("策略方向", pa.get("focus"), pb.get("focus")),
            "season": _cmp("季节", pa.get("season"), pb.get("season")),
            "key_params": {k: _cmp(k, pa.get(k), pb.get(k)) for k in _KEY_PARAMS},
            "applicability_conditions": _dict_cmp(
                a.get("applicability_conditions") or {}, b.get("applicability_conditions") or {}
            ),
            "safety_constraints": _dict_cmp(
                a.get("safety_constraints") or {}, b.get("safety_constraints") or {}
            ),
            "dependencies": _cmp(
                "重要依赖", pa.get("dependencies") or [], pb.get("dependencies") or []
            ),
            "expected_vs_actual": {
                "expected_effect": b.get("expected_effect") or "",
                "actual_effect": b.get("actual_effect"),
            },
        },
        "full_diff": {
            "scalar_fields": {k: _cmp(k, a.get(k), b.get(k)) for k in _SCALAR_FIELDS},
            "payload": _dict_cmp(pa, pb),
            "meta_fields": {f: _dict_cmp(a.get(f) or {}, b.get(f) or {}) for f in _DICT_FIELDS},
            "limitations": _cmp("limitations", lim_a, lim_b),
            "validation_result": _dict_cmp(val_a, val_b),
            "note": "包含未发生变化的项目；不得只显示变化项（§9.6.3）",
        },
    }


__all__ = ["diff_versions"]
