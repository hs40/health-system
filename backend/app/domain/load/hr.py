"""训练负荷域 —— 心率参数、Karvonen 五区与 LTHR 七区（v4.0 扩展）。"""

from __future__ import annotations

from dataclasses import dataclass, field

MAX_HR = 180
REST_HR_BASELINE = 52
HR_METHOD = "karvonen"

ZONE_BANDS: tuple[tuple[float, float], ...] = (
    (0.50, 0.60),
    (0.60, 0.70),
    (0.70, 0.80),
    (0.80, 0.90),
    (0.90, 1.00),
)
ZONE_NAMES: tuple[str, ...] = ("Z1", "Z2", "Z3", "Z4", "Z5")

# [NSCA-Endurance, 第8章] LTHR 七区比例锚点
_LTHR_BANDS: tuple[tuple[str, float, float], ...] = (
    ("LT1_REC", 0.65, 0.77),
    ("LT2_EASY", 0.77, 0.83),
    ("LT3_MOD", 0.83, 0.88),
    ("LT4_TEMPO", 0.88, 0.94),
    ("LT5A_SUB", 0.94, 0.98),
    ("LT5B_VO2", 0.98, 1.04),
    ("LT5C_ANAER", 1.04, 1.15),
)


@dataclass(frozen=True, slots=True)
class ZoneBand:
    name: str
    low_pct: float
    high_pct: float
    low_bpm: int
    high_bpm: int


@dataclass(frozen=True, slots=True)
class HrParams:
    """某日实际生效的心率参数（日报按需求 5.4 展示这组值）。"""

    max_hr: int = MAX_HR
    rest_hr: int = REST_HR_BASELINE
    method: str = HR_METHOD
    zones: tuple[ZoneBand, ...] = field(default_factory=tuple)

    @property
    def hrr(self) -> int:
        return self.max_hr - self.rest_hr

    def to_dict(self) -> dict:
        return {
            "max_hr": self.max_hr,
            "rest_hr": self.rest_hr,
            "method": self.method,
            "hrr": self.hrr,
            "zones": [
                {
                    "name": z.name,
                    "low_pct": z.low_pct,
                    "high_pct": z.high_pct,
                    "low_bpm": z.low_bpm,
                    "high_bpm": z.high_bpm,
                }
                for z in self.zones
            ],
        }


def _round_half_up(value: float) -> int:
    return int(value + 0.5) if value >= 0 else -int(-value + 0.5)


def estimate_max_hr_gellish(age: int) -> int:
    """Gellish 方程 ``207 - 0.7 × age``（无实测最大心率时兜底估算）。"""
    return _round_half_up(207.0 - 0.7 * float(age))


def cold_start_lthr(max_hr: int = MAX_HR, rest_hr: int = REST_HR_BASELINE) -> int:
    """冷启动乳酸阈心率 ``HR_rest + 0.88 × (HR_max - HR_rest)``。"""
    return _round_half_up(rest_hr + 0.88 * max(20, max_hr - rest_hr))


def build_zones(max_hr: int = MAX_HR, rest_hr: int = REST_HR_BASELINE) -> tuple[ZoneBand, ...]:
    """按 Karvonen 生成五区，边界取整且**连续不重叠**。"""
    hrr = max_hr - rest_hr
    pcts = [ZONE_BANDS[0][0]] + [b[1] for b in ZONE_BANDS]
    bounds = [_round_half_up(rest_hr + p * hrr) for p in pcts]
    out: list[ZoneBand] = []
    for i, (low_pct, high_pct) in enumerate(ZONE_BANDS):
        low, high = bounds[i], bounds[i + 1]
        if high < low:
            high = low
        out.append(
            ZoneBand(
                name=ZONE_NAMES[i],
                low_pct=low_pct,
                high_pct=high_pct,
                low_bpm=low,
                high_bpm=high,
            )
        )
    return tuple(out)


def build_lthr_zones(lthr_bpm: int, *, max_hr: int = MAX_HR) -> tuple[ZoneBand, ...]:
    """基于实测/校准 LTHR 生成 7 区心率边界。"""
    out: list[ZoneBand] = []
    for name, lp, hp in _LTHR_BANDS:
        low = _round_half_up(lthr_bpm * lp)
        high = min(max_hr, _round_half_up(lthr_bpm * hp))
        if high < low:
            high = low
        out.append(ZoneBand(name=name, low_pct=lp, high_pct=hp, low_bpm=low, high_bpm=high))
    return tuple(out)


def params(max_hr: int = MAX_HR, rest_hr: int = REST_HR_BASELINE) -> HrParams:
    return HrParams(
        max_hr=max_hr, rest_hr=rest_hr, method=HR_METHOD, zones=build_zones(max_hr, rest_hr)
    )


def hrr_ratio(
    hr: float | None, max_hr: int = MAX_HR, rest_hr: int = REST_HR_BASELINE
) -> float | None:
    if hr is None:
        return None
    span = max_hr - rest_hr
    if span <= 0:
        return None
    return max(0.0, min(1.0, (float(hr) - rest_hr) / span))


def zone_index(hr: float, zones: tuple[ZoneBand, ...]) -> int | None:
    for i, z in enumerate(zones):
        if hr <= z.high_bpm:
            return i if hr >= z.low_bpm else None
    return len(zones) - 1 if hr > zones[-1].high_bpm else None
