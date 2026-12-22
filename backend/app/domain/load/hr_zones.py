"""逐秒心率 → Karvonen 五区时长与 80/20 极化合规统计。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass

from app.domain.load import hr as hr_mod


@dataclass(frozen=True, slots=True)
class ZoneSeconds:
    name: str
    low_bpm: int
    high_bpm: int
    seconds: int


@dataclass(frozen=True, slots=True)
class HrZoneStats:
    zones: tuple[ZoneSeconds, ...]
    counted_seconds: int
    below_zone_seconds: int
    missing_seconds: int
    low_pct: float = 0.0
    tempo_pct: float = 0.0
    high_pct: float = 0.0
    polarized_ok: bool = True
    max_hr: int = hr_mod.MAX_HR
    rest_hr: int = hr_mod.REST_HR_BASELINE

    def to_dict(self) -> dict:
        return {
            "zones": [asdict(z) for z in self.zones],
            "counted_seconds": self.counted_seconds,
            "below_zone_seconds": self.below_zone_seconds,
            "missing_seconds": self.missing_seconds,
            "low_pct": self.low_pct,
            "tempo_pct": self.tempo_pct,
            "high_pct": self.high_pct,
            "polarized_ok": self.polarized_ok,
            "method": hr_mod.HR_METHOD,
            "max_hr": self.max_hr,
            "rest_hr": self.rest_hr,
        }


def summarize(
    hrs: Sequence[int | None],
    *,
    max_hr: int = hr_mod.MAX_HR,
    rest_hr: int = hr_mod.REST_HR_BASELINE,
) -> HrZoneStats:
    """逐秒心率序列 → 五区时长及低/灰/高强度占比（1 条记录 = 1 秒）。"""
    bands = hr_mod.build_zones(max_hr, rest_hr)
    seconds = [0] * len(bands)
    counted = below = missing = 0
    for value in hrs:
        if value is None:
            missing += 1
        elif (idx := hr_mod.zone_index(float(value), bands)) is None:
            below += 1
        else:
            seconds[idx] += 1
            counted += 1

    total_active = counted + below
    if total_active > 0:
        low_pct = round((below + seconds[0] + seconds[1]) / total_active, 4)
        tempo_pct = round(seconds[2] / total_active, 4)
        high_pct = round((seconds[3] + seconds[4]) / total_active, 4)
        polarized_ok = low_pct >= 0.80 and high_pct <= 0.15
    else:
        low_pct = tempo_pct = high_pct = 0.0
        polarized_ok = True

    return HrZoneStats(
        zones=tuple(
            ZoneSeconds(b.name, b.low_bpm, b.high_bpm, seconds[i]) for i, b in enumerate(bands)
        ),
        counted_seconds=counted,
        below_zone_seconds=below,
        missing_seconds=missing,
        low_pct=low_pct,
        tempo_pct=tempo_pct,
        high_pct=high_pct,
        polarized_ok=polarized_ok,
        max_hr=max_hr,
        rest_hr=rest_hr,
    )
