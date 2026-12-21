"""VDOT 查表双向插值、6 秒配速法则、跑步机 Table 7.1 坡度等效与 Table 9.1 停训复出回归。"""

from __future__ import annotations

from sse.periodization import daniels_detraining_retention
from sse_specialized._catalog_loader import load_catalog
from sse_specialized.running.schemas import VdotCalcRequest, VdotPaceProfile


def lookup_vdot_entry(vdot: float) -> dict:
    """基于 Table 5.1–5.3 静态 JSON 查表（支持 20.0–85.0 小数线性插值）。"""
    v = max(20.0, min(85.0, float(vdot)))
    rows = load_catalog("vdot_tables.json")["rows"]
    lo_i = int(v)
    hi_i = min(85, lo_i + 1)
    r_lo = rows[str(lo_i)]
    if lo_i == hi_i or abs(v - lo_i) < 1e-9:
        return dict(r_lo)
    r_hi = rows[str(hi_i)]
    frac = v - lo_i
    out = dict(r_lo)
    for key, val in r_lo.items():
        if isinstance(val, (int, float)) and isinstance(r_hi.get(key), (int, float)):
            out[key] = round(float(val) + frac * (float(r_hi[key]) - float(val)), 2)
    if isinstance(out.get("marathon_sec"), (int, float)):
        total_s = round(float(out["marathon_sec"]))
        h, rem = divmod(total_s, 3600)
        m, s = divmod(rem, 60)
        out["marathon_str"] = f"{h}:{m:02d}:{s:02d}"
    return out


def verify_six_second_rule(entry: dict) -> tuple[float | None, float | None]:
    """校验 R->I->T 每 400m 步长差（高水平 ~6s，中低水平 ~7-8s）。"""
    r400 = entry.get("r_400m_sec")
    i400 = entry.get("i_400m_sec")
    t400 = entry.get("t_400m_sec")
    r_to_i = round(float(i400) - float(r400), 1) if (r400 and i400) else None
    i_to_t = round(float(t400) - float(i400), 1) if (i400 and t400) else None
    return r_to_i, i_to_t


def comeback_vdot(
    vdot_pre: float,
    days_off: int,
    *,
    has_lower_xt: bool = False,
    weight_pre_kg: float | None = None,
    weight_cur_kg: float | None = None,
) -> float:
    """Daniels Table 9.1 停训留存 × 体重修正（ST-01）。"""
    ret = daniels_detraining_retention(days_off, has_lower_body_cross_training=has_lower_xt)
    w_factor = 1.0
    if weight_pre_kg and weight_cur_kg and weight_cur_kg > 0:
        w_factor = float(weight_pre_kg) / float(weight_cur_kg)
    return round(float(vdot_pre) * ret * w_factor, 2)


def _acsm_flat_equivalent_pace(speed_kmh: float, grade_pct: float) -> float:
    """ACSM 跑步氧耗方程反解：VO2 = 0.2*v + 0.9*v*G + 3.5 -> 平路等效配速（sec/km）。"""
    sp = max(4.0, float(speed_kmh))
    g = max(0.0, float(grade_pct)) / 100.0
    v_m_per_min = sp * 1000.0 / 60.0
    vo2 = 0.2 * v_m_per_min + 0.9 * v_m_per_min * g + 3.5
    v_flat_m_per_min = max(40.0, (vo2 - 3.5) / 0.2)
    return max(120.0, 60000.0 / v_flat_m_per_min)


def _interp_pace_at_table_speed(
    rows: list[dict], speed_key: str, sp_val: float, grade_pct: float
) -> float:
    """在 Table 7.1 单个跑速列上插值给定坡度对应的平路等效配速（sec/km）。"""
    pts: list[tuple[float, float]] = [(0.0, 3600.0 / sp_val)]
    for row in rows:
        g = row["grades_pct_by_speed_kmh"].get(speed_key)
        p = row.get("flat_pace_sec_per_km")
        if g is not None and p is not None:
            pts.append((float(g), float(p)))
    pts.sort(key=lambda x: x[0])
    if grade_pct <= pts[0][0]:
        return pts[0][1]
    for (g0, p0), (g1, p1) in zip(pts, pts[1:], strict=False):
        if grade_pct <= g1:
            t = (grade_pct - g0) / max(1e-6, g1 - g0)
            return p0 + t * (p1 - p0)
    # 高于表内最大坡度时，基于 ACSM 氧耗模型相对于表末锚点平滑外推
    g_last, p_last = pts[-1]
    acsm_delta = _acsm_flat_equivalent_pace(sp_val, g_last) - _acsm_flat_equivalent_pace(
        sp_val, grade_pct
    )
    return max(120.0, p_last - max(0.0, acsm_delta))


