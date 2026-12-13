"""训练负荷域类型定义：原始负荷与标准化分值严格分层。"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

TIER_COUNTED = "counted"
TIER_RECORD_ONLY = "record_only"
TIER_EXCLUDED = "excluded"

VS_VERIFIED = "verified"
VS_INSUFFICIENT = "insufficient"
VS_UNREGISTERED = "unregistered"


@dataclass(frozen=True, slots=True)
class RawLoad:
    """单次活动原始负荷（量纲随类型不同，不跨类型相加）。"""

    activity_id: str
    sport: str
    value: float
    unit: str            # "hrss" | "iwvl"
    formula: str         # "running_trimp_sec_v2" | "strength_iwvl_v3"
    inputs: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "activity_id": self.activity_id,
            "sport": self.sport,
            "value": round(self.value, 3),
            "unit": self.unit,
            "formula": self.formula,
            "inputs": self.inputs,
        }


@dataclass(frozen=True, slots=True)
class StandardScore:
    """单次活动标准化分值（参考负荷比值法，内部保留精度）。"""

    activity_id: str
    sport: str
    raw: float
    score: float
    reference_load: float
    computed: bool = True
    reason: str = ""
    verification_status: str = VS_VERIFIED
    verification_note: str = ""

    @property
    def verified(self) -> bool:
        return self.verification_status == VS_VERIFIED

    @property
    def display(self) -> int:
        return max(1, int(self.score + 0.5)) if self.computed else 0

    def to_dict(self) -> dict:
        return {
            "activity_id": self.activity_id,
            "sport": self.sport,
            "raw": round(self.raw, 3),
            "score": round(self.score, 2),
            "display": self.display if self.computed else None,
            "reference_load": self.reference_load,
            "computed": self.computed,
            "reason": self.reason,
            "verification_status": self.verification_status,
            "verification_note": self.verification_note,
        }


@dataclass(frozen=True, slots=True)
class DailyLoad:
    """某日负荷汇总：类型日累计 + 每日总负荷 + 双模态明细。"""

    date: dt.date
    by_sport: dict[str, float]
    total: float
    contributions: tuple[StandardScore, ...] = ()
    not_computable: tuple[StandardScore, ...] = ()
    load_model_version: str = "2.0.0"
    hrss_load: float | None = None
    iwvl_load: float | None = None
    estimated_srpe: float | None = None
    effective_hard_sets: dict[str, float] = field(default_factory=dict)
    aerobic_efficiency: float | None = None
    decoupling_pct: float | None = None

    @property
    def unverified_sports(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for c in self.contributions:
            if not c.verified:
                out.setdefault(c.sport, c.verification_status)
        return out

    def to_dict(self) -> dict:
        return {
            "date": self.date.isoformat(),
            "total": round(self.total, 2),
            "by_sport": {k: round(v, 2) for k, v in sorted(self.by_sport.items())},
            "activities": [c.to_dict() for c in self.contributions],
            "not_computable": [c.to_dict() for c in self.not_computable],
            "unverified_sports": self.unverified_sports,
            "load_model_version": self.load_model_version,
            "hrss_load": self.hrss_load,
            "iwvl_load": self.iwvl_load,
            "effective_hard_sets": self.effective_hard_sets,
            "aerobic_efficiency": self.aerobic_efficiency,
            "decoupling_pct": self.decoupling_pct,
        }


@dataclass(frozen=True, slots=True)
class AcwrState:
    """单轨 42d/7d EWMA ACWR 与 Foster 单一性状态。"""

    date: dt.date
    acute_ewma: float
    chronic_ewma: float
    ratio: float | None
    tsb_42d: float = 0.0
    monotony_7d: float | None = None
    weekly_strain: float | None = None
    acwr_uncertain: bool = False
    sufficient: bool = True
    note: str = ""

    @property
    def zone(self) -> str:
        if self.ratio is None:
            return "not_available"
        if self.ratio < 0.8:
            return "undertraining"
        if self.ratio <= 1.3:
            return "sweet_spot"
        return "elevated" if self.ratio <= 1.5 else "danger"

    def to_dict(self) -> dict:
        r = None if self.ratio is None else round(self.ratio, 3)
        ac, ch = round(self.acute_ewma, 2), round(self.chronic_ewma, 2)
        return {
            "date": self.date.isoformat(),
            "acute_ewma": ac,
            "chronic_ewma": ch,
            "ctl_42d": ch,
            "atl_7d": ac,
            "tsb_42d": round(self.tsb_42d, 2),
            "ratio": r,
            "acwr_42d": r,
            "monotony_7d": self.monotony_7d,
            "weekly_strain": self.weekly_strain,
            "acwr_uncertain": self.acwr_uncertain,
            "zone": self.zone,
            "sufficient": self.sufficient,
            "note": self.note,
        }
