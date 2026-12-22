"""全局五级冲突裁决矩阵（P0 -> P1 -> P2 -> P3 CR-01~CR-09 -> P4）与安全护栏。"""

from __future__ import annotations

from dataclasses import dataclass, field

from sse.load.strength import audit_structural_balance_8
from sse.schemas import (
    ArbitrationResult,
    AthleteProfile,
    DailyTelemetry,
    EnvironmentAdjustment,
    OtClassification,
    PrimaryGoal,
    ReadinessState,
    ReadinessZone,
    RecoveryProtocol,
    SportModality,
    StretchType,
)

_AEROBIC_MODALITIES = {
    SportModality.RUNNING,
    SportModality.CYCLING,
    SportModality.INDOOR_BIKE,
    SportModality.SWIMMING,
    SportModality.ROWER,
    SportModality.ELLIPTICAL,
    SportModality.SKIERG,
    SportModality.HIIT,
}


@dataclass(frozen=True, slots=True)
class ArbitrationContext:
    acwr_ratio: float | None = None
    monotony_7d: float | None = None
    resistance_cv_pct: float | None = None
    weekly_load_spike_pct: float | None = None
    planned_modality: SportModality = SportModality.RUNNING
    planned_is_low_intensity: bool = False
    concurrent_endurance_before_strength_hours: float | None = None
    next_heavy_squat_in_hours: float | None = None
    hiit_sessions_this_week: int = 0
    target_race_weeks_away: int | None = None
    post_strength_cwi_minutes: float | None = None
    completed_strength_session: bool = False
    requested_stretch_type: StretchType | None = None
    hours_since_same_muscle_isometric: float | None = None
    mobility_dose_sec_per_side: int | None = None
    weekly_pattern_sets: dict[str, float] = field(default_factory=dict)
    min_pair_sets: float = 0.0
    proximal_hamstring_sets: float = 0.0
    distal_hamstring_sets: float = 0.0
    hq_ratio_pct: float | None = None
    bilateral_asymmetry_pct: float | None = None


def check_vbt_stop_set(
    velocities_ms: list[float],
    *,
    goal: PrimaryGoal = PrimaryGoal.STRENGTH_MAX,
) -> tuple[bool, float, str | None]:
    """VBT 速度衰减自动停组规则（Spec v3.1.0 §7.2(4) / T-20）。"""
    if not velocities_ms:
        return False, 0.0, None
    peak = max(velocities_ms[0], max(velocities_ms))
    last = float(velocities_ms[-1])
    loss_pct = ((peak - last) / peak * 100.0) if peak > 0 else 0.0
    if goal is PrimaryGoal.POWER_EXPLOSIVE and loss_pct > 10.0:
        return True, round(loss_pct, 2), f"VBT 爆发力组速度衰减 {loss_pct:.1f}% > 10%：立即停组"
    if last < 0.30:
        return True, round(loss_pct, 2), f"VBT 速度跌破 0.30 m/s ({last:.2f} m/s)：强制停组"
    if loss_pct > 20.0:
        return (
            True,
            round(loss_pct, 2),
            f"VBT 最大力量/肌肥大组速度衰减 {loss_pct:.1f}% > 20%：强制停组",
        )
    return False, round(loss_pct, 2), None


def validate_hiit_control_rules(
    *,
    work_interval_sec: float,
    intensity_pct_mas: float,
    rest_trigger_mode: str = "time",
    requested_anchor: str = "MAS",
) -> tuple[str, str, list[str]]:
    """HIIT 心率滞后与固定时间间歇护栏（Spec v3.1.0 §7.3(3) / T-21）。"""
    notes: list[str] = []
    anchor = requested_anchor
    if (work_interval_sec < 90.0 or intensity_pct_mas > 100.0) and requested_anchor.upper() == "HR":
        anchor = "MAS/Power/RPE"
        notes.append("短间歇(<90s)或超最大(>100% MAS)禁用 HR 锚点，已切换为 MAS/Power/RPE")
    mode = rest_trigger_mode
    if rest_trigger_mode.startswith("hr_drop"):
        raise ValueError(
            "全局禁用固定心率回落间歇触发规则（hr_drop_*），必须使用固定时间（time）控制"
        )
    return anchor, mode, notes


