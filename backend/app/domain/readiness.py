"""统一准备度评分引擎（Readiness 0–100，纯计算、无 IO）。

由 ``priority.py``、``risk.py`` 与 ``daily_adjustment.py`` 共用，
彻底消除此前仅展示不参与决策的断层。
仅在可用生理恢复维度 ``available_dims >= 2`` 时参与 P1（<45）/ P2（45–64）硬触发，防止单缺项误杀。
"""

from __future__ import annotations

from typing import Any


def compute_readiness_score(inp: Any) -> tuple[int | None, str, int]:
    """基于客观生理维度加权计算 Readiness（0–100），缺项不编造。

    返回 ``(score, grade, available_dims)``：
    - 睡眠（时长 + 评分，权重 35）
    - HRV（状态 + 28 天 Z-score，权重 30）
    - 静息心率偏离（权重 20）
    - 晨起身体电量（权重 15）
    """
    weighted_sum = 0.0
    total_weight = 0.0
    dims = 0

    # 1) 睡眠（权重 35：时长+评分）
    sleep_parts: list[float] = []
    sleep_hours = getattr(inp, "sleep_hours", None)
    sleep_score = getattr(inp, "sleep_score", None)
    if sleep_hours is not None:
        sleep_parts.append(max(0.0, min(100.0, (float(sleep_hours) - 3.0) / 4.5 * 100.0)))
    if sleep_score is not None:
        sleep_parts.append(float(max(0, min(100, int(sleep_score)))))
    if sleep_parts:
        weighted_sum += 35.0 * (sum(sleep_parts) / len(sleep_parts))
        total_weight += 35.0
        dims += 1

    # 2) HRV（权重 30：状态 + 个人 28 天 Z-score）
    hrv_avg = getattr(inp, "hrv_last_night_avg", None)
    hrv_base = getattr(inp, "hrv_baseline_mean", None)
    if hrv_base is None:
        hrv_base = getattr(inp, "hrv_baseline", None)
    hrv_std = getattr(inp, "hrv_baseline_std", None)
    hrv_mature = getattr(inp, "hrv_baseline_mature", True)
    hrv_status = getattr(inp, "hrv_status", None)

    hrv_val: float | None = None
    if hrv_avg is not None and hrv_mature and hrv_base:
        std = max(float(hrv_std or 5.0), 3.0)
        z = (float(hrv_avg) - float(hrv_base)) / std
        hrv_val = max(0.0, min(100.0, 85.0 + z * 14.0))
    elif hrv_status and str(hrv_status).upper() != "NONE":
        st = str(hrv_status).upper()
        hrv_val = 85.0 if st == "BALANCED" else (60.0 if st in ("UNBALANCED", "HIGH") else 45.0)
    if hrv_val is not None:
        weighted_sum += 30.0 * hrv_val
        total_weight += 30.0
        dims += 1

    # 3) 静息心率偏离（权重 20）
    rhr_today = getattr(inp, "resting_heart_rate", None)
    if rhr_today is None:
        rhr_today = getattr(inp, "rhr_today", None)
    rhr_base = getattr(inp, "rhr_baseline_mean", None)
    if rhr_base is None:
        rhr_base = getattr(inp, "rhr_baseline", None)
    rhr_mature = getattr(inp, "rhr_baseline_mature", True)
    if rhr_today is not None and rhr_mature and rhr_base is not None:
        delta = float(rhr_today) - float(rhr_base)
        rhr_score = max(0.0, min(100.0, 86.0 - delta * 6.0))
        weighted_sum += 20.0 * rhr_score
        total_weight += 20.0
        dims += 1

    # 4) 晨起身体电量（权重 15）
    battery = getattr(inp, "body_battery_morning", None)
    if battery is not None:
        weighted_sum += 15.0 * float(max(0, min(100, int(battery))))
        total_weight += 15.0
        dims += 1

    if total_weight <= 0:
        return None, "unknown", 0
    score = int(round(weighted_sum / total_weight))
    if score >= 80:
        grade = "excellent"
    elif score >= 65:
        grade = "good"
    elif score >= 45:
        grade = "fair"
    else:
        grade = "poor"
    return score, grade, dims
