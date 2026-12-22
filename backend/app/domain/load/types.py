"""训练负荷域类型定义：双轨原始负荷、标准化分值、日负荷与 7:28 ACWR / 42:7 CTL-ATL-TSB。"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from sse.acwr import classify_acwr_zone_5

TIER_COUNTED = "counted"
TIER_RECORD_ONLY = "record_only"
TIER_EXCLUDED = "excluded"

VS_VERIFIED = "verified"
VS_INSUFFICIENT = "insufficient"
VS_UNREGISTERED = "unregistered"


@dataclass(frozen=True, slots=True)
class RawLoad:
    """单次活动原始负荷（量纲随类型不同：``hrss`` 或 ``kg``）。"""

    activity_id: str
    sport: str
    value: float
    unit: str            # "hrss" | "kg"
    formula: str         # "running_trimp_sec_v3" | "strength_volume_load_v3"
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
    """单次活动标准化分值（参考负荷比值法或个体标定换算）。"""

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
        if not self.computed or self.score <= 0:
            return 0
        return max(1, int(self.score + 0.5))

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
    """某日双轨负荷汇总：有氧 TRIMP/HRSS/rTSS + 力量 Volume Load/硬组数/8模式 + 实测环境。"""

    date: dt.date
    by_sport: dict[str, float]
    total: float
    contributions: tuple[StandardScore, ...] = ()
    not_computable: tuple[StandardScore, ...] = ()
    load_model_version: str = "3.0.0"
    hrss_load: float | None = None
    aerobic_trimp: float | None = None
    aerobic_hrss: float | None = None
    aerobic_rtss: float | None = None
    strength_volume_load_kg: float | None = None
    strength_effective_sets: float | None = None
    strength_pattern_sets: dict[str, float] = field(default_factory=dict)
    combined_calibrated_load: float | None = None
    activity_temp_c: float | None = None
    activity_humidity_pct: float | None = None
    activity_wind_mps: float | None = None
    activity_altitude_m: float | None = None
    activity_wbgt_c: float | None = None
    activity_temp_source: str | None = None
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
            "aerobic_trimp": self.aerobic_trimp,
            "aerobic_hrss": self.aerobic_hrss,
            "aerobic_rtss": self.aerobic_rtss,
            "strength_volume_load_kg": self.strength_volume_load_kg,
            "strength_effective_sets": self.strength_effective_sets,
            "strength_pattern_sets": self.strength_pattern_sets,
            "combined_calibrated_load": self.combined_calibrated_load,
            "activity_temp_c": self.activity_temp_c,
            "activity_humidity_pct": self.activity_humidity_pct,
            "activity_wind_mps": self.activity_wind_mps,
            "activity_altitude_m": self.activity_altitude_m,
            "activity_wbgt_c": self.activity_wbgt_c,
            "activity_temp_source": self.activity_temp_source,
            "effective_hard_sets": self.effective_hard_sets,
            "aerobic_efficiency": self.aerobic_efficiency,
            "decoupling_pct": self.decoupling_pct,
        }


@dataclass(frozen=True, slots=True)
class AcwrState:
    """7:28 EWMA ACWR（5 档）与 42:7 CTL-ATL-TSB 状态。"""

    date: dt.date
    acute_ewma: float
    chronic_ewma: float
    ratio: float | None
    tsb_42d: float = 0.0
    monotony_7d: float | None = None
    weekly_strain: float | None = None
    cv_pct: float | None = None
    acwr_uncertain: bool = False
    sufficient: bool = True
    note: str = ""
    chronic_28d_ewma: float = 0.0

    @property
    def zone(self) -> str:
        return classify_acwr_zone_5(self.ratio).value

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
            "cv_pct": self.cv_pct,
            "acwr_uncertain": self.acwr_uncertain,
            "zone": self.zone,
            "sufficient": self.sufficient,
            "note": self.note,
        }
