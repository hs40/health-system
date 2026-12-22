"""S2.1 SPST 生物力学与 VBT 速度监测纯计算引擎。"""

from __future__ import annotations

from dataclasses import dataclass

from sse_specialized.strength.schemas import SPSTBiomechReport, SPSTBiomechRequest, VBTGoal


@dataclass(frozen=True, slots=True)
class ESDResult:
    esd_pct: float
    has_deficit: bool
    recommendation: str
    training_focus: str = "MAX_STRENGTH"


def calc_esd(force_at_200ms_n: float, peak_force_n: float) -> ESDResult:
    """爆发力赤字指数（ESD = (F_peak - F_200ms) / F_peak * 100%，>= 50% 判定存在爆发力赤字）。"""
    if peak_force_n <= 0:
        return ESDResult(0.0, False, "峰值肌力输入无效", "MAX_STRENGTH")
    pct = round(((peak_force_n - force_at_200ms_n) / peak_force_n) * 100.0, 2)
    deficit = pct >= 50.0
    focus = "RFD_EXPLOSIVE" if deficit else "MAX_STRENGTH"
    rec = (
        "ESD >= 50%（RFD_EXPLOSIVE）：存在显著爆发力赤字，"
        "建议优先安排弹道式/奥林匹克爆发力与快速 RFD 训练。"
        if deficit
        else "ESD < 50%（MAX_STRENGTH）：启动发力速率良好，建议以最大力量发展为主。"
    )
    return ESDResult(esd_pct=pct, has_deficit=deficit, recommendation=rec, training_focus=focus)


def calc_ies_and_gradients(
    peak_force_n: float,
    time_to_peak_ms: float,
    force_0_50ms_n: float = 0.0,
    max_rfd_n_per_s: float = 0.0,
    body_mass_kg: float = 70.0,
    *,
    time_to_half_peak_ms: float | None = None,
) -> dict[str, float | None]:
    """发力指数 IES=F_mm/T_m、起动梯度 S=F_0.5/T_0.5、加速梯度 A=F_0.5/(T_m-T_0.5)。

    注：``force_0_50ms_n`` 与 ``max_rfd_n_per_s`` 为保留的测力台扩展入参，
    待接入完整力-时间（F-t）曲线遥测数据时启用，当前版本不参与 IES/S/A 计算。
    """
    # 保留的测力台扩展入参（待接入完整 F-t 曲线时启用）
    _ = (force_0_50ms_n, max_rfd_n_per_s)
    t_m = max(0.01, time_to_peak_ms / 1000.0)
    ies = peak_force_n / t_m
    f_half = peak_force_n * 0.5
    t_half = max(
        0.005,
        (time_to_half_peak_ms / 1000.0)
        if time_to_half_peak_ms is not None
        else min(0.05, t_m * 0.5),
    )
    s_grad = f_half / t_half
    rem_t = max(0.005, t_m - t_half)
    a_grad = f_half / rem_t
    rel_ies = round(ies / body_mass_kg, 2) if body_mass_kg > 0 else None
    return {
        "ies_n_per_s": round(ies, 1),
        "ies_n_per_s_per_kg": rel_ies,
        "s_gradient_n_per_s": round(s_grad, 1),
        "a_gradient_n_per_s": round(a_grad, 1),
    }


def calc_allometric_score(score: float, body_mass_kg: float, exponent: float = 2.0 / 3.0) -> float:
    """异速生长标度（Allometric Scaling = S / BM^(2/3)）。"""
    return round(score / (max(20.0, body_mass_kg) ** exponent), 3)


def calc_hill_power_anchors(
    f0_max_force_n: float,
    v0_max_velocity_mps: float,
) -> tuple[float, float, float]:
    """Hill 力学-速度双曲线最适功率锚点（1/2 * F_mm 与 1/3 * V_mm）。"""
    f_opt = round(f0_max_force_n * 0.50, 2)
    v_opt = round(v0_max_velocity_mps / 3.0, 3)
    p_max = round(f_opt * v_opt, 2)
    return f_opt, v_opt, p_max


def evaluate_vbt_set_stop(
    mean_concentric_vel_mps: float,
    first_rep_vel_mps: float,
    goal: VBTGoal = VBTGoal.POWER,
) -> tuple[float, bool, str | None]:
    """VBT 速度损失实时停组判据（>10% 停爆发力；>20% 停最大力量/肌肥大；<0.30m/s 强制停）。"""
    if first_rep_vel_mps <= 0:
        return 0.0, False, None
    loss_pct = max(0.0, (first_rep_vel_mps - mean_concentric_vel_mps) / first_rep_vel_mps * 100.0)
    loss_pct_r = round(loss_pct, 2)
    if mean_concentric_vel_mps < 0.30:
        return loss_pct_r, True, "ABSOLUTE_VELOCITY_FLOOR_0_30"
    if goal is VBTGoal.POWER and loss_pct > 10.0:
        return loss_pct_r, True, "VELOCITY_LOSS_EXCEEDS_10_PCT"
    if goal in (VBTGoal.MAX_STRENGTH, VBTGoal.HYPERTROPHY) and loss_pct > 20.0:
        return loss_pct_r, True, "VELOCITY_LOSS_EXCEEDS_20_PCT"
    return loss_pct_r, False, None


