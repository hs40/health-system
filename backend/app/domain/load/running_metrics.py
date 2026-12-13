"""室外跑步逐秒动力学与有氧能力指标引擎（纯计算、无 IO）。

严格模态隔离：仅消费室外有效 ``running`` 活动逐秒序列；非跑步类型一律返回 ``None``。
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from typing import Any


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _opt_float(v: Any) -> float | None:
    return float(v) if _is_num(v) else None


def _pick_first(r: dict[str, Any], k1: str, k2: str) -> Any:
    val = r.get(k1)
    return val if val is not None else r.get(k2)


def _record_epoch(r: dict[str, Any], idx: int) -> int:
    t_val = r.get("t")
    if t_val is not None:
        return int(t_val)
    ts = r.get("timestamp")
    if isinstance(ts, (int, float)):
        return int(ts)
    if isinstance(ts, str) and ts:
        try:
            return int(dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp())
        except ValueError:
            return idx
    return idx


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
        hr_raw = _pick_first(r, "hr", "heart_rate")
        cad = r.get("cadence")
        frac = r.get("fractional_cadence")
        if isinstance(cad, (int, float)) and isinstance(frac, (int, float)):
            cad = float(cad) + float(frac)
        out.append({
            "t": _record_epoch(r, idx),
            "hr": int(hr_raw) if _is_num(hr_raw) else None,
            "speed": _opt_float(_pick_first(r, "speed", "enhanced_speed")),
            "altitude": _opt_float(_pick_first(r, "altitude", "enhanced_altitude")),
            "cadence": _opt_float(cad),
            "distance": _opt_float(r.get("distance")),
        })
    return out


def minetti_ngp_factor(grade: float) -> float:
    """简化 Minetti (2002) 坡度跑步代谢代价因子（平路=1.0，限幅防海拔尖刺）。"""
    g = max(-0.25, min(0.25, float(grade)))
    cr = 155.4 * g**5 - 30.4 * g**4 - 43.3 * g**3 + 46.3 * g**2 + 19.5 * g + 3.6
    return max(0.55, min(2.20, cr / 3.6))


def ngp_speed_at(pts: Sequence[dict[str, float | int | None]], idx: int, speed: float) -> float:
    """10 点窗口坡度校正 NGP 速度（m/s）。"""
    p = pts[idx]
    if idx >= 10 and p["altitude"] is not None and p["distance"] is not None:
        prev_p = pts[idx - 10]
        if prev_p["altitude"] is not None and prev_p["distance"] is not None:
            dd = float(p["distance"]) - float(prev_p["distance"])
            if dd >= 5.0:
                grade = (float(p["altitude"]) - float(prev_p["altitude"])) / dd
                return speed * minetti_ngp_factor(grade)
    return speed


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
        p for p in points
        if p["distance"] is not None and p["hr"] is not None and (p["hr"] or 0) > 60
    ]
    if len(pts) < 420:
        return None
    best: float | None = None
    min_t = 8.0 if sex == "male" else 9.0
    sex_num = 1.0 if sex == "male" else 0.0
    j = 0
    for i, pi in enumerate(pts):
        d_start = float(pi["distance"] or 0.0)
        while j < len(pts) and float(pts[j]["distance"] or 0.0) - d_start < 1609.0:
            j += 1
        if j >= len(pts):
            break
        t_min = (int(pts[j]["t"] or 0) - int(pi["t"] or 0)) / 60.0
        if not (min_t <= t_min <= 18.0):
            continue
        alt_i, alt_j = pi["altitude"], pts[j]["altitude"]
        if alt_i is not None and alt_j is not None and abs(float(alt_j) - float(alt_i)) > 20.0:
            continue
        tail = [int(pts[k]["hr"] or 0) for k in range(max(i, j - 30), j + 1)]
        end_hr = sum(tail) / len(tail)
        if end_hr >= 180.0:
            continue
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
    warmup_cutoff = t0 + (300 if int(pts[-1]["t"] or 0) - t0 >= 720 else 60)

    cleaned: list[tuple[int, float, float, float | None]] = []
    for idx, p in enumerate(pts):
        t_cur = int(p["t"] or 0)
        hr, sp = p["hr"], p["speed"]
        if t_cur < warmup_cutoff or hr is None or hr <= 40 or sp is None or sp <= 0.8:
            continue
        ngp_sp = ngp_speed_at(pts, idx, float(sp))
        cad = float(p["cadence"]) if p["cadence"] is not None else None
        if cad is not None and 40.0 < cad < 125.0:
            cad *= 2.0  # Garmin 单脚步频 × 2 归一为双脚 spm
        cleaned.append((t_cur, ngp_sp, float(hr), cad))

    if len(cleaned) < 60:
        return None

    def _ef(seg: list[tuple[int, float, float, float | None]]) -> float:
        return ((sum(x[1] for x in seg) / len(seg)) * 60.0) / (sum(x[2] for x in seg) / len(seg))

    ef = round(_ef(cleaned), 3) if sum(x[2] for x in cleaned) > 0 else None

    decoupling_pct: float | None = None
    if cleaned[-1][0] - cleaned[0][0] >= 2100 and len(cleaned) >= 120:
        mid = len(cleaned) // 2
        ef1, ef2 = _ef(cleaned[:mid]), _ef(cleaned[mid:])
        if ef1 > 0:
            decoupling_pct = round((ef1 - ef2) / ef1 * 100.0, 2)

    cads = [x[3] for x in cleaned if x[3] is not None and x[3] > 0]
    all_hr = [
        (int(p["t"] or 0), int(p["hr"])) for p in pts if p["hr"] is not None and (p["hr"] or 0) > 40
    ]
    hrr60_bpm: int | None = None
    if len(all_hr) >= 60:
        peak_idx = max(range(len(all_hr)), key=lambda i: all_hr[i][1])
        t_peak, peak_hr = all_hr[peak_idx]
        after = [hr for t, hr in all_hr[peak_idx + 1 :] if 50 <= t - t_peak <= 70]
        if after and (drop := peak_hr - min(after)) >= 0:
            hrr60_bpm = int(drop)

    return {
        "sport": "running",
        "cleaned_points": len(cleaned),
        "ef": ef,
        "decoupling_pct": decoupling_pct,
        "cadence_avg": round(sum(cads) / len(cads), 1) if cads else None,
        "cadence_176_pct": (
            round(sum(1 for c in cads if c >= 176.0) / len(cads), 4) if cads else None
        ),
        "hrr60_bpm": hrr60_bpm,
        "submax_1mi_vo2max": _submax_1mi_vo2max(pts, body_weight_kg=body_weight_kg, sex=sex),
    }
