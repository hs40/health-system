"""训练负荷域 —— 未登记运动类型兜底公式（复用有氧 Banister TRIMP/HRSS）。"""

from __future__ import annotations

from typing import Any

from app.domain.load.sports import running
from app.domain.load.types import RawLoad

FORMULA = running.FORMULA
UNIT = running.UNIT


def compute(
    activity: dict[str, Any],
    *,
    max_hr: int = 180,
    rest_hr: int = 52,
    laps: list[dict[str, Any]] | None = None,
    records: list[dict[str, Any]] | None = None,
    lthr_bpm: int | None = None,
    lt_pace_sec_per_km: float | None = None,
    sex: str = "male",
    **_unused: Any,
) -> RawLoad:
    raw = running.compute(
        activity,
        max_hr=max_hr,
        rest_hr=rest_hr,
        laps=laps,
        records=records,
        lthr_bpm=lthr_bpm,
        lt_pace_sec_per_km=lt_pace_sec_per_km,
        sex=sex,
    )
    inputs = {
        **raw.inputs,
        "unregistered_sport": True,
        "note": "该运动类型未登记专属公式，按 Banister TRIMP 兜底，口径待验证",
    }
    return RawLoad(raw.activity_id, raw.sport, raw.value, raw.unit, raw.formula, inputs)
