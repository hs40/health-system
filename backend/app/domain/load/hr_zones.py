"""逐秒心率 → Karvonen 五区时长与 80/20 极化合规统计（v4.0 扩展）。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from app.domain.load import hr as hr_mod


@dataclass(frozen=True, slots=True)
class ZoneSeconds:
    name: str
    low_bpm: int
    high_bpm: int
    seconds: int


@dataclass(frozen=True, slots=True)
class HrZoneStats:
    """一次活动的五区时长统计与 80/20 极化分布。"""

    zones: tuple[ZoneSeconds, ...]
    counted_seconds: int
    below_zone_seconds: int
    missing_seconds: int
    low_pct: float = 0.0
    tempo_pct: float = 0.0
    high_pct: float = 0.0
    polarized_ok: bool = True

    def to_dict(self) -> dict:
        return {
            "zones": [
                {
                    "name": z.name,
                    "low_bpm": z.low_bpm,
                    "high_bpm": z.high_bpm,
                    "seconds": z.seconds,
                }
                for z in self.zones
            ],
            "counted_seconds": self.counted_seconds,
            "below_zone_seconds": self.below_zone_seconds,
            "missing_seconds": self.missing_seconds,
            "low_pct": self.low_pct,
            "tempo_pct": self.tempo_pct,
            "high_pct": self.high_pct,
            "polarized_ok": self.polarized_ok,
            "method": hr_mod.HR_METHOD,
            "max_hr": hr_mod.MAX_HR,
            "rest_hr": hr_mod.REST_HR_BASELINE,
        }


def summarize(
    hrs: Sequence[int | None],
    *,
    max_hr: int = hr_mod.MAX_HR,
    rest_hr: int = hr_mod.REST_HR_BASELINE,
) -> HrZoneStats:
    """逐秒心率序列 → 五区时长及低/灰/高强度占比；1 条记录 = 1 秒。"""
    bands = hr_mod.build_zones(max_hr, rest_hr)
    seconds = [0] * len(bands)
    counted = below = missing = 0
    for value in hrs:
        if value is None:
            missing += 1
            continue
        idx = hr_mod.zone_index(float(value), bands)
        if idx is None:
            below += 1
            continue
        seconds[idx] += 1
        counted += 1

    total_active = counted + below
    if total_active > 0:
        low_s = below + seconds[0] + seconds[1]
        tempo_s = seconds[2]
        high_s = seconds[3] + seconds[4]
        low_pct = round(low_s / total_active, 4)
        tempo_pct = round(tempo_s / total_active, 4)
        high_pct = round(high_s / total_active, 4)
        polarized_ok = low_pct >= 0.80 and high_pct <= 0.15
    else:
        low_pct = tempo_pct = high_pct = 0.0
        polarized_ok = True

    return HrZoneStats(
        zones=tuple(
            ZoneSeconds(name=b.name, low_bpm=b.low_bpm, high_bpm=b.high_bpm, seconds=seconds[i])
            for i, b in enumerate(bands)
        ),
        counted_seconds=counted,
        below_zone_seconds=below,
        missing_seconds=missing,
        low_pct=low_pct,
        tempo_pct=tempo_pct,
        high_pct=high_pct,
        polarized_ok=polarized_ok,
    )