def estimate_l3_disc_load(
    torso_flexion_deg: float,
    external_load_kg: float,
    body_mass_kg: float,
    *,
    use_belt: bool = True,
    valsalva_iap: bool = True,
) -> tuple[float, float, bool, list[str]]:
    """L3 椎间盘压缩/剪切力估算：>45° 屈曲松弛告警 + 无腰带/Valsalva 丧失 20% 减荷保护。"""
    import math

    alerts: list[str] = []
    rad = math.radians(max(0.0, min(90.0, torso_flexion_deg)))
    upper_mass_kg = body_mass_kg * 0.55
    gravity = 9.81
    # 力矩臂简化生物力学模型：伸肌拉压 + 外部负荷投影
    sin_a = math.sin(rad)
    cos_a = math.cos(rad)
    moment_n_m = (upper_mass_kg * 0.25 + external_load_kg * 0.42) * gravity * max(0.1, sin_a)
    erector_force = moment_n_m / 0.055  # 约 5.5cm 椎旁伸肌力臂
    iap_active = bool(use_belt and valsalva_iap)
    if iap_active:
        erector_force *= 0.80  # 腹内压 + 腰带减少约 20% 伸肌峰值负载
    else:
        alerts.append("IAP_PROTECTION_LOST_20_PCT")
    compression_n = erector_force + (upper_mass_kg + external_load_kg) * gravity * cos_a
    shear_n = (upper_mass_kg + external_load_kg) * gravity * sin_a
    if torso_flexion_deg > 45.0:
        alerts.append("FLEXION_RELAXATION_ALERT")
    return round(compression_n, 1), round(shear_n, 1), iap_active, alerts


def audit_lower_limb_symmetry(
    left_val: float,
    right_val: float,
    *,
    hq_ratio_pct: float | None = None,
    single_leg_hop_diff_cm: float | None = None,
) -> tuple[float, list[str]]:
    """双侧下肢对称性审计：>=15% 触发高损伤风险，>=10% 触发警戒，含 H/Q 比与单腿跳差。"""
    peak = max(left_val, right_val)
    alerts: list[str] = []
    asym = 0.0
    if peak > 0:
        asym = round(abs(left_val - right_val) / peak * 100.0, 2)
        if asym >= 15.0:
            alerts.append("ASYMMETRY_HIGH_RISK")
        elif asym >= 10.0:
            alerts.append("ASYMMETRY_WARNING")
    if hq_ratio_pct is not None and hq_ratio_pct < 60.0:
        alerts.append("HQ_RATIO_IMBALANCE_LT_60")
    if single_leg_hop_diff_cm is not None and single_leg_hop_diff_cm > 3.0:
        alerts.append("SINGLE_LEG_HOP_ASYMMETRY_GT_3CM")
    return asym, alerts


def evaluate_spst_vbt(req: SPSTBiomechRequest) -> SPSTBiomechReport:
    """整合 SPST 生物力学与 VBT 综合评估。"""
    esd = calc_esd(req.force_at_200ms_n, req.peak_force_n)
    ies = calc_ies_and_gradients(
        req.peak_force_n, req.time_to_peak_ms, req.force_0_50ms_n,
        req.max_rfd_n_per_s, req.body_mass_kg,
    )
    allo = calc_allometric_score(req.peak_force_n, req.body_mass_kg)
    f_opt = v_opt = p_max = None
    if req.f0_max_force_n is not None and req.v0_max_velocity_mps is not None:
        f_opt, v_opt, p_max = calc_hill_power_anchors(req.f0_max_force_n, req.v0_max_velocity_mps)

    alerts: list[str] = []
    if esd.has_deficit:
        alerts.append("ESD_DEFICIT")

    vbt_loss: float | None = None
    vbt_stop = False
    vbt_reason: str | None = None
    if req.mean_concentric_vel_mps is not None and req.first_rep_vel_mps is not None:
        vbt_loss, vbt_stop, vbt_reason = evaluate_vbt_set_stop(
            req.mean_concentric_vel_mps, req.first_rep_vel_mps, req.vbt_goal
        )
        if vbt_stop and vbt_reason:
            alerts.append(vbt_reason)

    comp_n, shear_n, iap_ok, l3_alerts = estimate_l3_disc_load(
        req.torso_flexion_deg, req.external_load_kg, req.body_mass_kg,
        use_belt=req.use_belt, valsalva_iap=req.valsalva_iap,
    )
    alerts.extend(l3_alerts)

    asym_pct: float | None = None
    if req.left_limb_metric is not None and req.right_limb_metric is not None:
        asym_pct, sym_alerts = audit_lower_limb_symmetry(
            req.left_limb_metric,
            req.right_limb_metric,
            hq_ratio_pct=req.hq_ratio_pct,
            single_leg_hop_diff_cm=req.single_leg_hop_diff_cm,
        )
        alerts.extend(sym_alerts)
    elif req.hq_ratio_pct is not None or req.single_leg_hop_diff_cm is not None:
        _, sym_alerts = audit_lower_limb_symmetry(
            0.0,
            0.0,
            hq_ratio_pct=req.hq_ratio_pct,
            single_leg_hop_diff_cm=req.single_leg_hop_diff_cm,
        )
        alerts.extend(sym_alerts)

    return SPSTBiomechReport(
        esd_pct=esd.esd_pct,
        has_esd_deficit=esd.has_deficit,
        esd_recommendation=esd.recommendation,
        ies_n_per_s_per_kg=float(ies["ies_n_per_s_per_kg"] or 0.0),
        allometric_peak_force=allo,
        hill_optimal_force_n=f_opt,
        hill_optimal_vel_mps=v_opt,
        hill_max_power_w=p_max,
        vbt_loss_pct=vbt_loss,
        vbt_should_stop=vbt_stop,
        vbt_stop_reason=vbt_reason,
        l3_compression_n=comp_n,
        l3_shear_n=shear_n,
        iap_protection_active=iap_ok,
        limb_asymmetry_pct=asym_pct,
        alert_codes=alerts,
    )
