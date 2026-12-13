"""统一准备度评分引擎（Readiness 0–100，纯计算、无 IO）。

由 ``priority.py``、``risk.py`` 与 ``daily_adjustment.py`` 共用；
仅在可用生理恢复维度 ``available_dims >= 2`` 时参与 P1（<45）/ P2（45–64）触发。
"""

from __future__ import annotations

from typing import Any


def _clamp100(val: float) -> float:
    return max(0.0, min(100.0, val))


def _first_attr(inp: Any, *names: str) -> Any:
    for n in names:
        v = getattr(inp, n, None)
        if v is not None:
            return v
    return None


def compute_readiness_score(inp: Any) -> tuple[int | None, str, int]:
    """基于客观生理维度加权计算 Readiness（0–100），缺项不编造。

    返回 ``(score, grade, available_dims)``：睡眠 35 / HRV 30 / RHR 20 / 电量 15。
    """
    weighted_sum = 0.0
    total_weight = 0.0
    dims = 0

    def _add(weight: float, val: float) -> None:
        nonlocal weighted_sum, total_weight, dims
        weighted_sum += weight * val
        total_weight += weight
        dims += 1

    # 1) 睡眠（权重 35）
    sleep_parts: list[float] = []
    if (sh := getattr(inp, "sleep_hours", None)) is not None:
        sleep_parts.append(_clamp100((float(sh) - 3.0) / 4.5 * 100.0))
    if (sc := getattr(inp, "sleep_score", None)) is not None:
        sleep_parts.append(float(max(0, min(100, int(sc)))))
    if sleep_parts:
        _add(35.0, sum(sleep_parts) / len(sleep_parts))

    # 2) HRV（权重 30）
    hrv_avg = getattr(inp, "hrv_last_night_avg", None)
    hrv_base = _first_attr(inp, "hrv_baseline_mean", "hrv_baseline")
    hrv_std = getattr(inp, "hrv_baseline_std", None)
    hrv_status = getattr(inp, "hrv_status", None)
    hrv_val: float | None = None
    if hrv_avg is not None and getattr(inp, "hrv_baseline_mature", True) and hrv_base:
        z = (float(hrv_avg) - float(hrv_base)) / max(float(hrv_std or 5.0), 3.0)
        hrv_val = _clamp100(85.0 + z * 14.0)
    elif hrv_status and str(hrv_status).upper() != "NONE":
        st = str(hrv_status).upper()
        hrv_val = 85.0 if st == "BALANCED" else (60.0 if st in ("UNBALANCED", "HIGH") else 45.0)
    if hrv_val is not None:
        _add(30.0, hrv_val)

    # 3) 静息心率偏离（权重 20）
    rhr_today = _first_attr(inp, "resting_heart_rate", "rhr_today")
    rhr_base = _first_attr(inp, "rhr_baseline_mean", "rhr_baseline")
    if rhr_today is not None and getattr(inp, "rhr_baseline_mature", True) and rhr_base is not None:
        _add(20.0, _clamp100(86.0 - (float(rhr_today) - float(rhr_base)) * 6.0))

    # 4) 晨起身体电量（权重 15）
    if (bat := getattr(inp, "body_battery_morning", None)) is not None:
        _add(15.0, float(max(0, min(100, int(bat)))))

    if total_weight <= 0:
        return None, "unknown", 0
    score = int(round(weighted_sum / total_weight))
    grade = (
        "excellent" if score >= 80
        else ("good" if score >= 65 else ("fair" if score >= 45 else "poor"))
    )
    return score, grade, dims
