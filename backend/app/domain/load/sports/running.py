"""训练负荷域 —— 有氧类原始负荷（委托 sse.load.aerobic：Banister TRIMP -> HRSS + rTSS）。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.domain.load import hr as hr_mod
from app.domain.load.running_metrics import ngp_speed_at, parse_record_points
from app.domain.load.types import RawLoad
from sse.load import aerobic as sse_aerobic

FORMULA = "running_trimp_sec_v3"
UNIT = "hrss"
SPORTS: frozenset[str] = frozenset({"running", "lap_swimming", "hiit", "indoor_cardio", "hiking"})
HOST_TRIMP_SCALE_MODE = "morton_1990"

_EXTRA_KEYS = ("coverage_ratio", "segments", "segment_hrr", "segmented", "hrr_ratio")


def _eff_lthr(lthr_bpm: int | None, max_hr: int, rest_hr: int) -> int:
    if lthr_bpm is not None and lthr_bpm > rest_hr + 10:
        return int(lthr_bpm)
    return hr_mod.cold_start_lthr(max_hr, rest_hr)


def trimp(minutes: float, ratio: float, *, sex: str = "male") -> float:
    """Banister TRIMP（宿主纵向时序全局锁定 ``morton_1990`` 标度）。"""
    if minutes <= 0:
        return 0.0
    # 由 ratio 反推等价 avg_hr 调用 sse_aerobic 统一公式
    fake_hr = 100.0 + ratio * 100.0
    return sse_aerobic.banister_trimp_avg(
        minutes, fake_hr, 200.0, 100.0, sex=sex, trimp_scale_mode=HOST_TRIMP_SCALE_MODE
    )


def hrss_from_trimp(
    trimp_val: float,
    *,
    max_hr: int = hr_mod.MAX_HR,
    rest_hr: int = hr_mod.REST_HR_BASELINE,
    lthr_bpm: int | None = None,
    sex: str = "male",
) -> float:
    """把 Banister TRIMP 换算为个体 ``60 min @ LTHR = 100`` 锚定 HRSS。"""
    return sse_aerobic.hrss_from_trimp(
        trimp_val,
        hr_max=max_hr,
        hr_rest=rest_hr,
        lthr_bpm=lthr_bpm,
        sex=sex,
        trimp_scale_mode=HOST_TRIMP_SCALE_MODE,
    )


def compute_second_trimp(
    records: Sequence[dict[str, Any]] | None,
    *,
    max_hr: int = hr_mod.MAX_HR,
    rest_hr: int = hr_mod.REST_HR_BASELINE,
    sex: str = "male",
) -> tuple[float, float, float] | None:
    """逐秒精算 Banister TRIMP，返回 ``(trimp_sec, valid_sec, coverage_ratio)``。"""
    pts = parse_record_points(records)
    span_hr = max_hr - rest_hr
    if len(pts) < 10 or span_hr <= 0:
        return None

    samples = [
        (float(int(p["t"] or 0)), float(p["hr"]))
        for p in pts
        if p["hr"] is not None and int(p["hr"]) > 40
    ]
    total_trimp, valid_sec = sse_aerobic.banister_trimp_1s(
        samples,
        max_hr,
        rest_hr,
        sex=sex,
        trimp_scale_mode=HOST_TRIMP_SCALE_MODE,
    )
    total_elapsed = max(1.0, float(int(pts[-1]["t"] or 0) - int(pts[0]["t"] or 0)))
    coverage = valid_sec / total_elapsed if total_elapsed > 0 else 0.0
    return (total_trimp, valid_sec, coverage) if (valid_sec > 0 and coverage >= 0.80) else None


def _compute_rtss(
    records: Sequence[dict[str, Any]] | None, *, lt_pace_sec_per_km: float | None
) -> float | None:
    """30s 滚动四次方坡度校正 rTSS（委托 ``sse.load.aerobic.minetti_ngp_rtss``）。"""
    if not records or lt_pace_sec_per_km is None or lt_pace_sec_per_km <= 0:
        return None
    pts = parse_record_points(records)
    ngp_speeds: list[tuple[float, float]] = []
    for idx in range(1, len(pts)):
        dt_sec = float(int(pts[idx]["t"] or 0) - int(pts[idx - 1]["t"] or 0))
        sp = pts[idx]["speed"]
        if not (1.0 <= dt_sec <= 10.0) or sp is None or sp <= 0.8:
            continue
        ngp_speeds.append((dt_sec, ngp_speed_at(pts, idx, float(sp))))
    return sse_aerobic.minetti_ngp_rtss(ngp_speeds, lt_pace_sec_per_km)


def compute_hrss_rtss(
    records: Sequence[dict[str, Any]] | None,
    *,
    max_hr: int = hr_mod.MAX_HR,
    rest_hr: int = hr_mod.REST_HR_BASELINE,
    lthr_bpm: int | None = None,
    lt_pace_sec_per_km: float | None = None,
    sex: str = "male",
    sport: str = "running",
    duration_sec: float = 0.0,
    avg_hr: float | None = None,
    laps: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """按逐秒 → 分圈 → 整次三级降级计算 TRIMP 与个体 HRSS（及跑步 rTSS）。"""
    eff_lthr = _eff_lthr(lthr_bpm, max_hr, rest_hr)
    trimp_val: float | None = None
    data_quality = "missing"
    effective_dur = float(duration_sec or 0.0)
    extra: dict[str, Any] = {}

    if (sec_res := compute_second_trimp(records, max_hr=max_hr, rest_hr=rest_hr, sex=sex)):
        trimp_val, effective_dur, cov = sec_res
        data_quality = "per_second"
        extra["coverage_ratio"] = round(cov, 3)
    elif (seg := _lap_trimp(laps, max_hr=max_hr, rest_hr=rest_hr, sex=sex)):
        trimp_val, ratios, mins = seg
        data_quality = "fallback_lap"
        effective_dur = mins * 60.0
        extra.update({"segments": len(ratios), "segment_hrr": ratios, "segmented": True})
    elif effective_dur > 0 and (ratio := hr_mod.hrr_ratio(avg_hr, max_hr, rest_hr)) is not None:
        trimp_val = trimp(effective_dur / 60.0, ratio, sex=sex)
        data_quality = "fallback_summary"
        extra["hrr_ratio"] = round(ratio, 4)

    base: dict[str, Any] = {
        "lthr_bpm": eff_lthr,
        "duration_sec": round(effective_dur, 1),
        **extra,
    }
    if trimp_val is None:
        return {"hrss": None, "trimp_sec": None, "rtss": None, "data_quality": "missing", **base}

    hrss = hrss_from_trimp(trimp_val, max_hr=max_hr, rest_hr=rest_hr, lthr_bpm=eff_lthr, sex=sex)
    rtss = (
        _compute_rtss(records, lt_pace_sec_per_km=lt_pace_sec_per_km)
        if sport == "running"
        else None
    )
    return {
        "hrss": hrss,
        "trimp_sec": round(trimp_val, 3),
        "rtss": rtss,
        "data_quality": data_quality,
        **base,
    }


def compute(
    activity: dict[str, Any],
    *,
    max_hr: int = hr_mod.MAX_HR,
    rest_hr: int = hr_mod.REST_HR_BASELINE,
    laps: list[dict[str, Any]] | None = None,
    records: Sequence[dict[str, Any]] | None = None,
    lthr_bpm: int | None = None,
    lt_pace_sec_per_km: float | None = None,
    sex: str = "male",
) -> RawLoad:
    """由活动 payload + 逐秒记录/FIT 圈计算有氧 HRSS（60 min @ LTHR = 100）。"""
    activity_id = str(activity.get("activityId") or "")
    type_key = str((activity.get("activityType") or {}).get("typeKey") or "other")
    dur_sec = float(activity.get("durationSeconds") or activity.get("duration") or 0.0)
    avg_hr = activity.get("averageHR")

    res = compute_hrss_rtss(
        records,
        max_hr=max_hr,
        rest_hr=rest_hr,
        lthr_bpm=lthr_bpm,
        lt_pace_sec_per_km=lt_pace_sec_per_km,
        sex=sex,
        sport=type_key,
        duration_sec=dur_sec,
        avg_hr=avg_hr,
        laps=laps,
    )
    inputs: dict[str, Any] = {
        "duration_sec": res["duration_sec"],
        "average_hr": avg_hr,
        "max_hr": max_hr,
        "rest_hr": rest_hr,
        "lthr_bpm": res["lthr_bpm"],
        "trimp_sec": res["trimp_sec"],
        "hrss": res["hrss"],
        "rtss": res["rtss"],
        "data_quality": res["data_quality"],
        **{k: res[k] for k in _EXTRA_KEYS if k in res},
    }
    if res["hrss"] is None:
        inputs["not_computable"] = (
            "缺少有效时长（duration）" if dur_sec <= 0 else "缺少平均心率（averageHR）"
        )
        return RawLoad(activity_id, type_key, 0.0, UNIT, FORMULA, inputs)
    return RawLoad(activity_id, type_key, float(res["hrss"]), UNIT, FORMULA, inputs)


def _lap_trimp(
    laps: list[dict[str, Any]] | None, *, max_hr: int, rest_hr: int, sex: str = "male"
) -> tuple[float, list[float], float] | None:
    if not laps or len(laps) < 2:
        return None
    total = minutes = 0.0
    ratios: list[float] = []
    for lap in laps:
        raw_sec = lap.get("total_timer_time") or lap.get("total_elapsed_time") or 0
        try:
            sec = float(raw_sec)
        except (TypeError, ValueError):
            return None
        ratio = hr_mod.hrr_ratio(lap.get("avg_heart_rate"), max_hr, rest_hr)
        if sec <= 0 or ratio is None:
            return None
        total += trimp(sec / 60.0, ratio, sex=sex)
        minutes += sec / 60.0
        ratios.append(round(ratio, 4))
    return total, ratios, minutes