def lookup_treadmill_equivalent_pace(speed_kmh: float, grade_pct: float) -> float:
    """Daniels Table 7.1 双线性插值；表域外切换 ACSM 跑步氧耗方程反解（sec/km）。"""
    tbl = load_catalog("treadmill_grade_table_7_1")
    sp = max(4.0, float(speed_kmh))
    g = max(0.0, float(grade_pct))
    if g == 0.0:
        return round(3600.0 / sp, 2)
    sp_keys = sorted(float(x) for x in tbl["speeds_kmh"])
    rows = tbl["rows"]
    if sp < sp_keys[0] or sp > sp_keys[-1]:
        return round(_acsm_flat_equivalent_pace(sp, g), 2)
    for s0, s1 in zip(sp_keys, sp_keys[1:], strict=False):
        if sp <= s1:
            p0 = _interp_pace_at_table_speed(rows, str(s0), s0, g)
            p1 = _interp_pace_at_table_speed(rows, str(s1), s1, g)
            frac = (sp - s0) / (s1 - s0)
            return round(p0 + frac * (p1 - p0), 2)
    return round(_acsm_flat_equivalent_pace(sp, g), 2)


def compute_vdot_profile(req: VdotCalcRequest) -> VdotPaceProfile:
    has_weight_adj = req.weight_pre_kg is not None and req.weight_cur_kg is not None
    eff_vdot = (
        comeback_vdot(
            req.vdot,
            req.days_off,
            has_lower_xt=req.has_lower_xt,
            weight_pre_kg=req.weight_pre_kg,
            weight_cur_kg=req.weight_cur_kg,
        )
        if (req.days_off > 0 or has_weight_adj)
        else float(req.vdot)
    )
    entry = lookup_vdot_entry(eff_vdot)
    steps = verify_six_second_rule(entry)

    env_notes: list[str] = []
    slow_sec = 0.0
    # 高温配速放慢：采纳核心规格书(:740)与实战手册(:356)的 Hansons 阶梯口径
    # （>15.5°C 起每升 5.5°C 慢 3.0 s/km：15.5–21.0°C +3s/km、21.0–26.5°C +6s/km、>26.5°C +9s/km）
    if req.ambient_temp_c is not None and req.ambient_temp_c > 15.5:
        if req.ambient_temp_c <= 21.0:
            heat_slow = 3.0
        elif req.ambient_temp_c <= 26.5:
            heat_slow = 6.0
        else:
            heat_slow = 9.0
        slow_sec += heat_slow
        if req.ambient_temp_c > 26.5:
            env_notes.append(
                f"气温 {req.ambient_temp_c:.1f}°C > 26.5°C：Hansons 高温放慢 +{heat_slow:.0f}s/km，"
                "Lambert 规则建议切 E 跑"
            )
        else:
            env_notes.append(
                f"高温 {req.ambient_temp_c:.1f}°C 建议每公里放慢 +{heat_slow:.0f}s（Hansons 口径）"
            )
    if req.altitude_m >= 1500.0:
        alt_slow = 10.0 if req.altitude_m >= 2000.0 else 5.0
        slow_sec += alt_slow
        env_notes.append(f"海拔 {req.altitude_m:.0f}m：E/M/T/I 建议放慢 +{alt_slow:.0f}s/km")

    eq_flat = None
    if req.treadmill_speed_kmh is not None and req.treadmill_grade_pct is not None:
        eq_flat = lookup_treadmill_equivalent_pace(req.treadmill_speed_kmh, req.treadmill_grade_pct)

    raw_i400 = entry.get("i_400m_sec")
    i_400m_adj = (
        round(float(raw_i400) + round(slow_sec * 0.4, 1), 1)
        if raw_i400 is not None and slow_sec > 0
        else raw_i400
    )

    return VdotPaceProfile(
        vdot_input=req.vdot,
        effective_vdot=eff_vdot,
        marathon_str=entry.get("marathon_str"),
        e_pace_range_sec_km=(
            round(float(entry["e_low_sec_km"]) + slow_sec, 1),
            round(float(entry["e_high_sec_km"]) + slow_sec, 1),
        ),
        m_pace_sec_km=round(float(entry["m_sec_km"]) + slow_sec, 1),
        t_pace_sec_km=round(float(entry["t_sec_km"]) + slow_sec, 1),
        i_pace_400m_sec=i_400m_adj,
        r_pace_400m_sec=entry.get("r_400m_sec"),
        six_second_rule_steps_sec=steps,
        environment_adjustment_note="；".join(env_notes) or "标准常温海平面基准",
        treadmill_equivalent_flat_pace_sec_km=eq_flat,
    )
