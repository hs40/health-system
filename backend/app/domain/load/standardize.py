"""训练负荷域 —— 有氧参考标尺与力量个人历史标定换算。

- 有氧类（HRSS）：``R = 100.0``（对应 60min @ LTHR = 100）。
- 力量训练（Volume Load kg）：独立力量轨运行；仅当提供个人历史标定常数 ``vl_to_hrss_k``
  （或 ``vl_ref_kg``）时映射为等量综合负荷，严禁硬编码全局魔数。
"""

from __future__ import annotations

from app.domain.load.sports import verification_for
from app.domain.load.types import RawLoad, StandardScore

LOAD_MODEL_VERSION = "3.0.0"
DEFAULT_REFERENCE = 100.0
AEROBIC_SPORTS = frozenset({"running", "lap_swimming", "hiit", "indoor_cardio", "hiking"})
MAX_SCORE = 100.0


def reference_for(sport: str, *, vl_ref_kg: float | None = None) -> float:
    if sport == "strength_training":
        return float(vl_ref_kg) if (vl_ref_kg is not None and vl_ref_kg > 0) else 0.0
    return DEFAULT_REFERENCE


def standardize(
    raw: RawLoad,
    *,
    reference: float | None = None,
    vl_to_hrss_k: float | None = None,
    vl_ref_kg: float | None = None,
) -> StandardScore:
    """将原始负荷映射为标准化分值；未标定力量保留独立吨位轨（不硬编码参考常数）。"""
    reason = str(raw.inputs.get("not_computable") or "")
    status, status_note = verification_for(raw.sport)

    if reason or raw.value <= 0:
        return StandardScore(
            activity_id=raw.activity_id,
            sport=raw.sport,
            raw=raw.value,
            score=0.0,
            reference_load=0.0,
            computed=False,
            reason=reason or "原始负荷为 0，无法标准化",
            verification_status=status,
            verification_note=status_note,
        )

    if raw.unit == "kg":
        if reference is not None and reference > 0:
            ref = float(reference)
            score = raw.value / ref * MAX_SCORE
            out_reason = ""
        elif vl_to_hrss_k is not None and vl_to_hrss_k > 0:
            score = raw.value * float(vl_to_hrss_k)
            ref = round(MAX_SCORE / float(vl_to_hrss_k), 1)
            out_reason = ""
        elif vl_ref_kg is not None and vl_ref_kg > 0:
            ref = float(vl_ref_kg)
            score = raw.value / ref * MAX_SCORE
            out_reason = ""
        else:
            return StandardScore(
                activity_id=raw.activity_id,
                sport=raw.sport,
                raw=raw.value,
                score=0.0,
                reference_load=0.0,
                computed=True,
                reason="力量独立双轨（尚未标定个人 VL↔HRSS 常数）",
                verification_status=status,
                verification_note=status_note,
            )
    else:
        ref = float(reference) if reference is not None else DEFAULT_REFERENCE
        if ref <= 0:
            return StandardScore(
                activity_id=raw.activity_id,
                sport=raw.sport,
                raw=raw.value,
                score=0.0,
                reference_load=0.0,
                computed=False,
                reason="参考负荷为 0，无法标准化",
                verification_status=status,
                verification_note=status_note,
            )
        score = raw.value / ref * MAX_SCORE
        out_reason = (
            f"超出 100（{score:.1f}），参考负荷 R={ref:g} 可能偏小" if score > MAX_SCORE else ""
        )

    return StandardScore(
        activity_id=raw.activity_id,
        sport=raw.sport,
        raw=raw.value,
        score=score,
        reference_load=ref,
        computed=True,
        reason=out_reason,
        verification_status=status,
        verification_note=status_note,
    )
