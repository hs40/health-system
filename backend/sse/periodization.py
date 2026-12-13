"""周期减量曲线、Daniels 停训留存表、NSCA 增强式门槛与确定性课表生成（纯计算、无 IO）。"""

from __future__ import annotations

import datetime as dt
import hashlib
import math
from dataclasses import dataclass

from sse.arbitration import ArbitrationContext, arbitrate
from sse.environment import evaluate_environment
from sse.readiness import ReadinessContext, assess_readiness
from sse.schemas import (
    AthleteProfile,
    DailyPrescription,
    DailyTelemetry,
    EnvironmentInput,
    PrescribedExercise,
    SportModality,
    TrainingLevel,
)

# Daniels4 Table 9.1 停训天数 VDOT 留存率：(max_days, without_xt, with_lower_xt)
_DANIELS_DETRAINING_TABLE: tuple[tuple[int, float, float], ...] = (
    (5, 1.000, 1.000),
    (10, 0.985, 0.992),
    (14, 0.970, 0.985),
    (21, 0.950, 0.975),
    (28, 0.930, 0.965),
    (42, 0.890, 0.945),
    (56, 0.850, 0.925),
    (71, 0.825, 0.910),
)


def exponential_taper_volume_factor(
    day_index: int,
    taper_days: int,
    *,
    r_min: float = 0.45,
) -> float:
    """Spec v3.1.0 §5.5 赛前指数衰减曲线（T-08）。"""
    if taper_days <= 0:
        return 1.0
    d = max(0, min(int(day_index), int(taper_days)))
    tau = 0.35 * float(taper_days)
    return round(float(r_min) + (1.0 - float(r_min)) * math.exp(-float(d) / tau), 4)


def daniels_detraining_retention(
    days_off: int,
    *,
    has_lower_body_cross_training: bool = False,
) -> float:
    """Daniels Table 9.1 停训 VDOT 留存系数（T-25）。"""
    if days_off >= 72:
        return 0.900 if has_lower_body_cross_training else 0.800
    for max_d, no_xt, with_xt in _DANIELS_DETRAINING_TABLE:
        if days_off <= max_d:
            return with_xt if has_lower_body_cross_training else no_xt
    return 0.900 if has_lower_body_cross_training else 0.800


@dataclass(frozen=True, slots=True)
class PlyoGuardrailResult:
    allow_drop_jump: bool
    max_box_height_cm: int | None
    max_foot_contacts: int
    reasons: list[str]


def check_plyometric_guardrails(profile: AthleteProfile) -> PlyoGuardrailResult:
    """NSCA 增强式 1.5xBW 门槛、>100kg 箱高护栏与触地次数上限（T-15）。"""
    reasons: list[str] = []
    squat_1rm = float(profile.one_rm_estimates_kg.get("back_squat", 0.0) or 0.0)
    bw = float(profile.body_mass_kg)
    allow_dj = (
        profile.training_level in (TrainingLevel.ADVANCED, TrainingLevel.COMPETITIVE)
        and squat_1rm >= 1.5 * bw
    )
    if not allow_dj:
        reasons.append("高强度跳深需要 ADVANCED+ 且深蹲 1RM >= 1.5×BW，已降级为基础跳跃")

    max_box: int | None = 46 if bw > 100.0 else None
    if max_box is not None:
        reasons.append("体重 >100 kg：跳深箱高上限锁定 <=46 cm (18 in)")

    if profile.training_level is TrainingLevel.BEGINNER:
        contacts = 100
    elif profile.training_level is TrainingLevel.INTERMEDIATE:
        contacts = 120
    else:
        contacts = 140
    return PlyoGuardrailResult(
        allow_drop_jump=allow_dj,
        max_box_height_cm=max_box,
        max_foot_contacts=contacts,
        reasons=reasons,
    )


