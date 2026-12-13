"""训练负荷域 —— 参考负荷比值标准化（原始负荷 / R × 100）。

固定参考负荷 R（不随个人历史动态漂移）：
- 有氧类（HRSS）：默认 ``R = 100.0``（对应 60min @ LTHR = 100）
- 力量训练（IWVL）：``R = 22556.8``（由 Foster sRPE 标定）
"""

from __future__ import annotations

from app.domain.load.sports import verification_for
from app.domain.load.types import RawLoad, StandardScore

LOAD_MODEL_VERSION = "2.0.0"
FOSTER_SRPE_PER_SCORE = 5.4
REFERENCE_IWVL = 22556.8
REFERENCE_LOAD: dict[str, float] = {"strength_training": REFERENCE_IWVL}
DEFAULT_REFERENCE = 100.0
AEROBIC_SPORTS = frozenset({"running", "lap_swimming", "hiit", "indoor_cardio", "hiking"})
MAX_SCORE = 100.0


def estimate_strength_srpe(
    avg_ri: float, sets_counted: int, dur_min: float
) -> tuple[float, float, float]:
    """按 %1RM 与有效时长封顶口径估算 ``(rpe_est, t_equiv, srpe_est)``。"""
    density_factor = (sets_counted / dur_min) / 0.5 if dur_min > 0 else 0.5
    if avg_ri >= 0.80:
        rpe_est = min(8.5, max(7.5, 7.5 + 10.0 * (avg_ri - 0.80)))
    elif avg_ri >= 0.67:
        rpe_est = min(7.5, max(6.5, 6.5 + (100.0 / 13.0) * (avg_ri - 0.67)))
    else:
        rpe_est = min(7.0, max(5.5, 5.5 + 1.5 * min(1.0, density_factor)))
    t_equiv = min(max(0.0, dur_min) * 0.80, max(0, sets_counted) * 2.5)
    return round(rpe_est, 4), round(t_equiv, 4), round(t_equiv * rpe_est, 4)


def reference_for(sport: str) -> float:
    return REFERENCE_LOAD.get(sport, DEFAULT_REFERENCE)


def standardize(raw: RawLoad, *, reference: float | None = None) -> StandardScore:
    """将原始负荷映射为 0–100 标准化分值（超 100 不截断，保留真实值并标注）。"""
    ref = reference if reference is not None else reference_for(raw.sport)
    reason = str(raw.inputs.get("not_computable") or "")
    status, status_note = verification_for(raw.sport)

    if reason or raw.value <= 0 or ref <= 0:
        score, computed = 0.0, False
        out_reason = reason or "原始负荷为 0，无法标准化"
    else:
        score = raw.value / ref * MAX_SCORE
        computed = True
        out_reason = (
            f"超出 100（{score:.1f}），参考负荷 R={ref:g} 可能偏小" if score > MAX_SCORE else ""
        )

    return StandardScore(
        activity_id=raw.activity_id,
        sport=raw.sport,
        raw=raw.value,
        score=score,
        reference_load=ref,
        computed=computed,
        reason=out_reason,
        verification_status=status,
        verification_note=status_note,
    )
