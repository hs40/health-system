"""训练负荷域 —— 运动类型公式注册表与跨类型可比性验证状态。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.domain.load.sports import generic, running, strength
from app.domain.load.types import VS_INSUFFICIENT, VS_UNREGISTERED, VS_VERIFIED, RawLoad

Formula = Callable[..., RawLoad]

_REGISTRY: dict[str, Formula] = {
    "running": running.compute,
    "lap_swimming": running.compute,
    "hiit": running.compute,
    "indoor_cardio": running.compute,
    "hiking": running.compute,
    "strength_training": strength.compute,
}
DEFAULT: Formula = generic.compute

VERIFICATION: dict[str, str] = {
    "running": VS_VERIFIED,
    "strength_training": VS_INSUFFICIENT,
    "hiit": VS_INSUFFICIENT,
    "hiking": VS_INSUFFICIENT,
    "indoor_cardio": VS_INSUFFICIENT,
    "lap_swimming": VS_INSUFFICIENT,
}

_STATUS_NOTE: dict[str, str] = {
    VS_INSUFFICIENT: "该类型验证样本不足或结果不理想，跨运动类型可比性尚未确认",
    VS_UNREGISTERED: "该类型无专属公式（按 Banister TRIMP 兜底），可比性待验证",
}


def verification_for(sport: str) -> tuple[str, str]:
    if sport not in _REGISTRY:
        return VS_UNREGISTERED, _STATUS_NOTE[VS_UNREGISTERED]
    status = VERIFICATION.get(sport, VS_INSUFFICIENT)
    return status, _STATUS_NOTE.get(status, "")


def formula_for(sport: str) -> Formula:
    return _REGISTRY.get(sport, DEFAULT)


def formula_name(sport: str) -> str:
    return getattr(formula_for(sport), "__module__", "").rsplit(".", 1)[-1]


def compute(
    activity: dict[str, Any],
    *,
    max_hr: int | None = None,
    rest_hr: int | None = None,
    body_weight_kg: float | None = None,
    laps: list[dict[str, Any]] | None = None,
    records: list[dict[str, Any]] | None = None,
    lthr_bpm: int | None = None,
    lt_pace_sec_per_km: float | None = None,
    sex: str = "male",
    e1rm_map: dict[str, float] | None = None,
) -> RawLoad:
    """统一入口：按 ``typeKey`` 选公式并计算原始负荷。"""
    sport = str((activity.get("activityType") or {}).get("typeKey") or "other")
    fn = formula_for(sport)
    if fn is strength.compute:
        return fn(activity, body_weight_kg=body_weight_kg, e1rm_map=e1rm_map)
    opt = {
        "max_hr": max_hr,
        "rest_hr": rest_hr,
        "laps": laps,
        "records": records,
        "lthr_bpm": lthr_bpm,
        "lt_pace_sec_per_km": lt_pace_sec_per_km,
    }
    return fn(activity, sex=sex, **{k: v for k, v in opt.items() if v is not None})


__all__ = ["Formula", "VERIFICATION", "compute", "formula_for", "formula_name", "verification_for"]
