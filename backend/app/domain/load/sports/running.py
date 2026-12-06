"""训练负荷域 —— 有氧类原始负荷（v4.0：逐秒 TRIMP -> HRSS 60min@LTHR=100 标尺 + 可选 rTSS）。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from app.domain.load import hr as hr_mod
from app.domain.load.running_metrics import minetti_ngp_factor, parse_record_points
from app.domain.load.types import RawLoad

FORMULA = "running_trimp_sec_v2"
UNIT = "hrss"
SPORTS: frozenset[str] = frozenset(
    {"running", "lap_swimming", "hiit", "indoor_cardio", "hiking"}
)

_COEF = 0.64
_EXP_MALE = 1.92
_EXP_FEMALE = 1.67


def _k_sex(sex: str = "male") -> float:
    return _EXP_FEMALE if str(sex or "").lower() == "female" else _EXP_MALE


def trimp(minutes: float, ratio: float, *, sex: str = "male") -> float:
    """Banister TRIMP（支持性别系数 1.92/1.67）。"""
    return float(minutes) * ratio * _COEF * math.exp(_k_sex(sex) * ratio)


def hrss_from_trimp(
    trimp_val: float,
    *,
    max_hr: int = hr_mod.MAX_HR,
    rest_hr: int = hr_mod.REST_HR_BASELINE,
    lthr_bpm: int | None = None,
    sex: str = "male",
) -> float:
    """把任意 Banister TRIMP 换算为个体 ``60 min @ LTHR = 100`` 物理锚定 HRSS。"""
    eff_lthr = (
        int(lthr_bpm)
        if (lthr_bpm is not None and lthr_bpm > rest_hr + 10)
        else hr_mod.cold_start_lthr(max_hr, rest_hr)
    )
    r_lt = max(0.3, min(1.0, (eff_lthr - rest_hr) / max(1, max_hr - rest_hr)))
    trimp_60_lthr = max(1.0, trimp(60.0, r_lt, sex=sex))
    return round(100.0 * float(trimp_val) / trimp_60_lthr, 3)


def compute_second_trimp(
    records: Sequence[dict[str, Any]] | None,
    *,
    max_hr: int = hr_mod.MAX_HR,
    rest_hr: int = hr_mod.REST_HR_BASELINE,
    sex: str = "male",
) -> tuple[float, float, float] | None:
    """逐秒精算 Banister TRIMP，返回 ``(trimp_sec, valid_sec, coverage_ratio)``。"""
    pts = parse_record_points(records)
    if len(pts) < 10:
        return None
    span_hr = max_hr - rest_hr
    if span_hr <= 0:
        return None

    k_sex = _k_sex(sex)
    total_trimp = 0.0
    valid_sec = 0.0
    total_elapsed = max(1.0, float(int(pts[-1]["t"] or 0) - int(pts[0]["t"] or 0)))

    for i in range(1, len(pts)):
        dt_sec = float(int(pts[i]["t"] or 0) - int(pts[i - 1]["t"] or 0))
        if not (1.0 <= dt_sec <= 10.0):
            continue
        hr = pts[i]["hr"]
        if hr is None or hr <= 40:
            continue
        r = max(0.0, min(1.05, (float(hr) - rest_hr) / span_hr))
        total_trimp += (dt_sec / 60.0) * r * _COEF * math.exp(k_sex * r)
        valid_sec += dt_sec

    coverage = valid_sec / total_elapsed if total_elapsed > 0 else 0.0
    if valid_sec <= 0 or coverage < 0.80:
        return None
    return total_trimp, valid_sec, coverage


def _compute_rtss(
    records: Sequence[dict[str, Any]] | None,
    *,
    lt_pace_sec_per_km: float | None,
) -> float | None:
    """当拥有室外有效速度序列与校准阈配速时，计算 30s 滚动四次方坡度校正 rTSS。"""
    if not records or lt_pace_sec_per_km is None or lt_pace_sec_per_km <= 0:
        return None
    v_lt = 1000.0 / float(lt_pace_sec_per_km)  # m/s
    pts = parse_record_points(records)
    ngp_speeds: list[tuple[float, float]] = []
    for idx in range(1, len(pts)):
        dt_sec = float(int(pts[idx]["t"] or 0) - int(pts[idx - 1]["t"] or 0))
        sp = pts[idx]["speed"]
        if not (1.0 <= dt_sec <= 10.0) or sp is None or sp <= 0.8:
            continue
        ngp = float(sp)
        if idx >= 10 and pts[idx]["altitude"] is not None and pts[idx]["distance"] is not None:
            prev_p = pts[idx - 10]
            if prev_p["altitude"] is not None and prev_p["distance"] is not None:
                dd = float(pts[idx]["distance"]) - float(prev_p["distance"])
                if dd >= 5.0:
                    grade = (
                        float(pts[idx]["altitude"]) - float(prev_p["altitude"])
                    ) / dd
                    ngp *= minetti_ngp_factor(grade)
        ngp_speeds.append((dt_sec, ngp))

    if len(ngp_speeds) < 60:
        return None
    # 30 点平滑近似 30s 滚动窗口
    rolling: list[tuple[float, float]] = []
    win: list[float] = []
    for dt_s, v in ngp_speeds:
        win.append(v)
        if len(win) > 30:
            win.pop(0)
        rolling.append((dt_s, (sum(win) / len(win)) / v_lt))
    total_t = sum(dt_s for dt_s, _ in rolling)
    if total_t <= 0:
        return None
    if_np = (sum(dt_s * (r**4) for dt_s, r in rolling) / total_t) ** 0.25
    return round(100.0 * (total_t / 3600.0) * (if_np**2), 2)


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
    """统一算得逐秒/分圈/整次 TRIMP 与个体 ``60 min @ LTHR = 100`` 物理锚定 HRSS。"""
    eff_lthr = (
        int(lthr_bpm)
        if (lthr_bpm is not None and lthr_bpm > rest_hr + 10)
        else hr_mod.cold_start_lthr(max_hr, rest_hr)
    )

    sec_res = compute_second_trimp(records, max_hr=max_hr, rest_hr=rest_hr, sex=sex)
    trimp_val: float | None = None
    data_quality = "missing"
    effective_dur = float(duration_sec or 0.0)
    extra: dict[str, Any] = {}

    if sec_res is not None:
        trimp_val, valid_sec, cov = sec_res
        data_quality = "per_second"
        effective_dur = valid_sec
        extra["coverage_ratio"] = round(cov, 3)
    else:
        seg = _lap_trimp(laps, max_hr=max_hr, rest_hr=rest_hr, sex=sex)
        if seg is not None:
            trimp_val, ratios, mins = seg
            data_quality = "fallback_lap"
            effective_dur = mins * 60.0
            extra.update({"segments": len(ratios), "segment_hrr": ratios, "segmented": True})
        elif effective_dur > 0:
            ratio = hr_mod.hrr_ratio(avg_hr, max_hr, rest_hr)
            if ratio is not None:
                trimp_val = trimp(effective_dur / 60.0, ratio, sex=sex)
                data_quality = "fallback_summary"
                extra["hrr_ratio"] = round(ratio, 4)

    if trimp_val is None:
        return {
            "hrss": None,
            "trimp_sec": None,
            "rtss": None,
            "data_quality": "missing",
            "lthr_bpm": eff_lthr,
            "duration_sec": round(effective_dur, 1),
            **extra,
        }

    hrss = hrss_from_trimp(
        trimp_val,
        max_hr=max_hr,
        rest_hr=rest_hr,
        lthr_bpm=eff_lthr,
        sex=sex,
    )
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
        "lthr_bpm": eff_lthr,
        "duration_sec": round(effective_dur, 1),
        **extra,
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
    }
    for k in ("coverage_ratio", "segments", "segment_hrr", "segmented", "hrr_ratio"):
        if k in res:
            inputs[k] = res[k]

    if res["hrss"] is None:
        inputs["not_computable"] = (
            "缺少有效时长（duration）" if dur_sec <= 0 else "缺少平均心率（averageHR）"
        )
        return RawLoad(activity_id, type_key, 0.0, UNIT, FORMULA, inputs)

    return RawLoad(activity_id, type_key, float(res["hrss"]), UNIT, FORMULA, inputs)


def _lap_trimp(
    laps: list[dict[str, Any]] | None,
    *,
    max_hr: int,
    rest_hr: int,
    sex: str = "male",
) -> tuple[float, list[float], float] | None:
    if not laps or len(laps) < 2:
        return None
    total = 0.0
    minutes = 0.0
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
