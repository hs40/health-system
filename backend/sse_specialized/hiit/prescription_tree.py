"""S3.2 HIIT 12 变量与 Type 1-6 × 5 大武器决策树（含 CR-06 与飞行后 24h 护栏）。"""

from __future__ import annotations

from sse_specialized.contracts import GuardrailViolationError
from sse_specialized.hiit.ergometer_adapters import (
    home_no_equipment_hiit,
    pool_css_session_adapter,
    power_bike_session_adapter,
    rower_taper_workout,
    skierg_session_adapter,
    treadmill_session_adapter,
)
from sse_specialized.hiit.profiling import calc_mas_map
from sse_specialized.hiit.schemas import (
    HIITModality,
    HIITPrescriptionRequest,
    HIITSessionPrescription,
    HIITType,
    HIITWeapon,
)


def prescribe_hiit_session(req: HIITPrescriptionRequest) -> HIITSessionPrescription:
    """综合生理画像、CR-06 力量保护、长途飞行窗口与 6 大场景适配器生成 HIIT 处方。"""
    warnings: list[str] = []
    modality: HIITModality = req.modality
    hiit_type = req.hiit_type
    weapon = HIITWeapon(str(req.weapon))

    # 跨界策略：居家无有氧器械覆盖
    if req.home_no_cardio_machines and modality in (
        "treadmill", "power_bike", "rower", "swimming", "skierg"
    ):
        modality = "home_no_equipment"
        warnings.append("命中宿主策略：居家无有氧器械，已切换至居家无器械 HIIT 适配器。")

    # 长途飞行后 < 24h：禁止 Type 4 / Type 5 高 CNS 与极限无氧负荷
    if (
        req.hours_since_long_flight is not None
        and req.hours_since_long_flight < 24.0
        and hiit_type in (HIITType.TYPE_4_AEROBIC_AN_NM, HIITType.TYPE_5_ANAEROBIC_NM)
    ):
        raise GuardrailViolationError(
                "HIIT-FLIGHT-24H",
                (
                    f"长途飞行后仅 {req.hours_since_long_flight:.1f}h (<24h)，"
                    "禁用高 CNS Type 4/5 极限负荷。"
                ),
                safe_fallback={"hiit_type": "Type_1", "intensity_pct_mas": 95.0},
            )

    # CR-06：24h 内有下肢大重量力量课 -> 强制转无冲击离地器械 + Type 1 / Type 3 + 强度压回 <=105%
    eff_intensity = float(req.intensity_pct_mas)
    if req.has_strength_in_next_24h:
        if modality in ("running", "treadmill"):
            modality = "home_no_equipment" if req.home_no_cardio_machines else "power_bike"
            warnings.append("CR-06 保护：次日有力量训练，跑步冲击切换为无冲击/低冲击模态。")
        if hiit_type not in (HIITType.TYPE_1_AEROBIC, HIITType.TYPE_3_AEROBIC_AN):
            hiit_type = HIITType.TYPE_1_AEROBIC
            warnings.append("CR-06 保护：下调 HIIT 类型至 Type 1 纯有氧代谢避免神经肌肉干扰。")
        if weapon in (HIITWeapon.SIT, HIITWeapon.RST):
            weapon = HIITWeapon.SHORT_HIIT
            warnings.append("CR-06 保护：次日力量前 24h 将全力 SIT/RST 切换为可控 SHORT_HIIT。")
        if eff_intensity > 105.0:
            eff_intensity = 105.0
            warnings.append("CR-06 保护：次日力量前 24h 将 HIIT 强度上限钳制在 <= 105% MAS/MAP。")

    # 赛前减量期（划船机/通用）
    if req.days_to_race is not None and req.days_to_race <= 14 and weapon is HIITWeapon.LONG_HIIT:
        if modality == "rower":
            rower_taper_workout(
                req.days_to_race,
                req.profile.cp_w or 260.0,
                requested_weapon="LONG_HIIT",
            )
        raise GuardrailViolationError(
            "HIIT-TAPER-NO-LONG",
            f"赛前 D-{req.days_to_race} 减量期禁用 LONG_HIIT，请改用 SHORT_HIIT 或 Primer 引子。",
            safe_fallback={"weapon": "SHORT_HIIT"},
        )

    eff_work_sec = req.work_sec
    eff_relief_sec = req.relief_sec
    eff_sets_count = req.sets_count
    eff_reps_per_set = req.reps_per_set
    hr_allowed = eff_work_sec >= 90 and eff_intensity <= 100.0

    # 组装器械细节
    if req.profile.mas_mps is not None:
        mas = req.profile.mas_mps
    elif (
        req.profile.six_min_run_distance_m is not None
        or req.profile.ift_30_15_v_kmh is not None
    ):
        est_mas = calc_mas_map(
            req.profile.six_min_run_distance_m,
            ift_30_15_v_kmh=req.profile.ift_30_15_v_kmh,
        )["mas_mps"]
        mas = est_mas if est_mas > 0 else 4.0
    else:
        mas = 4.0
    map_w = req.profile.map_w or 280.0
    if modality == "home_no_equipment":
        erg = home_no_equipment_hiit(
            work_sec=eff_work_sec,
            relief_sec=eff_relief_sec,
            rounds=eff_reps_per_set * eff_sets_count,
            low_impact_mode=req.has_strength_in_next_24h,
            hr_anchor_allowed=hr_allowed,
        )
    elif modality == "power_bike":
        erg = power_bike_session_adapter(map_w, eff_work_sec, eff_intensity)
    elif modality == "rower":
        erg = rower_taper_workout(
            req.days_to_race if req.days_to_race is not None else 30,
            req.profile.cp_w or 260.0,
        )
        if erg.get("protocol") == "PLEWS_D2_PRIMER":
            eff_work_sec = 180
            eff_relief_sec = 240
            eff_sets_count = 1
            eff_reps_per_set = 3
            eff_intensity = min(eff_intensity, 100.0)
            hr_allowed = eff_work_sec >= 90 and eff_intensity <= 100.0
    elif modality == "swimming":
        erg = pool_css_session_adapter(req.profile.css_sec_per_100m or 105.0, eff_reps_per_set)
    elif modality == "skierg":
        erg = skierg_session_adapter(req.profile.cp_w or 220.0, eff_work_sec)
    elif modality == "running":
        target_mps = round(mas * (eff_intensity / 100.0), 2)
        erg = {
            "equipment": "outdoor_running",
            "target_speed_mps": target_mps,
            "target_pace_sec_per_km": round(1000.0 / max(0.5, target_mps), 1),
            "target_rep_distance_m": round(target_mps * eff_work_sec, 1),
            "work_sec": eff_work_sec,
            "pacing_note": "户外跑道/平路按目标配速与单趟距离执行，短间歇(<90s)不盯瞬时心率",
        }
    else:
        erg = treadmill_session_adapter(mas, eff_work_sec, eff_intensity)

    total_work_sec = eff_work_sec * eff_reps_per_set * eff_sets_count
    total_work_min = round(total_work_sec / 60.0, 2)
    vo2_ratio = 0.55 if eff_work_sec >= 90 else 0.42
    target_vo2_min = round(total_work_min * vo2_ratio, 2)

    return HIITSessionPrescription(
        modality=modality,
        hiit_type=hiit_type,
        weapon=weapon,
        work_sec=eff_work_sec,
        work_intensity_note=f"{eff_intensity:.0f}% MAS/MAP（禁止 <90s 用心率控强）",
        intensity_pct_mas=eff_intensity,
        relief_sec=eff_relief_sec,
        relief_intensity_note=(
            "主动慢走/慢踩（~55-65% MAS）" if eff_relief_sec <= 60 else "主动慢跑恢复"
        ),
        relief_trigger_mode=req.relief_trigger_mode,
        sets_count=eff_sets_count,
        reps_per_set=eff_reps_per_set,
        between_set_rest_sec=req.between_set_rest_sec,
        total_work_min=total_work_min,
        target_time_at_vo2max_min=target_vo2_min,
        hr_anchor_allowed=hr_allowed,
        warnings=warnings,
        ergometer_details=erg,
    )