_CATALOG: tuple[dict, ...] = (
    {
        "exercise_id": "bw_pushup",
        "name": "俯卧撑",
        "modality": SportModality.STRENGTH,
        "equipment": "NONE_BODYWEIGHT",
        "contraindicated": ("shoulder_pain",),
    },
    {
        "exercise_id": "bw_glute_bridge",
        "name": "臀桥",
        "modality": SportModality.STRENGTH,
        "equipment": "NONE_BODYWEIGHT",
        "contraindicated": (),
    },
    {
        "exercise_id": "bw_plank",
        "name": "平板支撑",
        "modality": SportModality.STRENGTH,
        "equipment": "NONE_BODYWEIGHT",
        "contraindicated": (),
    },
    {
        "exercise_id": "bw_air_squat",
        "name": "徒手深蹲",
        "modality": SportModality.STRENGTH,
        "equipment": "NONE_BODYWEIGHT",
        "contraindicated": ("knee_pain",),
    },
    {
        "exercise_id": "barbell_back_squat",
        "name": "杠铃深蹲",
        "modality": SportModality.STRENGTH,
        "equipment": "BARBELL",
        "contraindicated": ("knee_pain", "low_back_pain"),
    },
    {
        "exercise_id": "bw_reverse_lunge",
        "name": "徒手后撤箭步蹲",
        "modality": SportModality.STRENGTH,
        "equipment": "NONE_BODYWEIGHT",
        "contraindicated": ("knee_pain",),
    },
)


def generate_daily_prescription(
    profile: AthleteProfile,
    telemetry: DailyTelemetry,
    target_date: dt.date,
    *,
    env_input: EnvironmentInput | None = None,
    readiness_ctx: ReadinessContext | None = None,
    arb_ctx: ArbitrationContext | None = None,
    enable_p0: bool = True,
) -> DailyPrescription:
    """确定性每日处方生成（SHA-256 确定性轮换、器械与伤病过滤、P0-P4 仲裁，T-10）。"""
    env_adj = evaluate_environment(env_input or EnvironmentInput())
    readiness = assess_readiness(telemetry, readiness_ctx)
    arb = arbitrate(
        profile, telemetry, readiness, env_adj, arb_ctx, enable_p0=enable_p0
    )

    if arb.main_blocks_cleared:
        main_blocks: list[PrescribedExercise] = []
        title = "强制恢复日（零主训模块）"
    else:
        inj = set(profile.injury_flags)
        equip = set(profile.available_equipment)
        pool = [
            ex for ex in _CATALOG
            if ex["equipment"] in equip and not (inj & set(ex["contraindicated"]))
        ]
        if not pool:
            pool = [{
                "exercise_id": "mobility_breath",
                "name": "呼吸松解",
                "modality": SportModality.MOBILITY,
            }]
        main_blocks = []
        for idx in range(min(3, len(pool))):
            digest = hashlib.sha256(
                f"{profile.athlete_id}:{target_date.isoformat()}:{idx}".encode()
            ).hexdigest()
            pick = pool[int(digest[:8], 16) % len(pool)]
            main_blocks.append(
                PrescribedExercise(
                    order=idx + 1,
                    exercise_id=pick["exercise_id"],
                    name=pick["name"],
                    modality=pick["modality"],
                    sets=3,
                    reps_or_duration="10 reps",
                    intensity_target=readiness.intensity_anchor,
                    rest_sec=90,
                    rest_type="passive",
                )
            )
        title = "确定性适应训练课"

    return DailyPrescription(
        athlete_id=profile.athlete_id,
        target_date=target_date,
        data_tier_used=readiness.data_tier,
        readiness_score=readiness.score,
        readiness_zone=readiness.zone,
        environment_adjustment=env_adj,
        periodization_phase="PREPARATORY_GPP",
        session_title=title,
        primary_modality=SportModality.STRENGTH if main_blocks else SportModality.MOBILITY,
        estimated_duration_min=0 if arb.main_blocks_cleared else 40,
        target_srpe=0.0 if arb.main_blocks_cleared else 5.0,
        volume_multiplier_applied=arb.volume_multiplier,
        arbitration_notes=arb.arbitration_notes,
        main_blocks=main_blocks,
        recovery_protocol=arb.recovery_protocol,
    )


__all__ = [
    "PlyoGuardrailResult",
    "check_plyometric_guardrails",
    "daniels_detraining_retention",
    "exponential_taper_volume_factor",
    "generate_daily_prescription",
]