def build_recovery_protocol(
    profile: AthleteProfile,
    readiness: ReadinessState,
    *,
    completed_strength: bool = False,
    sprint_duration_sec: float | None = None,
    interval_duration_sec: float | None = None,
    acute_injury_72h: bool = False,
    force_mandatory_rest: bool = False,
) -> RecoveryProtocol:
    """循证恢复协议推荐器（含增肌冷疗钝化护栏 T-06、短冲刺被动恢复 T-09）。"""
    modalities = ["渐进被动休息", "轻度活动度松解"]
    contras: list[str] = []

    is_hypertrophy_or_max = profile.primary_goal in (
        PrimaryGoal.HYPERTROPHY,
        PrimaryGoal.STRENGTH_MAX,
    )
    if completed_strength and is_hypertrophy_or_max:
        contras.append("增肌/最大力量周期抗阻课后严禁冷水浸泡 (CWI/冰浴)，避免钝化 mTOR 合成适应")
    elif not is_hypertrophy_or_max and not acute_injury_72h:
        modalities.append("冷水浸泡 (CWI, 10-15°C)")

    advice = "正常 24-48h 恢复窗口"
    if sprint_duration_sec is not None and sprint_duration_sec < 6.0:
        advice = "短冲刺 (<6s) 组间强制被动恢复 (passive)，保障磷酸原 PCr 再合成"
    elif interval_duration_sec is not None and interval_duration_sec >= 30.0:
        advice = "长间歇 (>=30s) 组间主动恢复 (active, 60-79% LT)，加速乳酸清除"

    if acute_injury_72h:
        modalities = ["P.R.I.N.C.E. 急性伤病保护", "对侧健康肢体维持训练"]
        contras.append("急性软组织损伤 <72h 全局锁定禁止一切拉伸")

    prio: str = "standard"
    if force_mandatory_rest or readiness.zone is ReadinessZone.RED:
        prio = "mandatory_rest"
    elif readiness.zone is ReadinessZone.ORANGE:
        prio = "enhanced"

    return RecoveryProtocol(
        priority_level=prio,  # type: ignore[arg-type]
        active_recovery_advice=advice,
        nutrition_cho_g_per_kg="5-7 g/kg/day",
        nutrition_protein_g_per_kg=(
            "1.7-2.2 g/kg/day" if is_hypertrophy_or_max else "1.2-1.7 g/kg/day"
        ),
        post_workout_timing_note="高消耗/大肌群训练后 45 min 糖原窗口内补充碳水与 ~20g 优质蛋白",
        sleep_target_hours="8-9 h" if prio != "standard" else "7-9 h",
        physical_modalities=modalities,
        contraindications=contras,
    )


