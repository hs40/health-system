"""室外跑步逐秒动力学与有氧能力指标引擎（纯计算、无 IO）。

严格模态隔离红线（蓝图 §4.5 / §5）：
- 本模块**仅消费室外有效 ``running`` 活动逐秒序列**；
- ``indoor_cardio`` / ``hiit`` / ``strength_training`` 等室内/非跑步类型调用本模块
  一律返回 ``None``，严禁把无速度或 GPS 漂移数据混入跑力（EF/解耦/1mi VO2max）曲线！
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from typing import Any


def parse_record_points(
    records: Sequence[dict[str, Any]] | None,
) -> list[dict[str, float | int | None]]:
    """把 ``GarminActivityRecordRow`` 字典或原始 FIT ``record`` 归一为统一逐秒点列表。"""
    if not records:
        return []
    out: list[dict[str, float | int | None]] = []
    for idx, r in enumerate(records):
        if not isinstance(r, dict):
            continue
        t_val = r.get("t")
        if t_val is None:
            ts = r.get("timestamp")
            if isinstance(ts, (int, float)):
                t_val = int(ts)
            elif isinstance(ts, str) and ts:
                try:
                    t_val = int(dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp())
                except ValueError:
                    t_val = idx
            else:
                t_val = idx
        hr_raw = r.get("hr") if r.get("hr") is not None else r.get("heart_rate")
        hr = (
            int(hr_raw)
            if isinstance(hr_raw, (int, float)) and not isinstance(hr_raw, bool)
            else None
        )
        sp = r.get("speed") if r.get("speed") is not None else r.get("enhanced_speed")
        alt = r.get("altitude") if r.get("altitude") is not None else r.get("enhanced_altitude")
        cad = r.get("cadence")
        frac = r.get("fractional_cadence")
        if isinstance(cad, (int, float)) and isinstance(frac, (int, float)):
            cad = float(cad) + float(frac)
        dist = r.get("distance")
        out.append(
            {
                "t": int(t_val),
                "hr": hr,
                "speed": float(sp)
                if isinstance(sp, (int, float)) and not isinstance(sp, bool)
                else None,
                "altitude": float(alt)
                if isinstance(alt, (int, float)) and not isinstance(alt, bool)
                else None,
                "cadence": float(cad)
                if isinstance(cad, (int, float)) and not isinstance(cad, bool)
                else None,
                "distance": float(dist)
                if isinstance(dist, (int, float)) and not isinstance(dist, bool)
                else None,
            }
        )
    return out


def minetti_ngp_factor(grade: float) -> float:
    """简化 Minetti (2002) 坡度跑步代谢代价因子（平路=1.0，限幅防异常海拔尖刺）。"""
    g = max(-0.25, min(0.25, float(grade)))
    # Cr(i) = 155.4 i^5 - 30.4 i^4 - 43.3 i^3 + 46.3 i^2 + 19.5 i + 3.6；平路 Cr(0)=3.6
    cr = 155.4 * g**5 - 30.4 * g**4 - 43.3 * g**3 + 46.3 * g**2 + 19.5 * g + 3.6
    return max(0.55, min(2.20, cr / 3.6))


def _submax_1mi_vo2max(
    points: list[dict[str, float | int | None]],
    *,
    body_weight_kg: float | None,
    sex: str,
) -> float | None:
    """George (1993b) 次极量 1 英里（1609m）平跑段 eVO2max 估算。"""
    if body_weight_kg is None or body_weight_kg <= 0:
        return None
    pts = [
        p
        for p in points
        if p["distance"] is not None and p["hr"] is not None and (p["hr"] or 0) > 60
    ]
    if len(pts) < 420:
        return None
    best: float | None = None
    j = 0
    for i in range(len(pts)):
        d_start = float(pts[i]["distance"] or 0.0)
        while j < len(pts) and float(pts[j]["distance"] or 0.0) - d_start < 1609.0:
            j += 1
        if j >= len(pts):
            break
        t_min = (int(pts[j]["t"] or 0) - int(pts[i]["t"] or 0)) / 60.0
        min_t = 8.0 if sex == "male" else 9.0
        if not (min_t <= t_min <= 18.0):
            continue
        alt_i, alt_j = pts[i]["altitude"], pts[j]["altitude"]
        if alt_i is not None and alt_j is not None and abs(float(alt_j) - float(alt_i)) > 20.0:
            continue
        tail_hrs = [int(pts[k]["hr"] or 0) for k in range(max(i, j - 30), j + 1)]
        end_hr = sum(tail_hrs) / len(tail_hrs)
        if end_hr >= 180.0:
            continue
        sex_num = 1.0 if sex == "male" else 0.0
        vo2 = 100.5 + 8.344 * sex_num - 0.1636 * body_weight_kg - 1.438 * t_min - 0.1928 * end_hr
        if 20.0 <= vo2 <= 85.0:
            best = vo2 if best is None else max(best, vo2)
    return round(best, 2) if best is not None else None


def analyze_running_dynamics(
    records: Sequence[dict[str, Any]] | None,
    *,
    sport: str,
    body_weight_kg: float | None = None,
    sex: str = "male",
) -> dict[str, Any] | None:
    """分析单次室外跑步逐秒动力学；非 ``running`` 类型强制返回 ``None``。"""
    if str(sport or "").lower() != "running":
        return None

    pts = parse_record_points(records)
    if len(pts) < 60:
        return None

    t0 = int(pts[0]["t"] or 0)
    # 剔除前 300s 启动段（若总长不足 12 min 则只剔除前 60s）与停顿/无效心率
    total_span = int(pts[-1]["t"] or 0) - t0
    warmup_cutoff = t0 + (300 if total_span >= 720 else 60)

    cleaned: list[tuple[int, float, float, float | None]] = []
    for idx, p in enumerate(pts):
        t_cur = int(p["t"] or 0)
        if t_cur < warmup_cutoff:
            continue
        hr = p["hr"]
        sp = p["speed"]
        if hr is None or hr <= 40 or sp is None or sp <= 0.8:
            continue
        # 10s 窗坡度校正 NGP
        ngp_sp = float(sp)
        if p["altitude"] is not None and p["distance"] is not None and idx >= 10:
            prev_p = pts[idx - 10]
            if prev_p["altitude"] is not None and prev_p["distance"] is not None:
                dd = float(p["distance"]) - float(prev_p["distance"])
                if dd >= 5.0:
                    grade = (float(p["altitude"]) - float(prev_p["altitude"])) / dd
                    ngp_sp = float(sp) * minetti_ngp_factor(grade)
        cad = float(p["cadence"]) if p["cadence"] is not None else None
        if cad is not None and 40.0 < cad < 125.0:
            cad *= 2.0  # Garmin 单脚记录步频 × 2 归一为双脚 spm
        cleaned.append((t_cur, ngp_sp, float(hr), cad))

    if len(cleaned) < 60:
        return None

    avg_ngp_m_min = (sum(x[1] for x in cleaned) / len(cleaned)) * 60.0
    avg_hr = sum(x[2] for x in cleaned) / len(cleaned)
    ef = round(avg_ngp_m_min / avg_hr, 3) if avg_hr > 0 else None

    # 前后半程有氧解耦率（仅主段有效时间 >= 35 min = 2100s）
    decoupling_pct: float | None = None
    active_span = cleaned[-1][0] - cleaned[0][0]
    if active_span >= 2100 and len(cleaned) >= 120:
        mid = len(cleaned) // 2
        h1, h2 = cleaned[:mid], cleaned[mid:]
        ef1 = ((sum(x[1] for x in h1) / len(h1)) * 60.0) / (sum(x[2] for x in h1) / len(h1))
        ef2 = ((sum(x[1] for x in h2) / len(h2)) * 60.0) / (sum(x[2] for x in h2) / len(h2))
        if ef1 > 0:
            decoupling_pct = round((ef1 - ef2) / ef1 * 100.0, 2)

    cads = [x[3] for x in cleaned if x[3] is not None and x[3] > 0]
    cadence_avg = round(sum(cads) / len(cads), 1) if cads else None
    cadence_176_pct = round(sum(1 for c in cads if c >= 176.0) / len(cads), 4) if cads else None

    # HRR60：最大心率峰值点后 ~60s 内的最高心率回落幅
    all_hr = [
        (int(p["t"] or 0), int(p["hr"])) for p in pts if p["hr"] is not None and (p["hr"] or 0) > 40
    ]
    hrr60_bpm: int | None = None
    if len(all_hr) >= 60:
        peak_idx = max(range(len(all_hr)), key=lambda i: all_hr[i][1])
        t_peak, peak_hr = all_hr[peak_idx]
        after = [hr for t, hr in all_hr[peak_idx + 1 :] if 50 <= t - t_peak <= 70]
        if after:
            drop = peak_hr - min(after)
            if drop >= 0:
                hrr60_bpm = int(drop)

    submax_vo2 = _submax_1mi_vo2max(pts, body_weight_kg=body_weight_kg, sex=sex)

    return {
        "sport": "running",
        "cleaned_points": len(cleaned),
        "ef": ef,
        "decoupling_pct": decoupling_pct,
        "cadence_avg": cadence_avg,
        "cadence_176_pct": cadence_176_pct,
        "hrr60_bpm": hrr60_bpm,
        "submax_1mi_vo2max": submax_vo2,
    }
