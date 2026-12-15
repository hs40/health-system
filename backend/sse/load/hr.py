"""最大心率估算、Karvonen 心率储备（HRR / VO2R）、LTHR 七区与三区极化阈值（纯计算、无 IO）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


def _round_half_up(value: float) -> int:
    return int(value + 0.5) if value >= 0 else -int(-value + 0.5)


def estimate_hr_max(
    age: int,
    *,
    measured_hr_max: int | None = None,
    formula: Literal["tanaka", "gellish", "gulati"] | None = None,
    sex: str = "male",
) -> int:
    """实测 HRmax 优先；缺失时按 Tanaka (208-0.7*age)、Gellish 或 Gulati 估算。"""
    if measured_hr_max is not None and 110 <= int(measured_hr_max) <= 230:
        return int(measured_hr_max)
    a = float(age)
    eff_formula = formula or ("gulati" if str(sex).lower() == "female" else "tanaka")
    if eff_formula == "gulati":
        return _round_half_up(206.0 - 0.88 * a)
    if eff_formula == "gellish":
        return _round_half_up(207.0 - 0.7 * a)
    return _round_half_up(208.0 - 0.7 * a)


def karvonen_target_hr(hr_max: float, hr_rest: float, intensity_pct: float) -> float:
    """Karvonen 目标心率 ``(HRmax - HRrest) * %Intensity + HRrest``。"""
    return (float(hr_max) - float(hr_rest)) * float(intensity_pct) + float(hr_rest)


def karvonen_target_range(
    hr_max: float, hr_rest: float, low_pct: float, high_pct: float
) -> tuple[float, float]:
    return (
        round(karvonen_target_hr(hr_max, hr_rest, low_pct), 1),
        round(karvonen_target_hr(hr_max, hr_rest, high_pct), 1),
    )


def target_vo2_from_vo2r(vo2_max: float, intensity_pct: float) -> float:
    """ACSM %VO2R 目标摄氧量 ``(VO2max - 3.5) * %Intensity + 3.5``。"""
    return (float(vo2_max) - 3.5) * float(intensity_pct) + 3.5


@dataclass(frozen=True, slots=True)
class HrZoneBand:
    name: str
    low_pct: float
    high_pct: float
    low_bpm: int
    high_bpm: int


_KARVONEN_5: tuple[tuple[str, float, float], ...] = (
    ("Z1", 0.50, 0.60),
    ("Z2", 0.60, 0.70),
    ("Z3", 0.70, 0.80),
    ("Z4", 0.80, 0.90),
    ("Z5", 0.90, 1.00),
)

_LTHR_7: tuple[tuple[str, float, float], ...] = (
    ("LT1_REC", 0.65, 0.77),
    ("LT2_EASY", 0.77, 0.83),
    ("LT3_MOD", 0.83, 0.88),
    ("LT4_TEMPO", 0.88, 0.94),
    ("LT5A_SUB", 0.94, 0.98),
    ("LT5B_VO2", 0.98, 1.04),
    ("LT5C_ANAER", 1.04, 1.15),
)


def cold_start_lthr(hr_max: int, hr_rest: int) -> int:
    return _round_half_up(hr_rest + 0.88 * max(20, hr_max - hr_rest))


def karvonen_zones_5(hr_max: int, hr_rest: int) -> tuple[HrZoneBand, ...]:
    hrr = max(1, hr_max - hr_rest)
    return tuple(
        HrZoneBand(
            name=name,
            low_pct=lp,
            high_pct=hp,
            low_bpm=_round_half_up(hr_rest + lp * hrr),
            high_bpm=max(_round_half_up(hr_rest + lp * hrr), _round_half_up(hr_rest + hp * hrr)),
        )
        for name, lp, hp in _KARVONEN_5
    )


def lthr_zones_7(lthr_bpm: int, *, hr_max: int = 220) -> tuple[HrZoneBand, ...]:
    return tuple(
        HrZoneBand(
            name=name,
            low_pct=lp,
            high_pct=hp,
            low_bpm=(lo := min(hr_max, _round_half_up(lthr_bpm * lp))),
            high_bpm=max(lo, min(hr_max, _round_half_up(lthr_bpm * hp))),
        )
        for name, lp, hp in _LTHR_7
    )


def polarized_zones_3(lt1_bpm: int, lt2_bpm: int, *, hr_max: int = 220) -> tuple[HrZoneBand, ...]:
    """三区极化模型：Z1 (<LT1)、Z2 (LT1–LT2)、Z3 (>LT2)。"""
    lt1 = int(lt1_bpm)
    lt2 = max(lt1 + 1, int(lt2_bpm))
    return (
        HrZoneBand("Z1_LOW", 0.0, round(lt1 / max(1, hr_max), 3), 0, lt1),
        HrZoneBand(
            "Z2_THRESHOLD",
            round(lt1 / max(1, hr_max), 3),
            round(lt2 / max(1, hr_max), 3),
            lt1,
            lt2,
        ),
        HrZoneBand("Z3_HIGH", round(lt2 / max(1, hr_max), 3), 1.0, lt2, max(lt2, hr_max)),
    )


__all__ = [
    "HrZoneBand",
    "cold_start_lthr",
    "estimate_hr_max",
    "karvonen_target_hr",
    "karvonen_target_range",
    "karvonen_zones_5",
    "lthr_zones_7",
    "polarized_zones_3",
    "target_vo2_from_vo2r",
]