def arbitrate(
    profile: AthleteProfile,
    telemetry: DailyTelemetry,
    readiness: ReadinessState,
    env_adj: EnvironmentAdjustment | None = None,
    ctx: ArbitrationContext | None = None,
    *,
    enable_p0: bool = True,
) -> ArbitrationResult:
    """Spec v3.1.0 §9 不可逾越五级优先链仲裁器。

    宿主桥接层通过 ``enable_p0=False`` 运行纯客观 P1–P4 模式，绝不向宿主透出 P0 医疗红线。
    """
    env = env_adj or EnvironmentAdjustment()
    c = ctx or ArbitrationContext()
    notes: list[str] = []
    blocked: list[str] = []
    highest: str = "P4"
    vol_mult = readiness.volume_multiplier
    pace_mult = env.pace_power_multiplier
    allow_stretching = True
    main_cleared = False
    rec_order: str | None = None
    cap = readiness.intensity_cap

    acute_72h = (
        telemetry.acute_soft_tissue_injury_hours_ago is not None
        and telemetry.acute_soft_tissue_injury_hours_ago < 72.0
    )

    # ---- P0：急性伤病与神经红线熔断（enable_p0=True 时激活）----
    if enable_p0 and (
        telemetry.is_ill
        or telemetry.acute_pain_score_0_10 >= 6.0
        or telemetry.nerve_or_pinch_red_flag
        or acute_72h
    ):
        highest = "P0"
        vol_mult = 0.0
        main_cleared = True
        if telemetry.is_ill:
            notes.append("P0 医疗熔断：发烧/全身感染 (is_ill=True)，停止一切训练并建议医学评估")
        if telemetry.acute_pain_score_0_10 >= 6.0:
            notes.append(f"P0 医疗熔断：急性疼痛 {telemetry.acute_pain_score_0_10:.1f}/10 >= 6")
        if telemetry.nerve_or_pinch_red_flag:
            notes.append("P0 HARD_STOP：神经卡压/放射性痛/关节前侧锐夹痛红线，立即停止并医学排查")
        if acute_72h:
            allow_stretching = False
            notes.append(
                "P0 急性软组织损伤 <72h：全局锁死 allow_stretching=False，"
                "切入 P.R.I.N.C.E. 与对侧维持"
            )
        return ArbitrationResult(
            highest_priority="P0",
            volume_multiplier=0.0,
            pace_power_multiplier=pace_mult,
            intensity_cap="REST",
            force_indoor_cardio=env.force_indoor_cardio,
            allow_stretching=allow_stretching,
            blocked_modalities=["ALL"],
            arbitration_notes=notes,
            recovery_protocol=build_recovery_protocol(
                profile, readiness, completed_strength=c.completed_strength_session,
                acute_injury_72h=acute_72h,
                force_mandatory_rest=True,
            ),
            main_blocks_cleared=True,
        )

    # ---- P1：过度训练 / ACWR >= 2.0 / RED (<45) / 低铁蛋白 ----
    p1_hits: list[str] = []
    if readiness.ot_classification in (
        OtClassification.NFOR,
        OtClassification.HIGH_VOLUME_OT,
        OtClassification.HIGH_INTENSITY_OT,
        OtClassification.ENDURANCE_OT,
        OtClassification.OTS,
    ):
        p1_hits.append(f"P1 过度训练拦截：{readiness.ot_classification.value}")
    if c.acwr_ratio is not None and c.acwr_ratio >= 2.00:
        p1_hits.append(f"P1 ACWR 红旗 ({c.acwr_ratio:.2f} >= 2.00)：强制降负荷停训")
    if readiness.zone is ReadinessZone.RED:
        p1_hits.append(f"P1 准备度红灯 ({readiness.score:.1f} < 45)：强制休息")
    if telemetry.ferritin_ng_ml is not None and telemetry.ferritin_ng_ml < 25.0:
        if c.planned_modality in _AEROBIC_MODALITIES:
            p1_hits.append(
                f"P1 低铁蛋白红旗 ({telemetry.ferritin_ng_ml:.1f} < 25 ng/ml)：暂停高强有氧并复查"
            )
        else:
            blocked.append("HIIT")
            notes.append(
                f"低铁蛋白告警 ({telemetry.ferritin_ng_ml:.1f} < 25 ng/ml)："
                "暂停高强有氧并建议复查（力量主块维持，注意疲劳监测）"
            )

    if p1_hits:
        highest = "P1"
        vol_mult = 0.0
        main_cleared = True
        cap = "<= Z1 (<=20 min 放松)"
        notes.extend(p1_hits)
        return ArbitrationResult(
            highest_priority="P1",
            volume_multiplier=0.0,
            pace_power_multiplier=pace_mult,
            intensity_cap=cap,
            force_indoor_cardio=env.force_indoor_cardio,
            allow_stretching=allow_stretching,
            blocked_modalities=["HIIT", "STRENGTH_MAX", "PLYOMETRICS"],
            arbitration_notes=notes,
            recovery_protocol=build_recovery_protocol(
                profile, readiness, completed_strength=c.completed_strength_session,
                force_mandatory_rest=True,
            ),
            main_blocks_cleared=True,
        )

    # ---- P2：急性准备度（ORANGE 45–64 与 YELLOW 65–79 均触发 P2 规范调节）----
    p2_hits: list[str] = []
    if readiness.zone in (ReadinessZone.ORANGE, ReadinessZone.YELLOW):
        p2_hits.append(f"P2 准备度调节 ({readiness.zone.value}, {readiness.score:.1f})")
    if c.acwr_ratio is not None and 1.50 <= c.acwr_ratio < 2.00:
        vol_mult = min(vol_mult, 0.70)
        p2_hits.append(f"P2 ACWR 黄旗预警 ({c.acwr_ratio:.2f} in 1.50-1.99)：容量上限 ×0.70")
    if c.monotony_7d is not None and c.monotony_7d > 2.0:
        vol_mult = min(vol_mult, 0.75)
        p2_hits.append(f"P2 Foster 单一性过高 ({c.monotony_7d:.2f} > 2.0)：强制插休波动")
    if c.resistance_cv_pct is not None and c.resistance_cv_pct < 13.0:
        p2_hits.append(
            f"P2 抗阻负荷单调坍塌 (%CV={c.resistance_cv_pct:.1f}% < 13%)：需切换非线性波浪"
        )
    if c.weekly_load_spike_pct is not None and c.weekly_load_spike_pct > 30.0:
        vol_mult = min(vol_mult, 0.75)
        p2_hits.append(
            f"P2 周负荷增幅悬崖 (+{c.weekly_load_spike_pct:.1f}% > 30%)：强制削减下周增量"
        )
    if env.volume_multiplier < 1.0 or env.force_indoor_cardio or env.warm_up_extension_min > 0:
        vol_mult = min(vol_mult, env.volume_multiplier)
    if env.advisories:
        p2_hits.extend(env.advisories)
    if (
        telemetry.long_haul_flight_in_hours is not None
        and telemetry.long_haul_flight_in_hours < 24.0
    ):
        blocked.extend(["HIIT_TYPE_4", "HIIT_TYPE_5", "STRENGTH_MAX"])
        cap = "<= Z2 低负荷有氧/松解"
        p2_hits.append(
            f"P2 长途飞行前 <24h ({telemetry.long_haul_flight_in_hours:.1f}h)："
            "拦截高神经负荷 HIIT 与极限力量"
        )
    if c.requested_stretch_type is StretchType.BALLISTIC:
        blocked.append("STRETCH_BALLISTIC")
        p2_hits.append("P2 Walker 护栏：全局 BLOCK 弹振拉伸 (ballistic)")
    if c.requested_stretch_type is StretchType.ISOMETRIC:
        if profile.is_adolescent:
            blocked.append("STRETCH_ISOMETRIC")
            p2_hits.append("P2 Walker 护栏：发育期用户全局 BLOCK 等长拉伸 (isometric)")
        elif (
            c.hours_since_same_muscle_isometric is not None
            and c.hours_since_same_muscle_isometric < 48.0
        ):
            blocked.append("STRETCH_ISOMETRIC_48H_COOLDOWN")
            p2_hits.append("P2 Walker 护栏：成人同肌群等长拉伸未满 48h 冷却锁，已拦截")
    eff_mobility_dose: int | None = c.mobility_dose_sec_per_side
    if c.mobility_dose_sec_per_side is not None and c.mobility_dose_sec_per_side < 120:
        eff_mobility_dose = 120
        p2_hits.append(
            f"P2 Starrett 护栏：松解剂量 {c.mobility_dose_sec_per_side}s < 120s，"
            "已强制补足至 >=120s"
        )
    if profile.is_hypermobile:
        blocked.extend(["BANDED_FLOSSING", "JOINT_DISTRACTION", "PASSIVE_END_RANGE_STRETCH"])
        p2_hits.append(
            "P2 Starrett 超活动度护栏：禁用弹力带关节牵引与末端被动拉伸，保留滑动面松解与扭矩稳定"
        )

    if p2_hits:
        highest = "P2"
        notes.extend(p2_hits)

    # ---- P3：同期训练干扰控制 (CR-01 ~ CR-09) ----
    p3_hits: list[str] = []
    if (
        profile.primary_goal in (
            PrimaryGoal.STRENGTH_MAX, PrimaryGoal.HYPERTROPHY, PrimaryGoal.POWER_EXPLOSIVE
        )
        and c.concurrent_endurance_before_strength_hours is not None
        and c.concurrent_endurance_before_strength_hours < 6.0
    ):
        rec_order = "S -> E"
        p3_hits.append(
            f"CR-01/CR-02 同期干扰：力量主目标下 E->S 间隔仅 "
            f"{c.concurrent_endurance_before_strength_hours:.1f}h < 6-8h，"
            "强制改 S -> E 或换低冲击骑行"
        )
    if (
        c.next_heavy_squat_in_hours is not None
        and c.next_heavy_squat_in_hours <= 24.0
        and c.planned_modality is SportModality.RUNNING
        and not c.planned_is_low_intensity
    ):
        blocked.append("RUNNING_HIIT_BEFORE_STRENGTH")
        p3_hits.append(
            "CR-06 力量前 24h 白名单：拦截路跑 HIIT，替换为功率车/滑雪机 Type 1/3 无冲击短中程"
        )
    if (
        (
            (c.hiit_sessions_this_week >= 2 and c.planned_modality is SportModality.HIIT)
            or c.hiit_sessions_this_week > 2
        )
        and profile.primary_goal in (PrimaryGoal.STRENGTH_MAX, PrimaryGoal.HYPERTROPHY)
    ):
        blocked.append("HIIT_OVER_2_PER_WK")
        p3_hits.append("CR-06 力量周期 HIIT 周上限 (<=2 次/周) 已达上限")
    if (
        c.target_race_weeks_away is not None
        and c.target_race_weeks_away <= 10
        and not profile.has_regular_strength_base_8w
        and c.planned_modality is SportModality.STRENGTH
    ):
        blocked.append("NEW_STRENGTH_PLAN_PRE_RACE_10W")
        p3_hits.append(
            "CR-07 赛前 <=10 周无规律力量基础跑者禁新增系统力量计划，仅保留跑姿与柔韧维护"
        )

    if c.weekly_pattern_sets:
        sb = audit_structural_balance_8(
            c.weekly_pattern_sets,
            proximal_hamstring_sets=c.proximal_hamstring_sets,
            distal_hamstring_sets=c.distal_hamstring_sets,
            min_pair_sets=c.min_pair_sets,
        )
        p3_hits.extend(sb.warnings)

    if c.hq_ratio_pct is not None and c.hq_ratio_pct < 60.0:
        p3_hits.append(f"CR-08 H:Q 肌力比 {c.hq_ratio_pct:.1f}% < 60%：强制补强后链离心")
    if c.bilateral_asymmetry_pct is not None and c.bilateral_asymmetry_pct >= 10.0:
        p3_hits.append(
            f"CR-08 双侧肌力不对称 {c.bilateral_asymmetry_pct:.1f}% >= 10%：强制插单侧弱链动作"
        )
    if c.post_strength_cwi_minutes is not None and c.post_strength_cwi_minutes < 5.0:
        blocked.append("POST_STRENGTH_CWI")
        p3_hits.append(
            f"CR-09：力量训练后 {c.post_strength_cwi_minutes:.1f} min (<5 min) "
            "禁用冷水浸泡 (CWI)，避免抑制合成代谢信号"
        )

    if p3_hits:
        if highest == "P4":
            highest = "P3"
        notes.extend(p3_hits)

    if highest == "P4" and not readiness.velocity_drop_triggered:
        vol_mult = 1.0

    return ArbitrationResult(
        highest_priority=highest,  # type: ignore[arg-type]
        volume_multiplier=round(vol_mult, 3),
        pace_power_multiplier=round(pace_mult, 4),
        intensity_cap=cap,
        force_indoor_cardio=env.force_indoor_cardio,
        allow_stretching=allow_stretching,
        blocked_modalities=blocked,
        recommended_order=rec_order,
        arbitration_notes=notes or ["P4 基准：无阻断，按周期计划全量执行"],
        recovery_protocol=build_recovery_protocol(
            profile, readiness, completed_strength=c.completed_strength_session
        ),
        main_blocks_cleared=main_cleared,
        mobility_dose_sec_per_side=eff_mobility_dose,
    )


__all__ = [
    "ArbitrationContext",
    "arbitrate",
    "build_recovery_protocol",
    "check_vbt_stop_set",
    "validate_hiit_control_rules",
]
