"""周期减量曲线、Daniels 停训留存表、NSCA 增强式门槛与确定性课表生成（纯计算、无 IO）。"""

from __future__ import annotations

import datetime as dt
import hashlib
import math
from dataclasses import dataclass
from enum import StrEnum

from sse._catalog_loader import load_catalog
from sse.arbitration import ArbitrationContext, arbitrate
from sse.environment import evaluate_environment
from sse.load.strength import audit_structural_balance_8
from sse.readiness import ReadinessContext, assess_readiness
from sse.schemas import (
    AthleteProfile,
    DailyPrescription,
    DailyTelemetry,
    EnvironmentInput,
    PrescribedExercise,
    PrimaryGoal,
    SportModality,
    TrainingLevel,
)


class MacrocycleType(StrEnum):
    MONO = "monocycle"
    BI = "bi_cycle"
    TRI = "tri_cycle"
    ROLLING_12W = "rolling_12w"


class PeriodizationPhase(StrEnum):
    PREPARATORY_GPP = "PREPARATORY_GPP"
    PREPARATORY_SPP = "PREPARATORY_SPP"
    PRE_COMPETITIVE = "PRE_COMPETITIVE"
    COMPETITIVE_TAPER = "COMPETITIVE_TAPER"
    TRANSITION = "TRANSITION"


class MesocycleWave(StrEnum):
    STEP_3_1 = "step_3_1"
    STEP_2_1 = "step_2_1"
    STEP_4_1 = "step_4_1"
    FLAT_2_1 = "flat_2_1"


class SpstLoadTier(StrEnum):
    VL = "VL"
    L = "L"
    M = "M"
    H = "H"
    VH = "VH"
    P = "P"


class StrengthPhase(StrEnum):
    AA = "AA"
    HYPERTROPHY = "HYPERTROPHY"
    MXS = "MXS"
    POWER_ME = "POWER_ME"
    MAINTENANCE = "MAINTENANCE"
    CESSATION = "CESSATION"


MESOCYCLE_WAVE_MULTIPLIERS: dict[MesocycleWave, tuple[float, ...]] = {
    MesocycleWave.STEP_3_1: (0.85, 0.95, 1.05, 0.65),
    MesocycleWave.STEP_2_1: (0.90, 1.05, 0.65),
    MesocycleWave.STEP_4_1: (0.85, 0.92, 1.00, 1.08, 0.65),
    MesocycleWave.FLAT_2_1: (1.00, 1.00, 0.65),
}

SPST_TABLE_5_2_RATIOS: dict[SpstLoadTier, tuple[float, float]] = {
    SpstLoadTier.VL: (0.40, 0.55),
    SpstLoadTier.L: (0.55, 0.68),
    SpstLoadTier.M: (0.68, 0.78),
    SpstLoadTier.H: (0.78, 0.88),
    SpstLoadTier.VH: (0.88, 0.95),
    SpstLoadTier.P: (0.95, 1.00),
}

_STRENGTH_PHASE_PRESETS: dict[StrengthPhase, dict[str, object]] = {
    StrengthPhase.AA: {
        "intensity_1rm_pct": (40, 65), "reps": (10, 15), "sets": (2, 3), "rest_sec": (60, 90),
    },
    StrengthPhase.HYPERTROPHY: {
        "intensity_1rm_pct": (65, 80), "reps": (6, 12), "sets": (3, 5), "rest_sec": (60, 120),
    },
    StrengthPhase.MXS: {
        "intensity_1rm_pct": (80, 92), "reps": (1, 6), "sets": (3, 5), "rest_sec": (180, 300),
    },
    StrengthPhase.POWER_ME: {
        "intensity_1rm_pct": (30, 67), "reps": (1, 25), "sets": (3, 5), "rest_sec": (30, 300),
    },
    StrengthPhase.MAINTENANCE: {
        "intensity_1rm_pct": (80, 90), "reps": (1, 6), "sets": (2, 4), "rest_sec": (150, 240),
    },
    StrengthPhase.CESSATION: {
        "intensity_1rm_pct": (0, 0), "reps": (0, 0), "sets": (0, 0), "rest_sec": (0, 0),
    },
}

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


_ISOMETRIC_KWS = ("plank", "isohold", "l_sit", "hold", "支撑", "静力")


def _is_isometric_exercise(exercise_id: str, name: str) -> bool:
    low = f"{exercise_id} {name}".lower()
    return any(kw in low for kw in _ISOMETRIC_KWS)


def _infer_contraindicated(ex_id: str, pattern_8: str) -> tuple[str, ...]:
    low_id = ex_id.lower()
    if pattern_8 == "knee_dominant" or "squat" in low_id or "lunge" in low_id:
        return ("knee_pain",)
    if pattern_8 in ("horizontal_push", "vertical_push") or "push_up" in low_id or "dip" in low_id:
        return ("shoulder_pain",)
    if pattern_8 == "hip_dominant" or "back_extension" in low_id:
        return ("low_back_pain",)
    return ()


def _load_merged_catalog() -> list[dict]:
    merged: list[dict] = [dict(ex) for ex in _CATALOG]
    seen = {ex["exercise_id"] for ex in merged}
    cat = load_catalog("core_exercises_80")
    for item in cat.get("exercises", []):
        ex_id = str(item.get("exercise_id") or "")
        if not ex_id or ex_id in seen or item.get("blacklisted"):
            continue
        seen.add(ex_id)
        mod_raw = str(item.get("modality") or "STRENGTH").upper()
        modality = SportModality.MOBILITY if mod_raw == "MOBILITY" else SportModality.STRENGTH
        merged.append({
            "exercise_id": ex_id,
            "name": str(item.get("name_zh") or item.get("name_en") or ex_id),
            "modality": modality,
            "equipment": str(item.get("equipment") or "NONE_BODYWEIGHT"),
            "contraindicated": _infer_contraindicated(
                ex_id, str(item.get("movement_pattern_8") or "")
            ),
        })
    return merged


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
    """确定性每日处方生成（SHA-256 确定性无放回轮换、词库与伤病过滤、P0-P4 仲裁，T-10）。"""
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
        strength_blocked = any(
            m in ("NEW_STRENGTH_PLAN_PRE_RACE_10W", "STRENGTH_MAX", "STRENGTH")
            for m in arb.blocked_modalities
        )
        pool = [
            ex for ex in _load_merged_catalog()
            if ex["equipment"] in equip
            and not (inj & set(ex["contraindicated"]))
            and not (strength_blocked and ex["modality"] is SportModality.STRENGTH)
        ]
        if not pool:
            pool = [{
                "exercise_id": "mobility_breath",
                "name": "呼吸松解",
                "modality": SportModality.MOBILITY,
            }]
        scaled_sets = max(1, round(3 * arb.volume_multiplier))
        remaining = list(pool)
        main_blocks = []
        for idx in range(min(3, len(pool))):
            digest = hashlib.sha256(
                f"{profile.athlete_id}:{target_date.isoformat()}:{idx}".encode()
            ).hexdigest()
            pick = remaining.pop(int(digest[:8], 16) % len(remaining))
            is_iso = _is_isometric_exercise(pick["exercise_id"], pick["name"])
            main_blocks.append(
                PrescribedExercise(
                    order=idx + 1,
                    exercise_id=pick["exercise_id"],
                    name=pick["name"],
                    modality=pick["modality"],
                    sets=scaled_sets,
                    reps_or_duration="45s hold" if is_iso else "10 reps",
                    intensity_target=readiness.intensity_anchor,
                    rest_sec=90,
                    rest_type="passive",
                )
            )
        title = "确定性适应训练课"

    primary_mod = (
        main_blocks[0].modality if main_blocks else SportModality.MOBILITY
    )
    est_min = 0 if arb.main_blocks_cleared else max(1, round(40 * arb.volume_multiplier))

    return DailyPrescription(
        athlete_id=profile.athlete_id,
        target_date=target_date,
        data_tier_used=readiness.data_tier,
        readiness_score=readiness.score,
        readiness_zone=readiness.zone,
        environment_adjustment=env_adj,
        periodization_phase="PREPARATORY_GPP",
        session_title=title,
        primary_modality=primary_mod,
        estimated_duration_min=est_min,
        target_srpe=0.0 if arb.main_blocks_cleared else 5.0,
        volume_multiplier_applied=arb.volume_multiplier,
        arbitration_notes=arb.arbitration_notes,
        main_blocks=main_blocks,
        recovery_protocol=arb.recovery_protocol,
    )


@dataclass(frozen=True, slots=True)
class MacrocycleWeekSpec:
    week_index: int
    cycle_index: int
    phase: PeriodizationPhase
    wave: MesocycleWave
    load_multiplier: float
    is_deload: bool


@dataclass(frozen=True, slots=True)
class MarathonTaperPlan:
    week_minus_3_factor: float
    week_minus_2_factor: float
    week_minus_1_factor: float
    last_key_workout_days_before: int
    dress_rehearsal_days_before: int
    dress_rehearsal_km: float
    plews_primer_days_before: int | None
    plews_primer_protocol: str | None
    daily_factors_14d: list[float]


@dataclass(frozen=True, slots=True)
class StrengthPhaseStep:
    phase: StrengthPhase
    weeks: int
    intensity_1rm_pct: tuple[int, int]
    reps: tuple[int, int]
    sets: tuple[int, int]
    rest_sec: tuple[int, int]
    sessions_per_week_range: tuple[int, int]


@dataclass(frozen=True, slots=True)
class ConcurrencyPlanAudit:
    violations: list[str]
    hard_blocks: list[str]
    advisories: list[str]
    weekly_spike_pct: float | None
    is_weekly_spike_cliff: bool


def mesocycle_wave_factors(wave: MesocycleWave, num_weeks: int) -> list[float]:
    """生成中周期负荷波浪乘数序列（2:1 / 3:1 / 4:1 / Flat 2:1）。"""
    pattern = MESOCYCLE_WAVE_MULTIPLIERS[wave]
    return [pattern[i % len(pattern)] for i in range(max(0, int(num_weeks)))]


def plan_spst_nonlinear_week(sessions_per_week: int) -> list[SpstLoadTier]:
    """SPST Table 5.2 六级非线性负荷交错序列（防止连续同强度平推）。"""
    n = max(1, min(7, int(sessions_per_week)))
    sequence = (
        SpstLoadTier.H,
        SpstLoadTier.L,
        SpstLoadTier.M,
        SpstLoadTier.VL,
        SpstLoadTier.VH,
        SpstLoadTier.L,
        SpstLoadTier.P,
    )
    return list(sequence[:n])


def _phase_for_cycle_pos(pos: int, cycle_len: int) -> PeriodizationPhase:
    if cycle_len <= 1:
        return PeriodizationPhase.COMPETITIVE_TAPER
    ratio = pos / float(max(1, cycle_len - 1))
    if pos == cycle_len - 1 and cycle_len >= 6:
        return PeriodizationPhase.TRANSITION
    if ratio >= 0.80:
        return PeriodizationPhase.COMPETITIVE_TAPER
    if ratio >= 0.60:
        return PeriodizationPhase.PRE_COMPETITIVE
    if ratio >= 0.30:
        return PeriodizationPhase.PREPARATORY_SPP
    return PeriodizationPhase.PREPARATORY_GPP


def build_macrocycle_plan(
    total_weeks: int,
    *,
    macrocycle_type: MacrocycleType = MacrocycleType.MONO,
    wave: MesocycleWave = MesocycleWave.STEP_3_1,
) -> list[MacrocycleWeekSpec]:
    """构建 Mono/Bi/Tri-cycle 或 12+1 滚动大周期拓扑（Spec v3.1.0 §5.1-5.2）。"""
    n_weeks = max(1, int(total_weeks))
    n_cycles = {
        MacrocycleType.MONO: 1,
        MacrocycleType.BI: 2,
        MacrocycleType.TRI: 3,
        MacrocycleType.ROLLING_12W: 1,
    }[macrocycle_type]
    pattern = MESOCYCLE_WAVE_MULTIPLIERS[wave]
    out: list[MacrocycleWeekSpec] = []
    for i in range(n_weeks):
        if macrocycle_type is MacrocycleType.ROLLING_12W:
            c_idx = i // 13
            pos = i % 13
            phase = (
                PeriodizationPhase.TRANSITION
                if pos == 12
                else _phase_for_cycle_pos(pos, 12)
            )
        else:
            c_idx = min(n_cycles - 1, (i * n_cycles) // n_weeks)
            c_start = (c_idx * n_weeks) // n_cycles
            c_end = ((c_idx + 1) * n_weeks) // n_cycles
            c_len = max(1, c_end - c_start)
            pos = i - c_start
            phase = _phase_for_cycle_pos(pos, c_len)
        lf = pattern[pos % len(pattern)]
        is_deload = lf <= 0.70 or phase in (
            PeriodizationPhase.COMPETITIVE_TAPER,
            PeriodizationPhase.TRANSITION,
        )
        if phase is PeriodizationPhase.COMPETITIVE_TAPER:
            lf = round(min(lf, 0.65), 2)
        elif phase is PeriodizationPhase.TRANSITION:
            lf = 0.50
        out.append(
            MacrocycleWeekSpec(
                week_index=i + 1,
                cycle_index=c_idx + 1,
                phase=phase,
                wave=wave,
                load_multiplier=lf,
                is_deload=is_deload,
            )
        )
    return out


def build_marathon_3w_taper(
    *,
    taper_days: int = 21,
    include_plews_primer: bool = True,
) -> MarathonTaperPlan:
    """马拉松 3 周减量模板（Pfitzinger/Hansons + D-10 SOS 封口 + D-4 彩排 + D-2 Plews）。"""
    d_total = max(7, min(21, int(taper_days)))
    daily_14 = [exponential_taper_volume_factor(d, d_total, r_min=0.45) for d in range(15)]
    return MarathonTaperPlan(
        week_minus_3_factor=0.775,
        week_minus_2_factor=0.60,
        week_minus_1_factor=0.40 if d_total >= 14 else 0.45,
        last_key_workout_days_before=10,
        dress_rehearsal_days_before=4,
        dress_rehearsal_km=3.5,
        plews_primer_days_before=2 if include_plews_primer else None,
        plews_primer_protocol="3 × 3 min @ 102% CP (充分组休)" if include_plews_primer else None,
        daily_factors_14d=daily_14,
    )


def build_strength_periodization_plan(
    level: TrainingLevel,
    *,
    goal: PrimaryGoal = PrimaryGoal.STRENGTH_MAX,
    target_race_days_away: int | None = None,
) -> list[StrengthPhaseStep]:
    """能力发展严格序列（AA -> 肌肥大 -> MxS -> 转化 Power/ME -> 维持 -> 赛前 5-7 天停力）。"""
    freq_map = {
        TrainingLevel.BEGINNER: (2, 3),
        TrainingLevel.INTERMEDIATE: (3, 4),
        TrainingLevel.ADVANCED: (4, 6),
        TrainingLevel.COMPETITIVE: (4, 6),
    }
    freq = freq_map[level]
    aa_weeks = (
        10 if level is TrainingLevel.BEGINNER
        else (4 if level is TrainingLevel.INTERMEDIATE else 3)
    )
    steps = [
        StrengthPhaseStep(
            phase=StrengthPhase.AA,
            weeks=aa_weeks,
            intensity_1rm_pct=_STRENGTH_PHASE_PRESETS[StrengthPhase.AA]["intensity_1rm_pct"],  # type: ignore[arg-type]
            reps=_STRENGTH_PHASE_PRESETS[StrengthPhase.AA]["reps"],  # type: ignore[arg-type]
            sets=_STRENGTH_PHASE_PRESETS[StrengthPhase.AA]["sets"],  # type: ignore[arg-type]
            rest_sec=_STRENGTH_PHASE_PRESETS[StrengthPhase.AA]["rest_sec"],  # type: ignore[arg-type]
            sessions_per_week_range=freq,
        ),
        StrengthPhaseStep(
            phase=StrengthPhase.HYPERTROPHY,
            weeks=5,
            intensity_1rm_pct=_STRENGTH_PHASE_PRESETS[StrengthPhase.HYPERTROPHY]["intensity_1rm_pct"],  # type: ignore[arg-type]
            reps=_STRENGTH_PHASE_PRESETS[StrengthPhase.HYPERTROPHY]["reps"],  # type: ignore[arg-type]
            sets=_STRENGTH_PHASE_PRESETS[StrengthPhase.HYPERTROPHY]["sets"],  # type: ignore[arg-type]
            rest_sec=_STRENGTH_PHASE_PRESETS[StrengthPhase.HYPERTROPHY]["rest_sec"],  # type: ignore[arg-type]
            sessions_per_week_range=freq,
        ),
        StrengthPhaseStep(
            phase=StrengthPhase.MXS,
            weeks=6,
            intensity_1rm_pct=_STRENGTH_PHASE_PRESETS[StrengthPhase.MXS]["intensity_1rm_pct"],  # type: ignore[arg-type]
            reps=_STRENGTH_PHASE_PRESETS[StrengthPhase.MXS]["reps"],  # type: ignore[arg-type]
            sets=_STRENGTH_PHASE_PRESETS[StrengthPhase.MXS]["sets"],  # type: ignore[arg-type]
            rest_sec=_STRENGTH_PHASE_PRESETS[StrengthPhase.MXS]["rest_sec"],  # type: ignore[arg-type]
            sessions_per_week_range=freq,
        ),
        StrengthPhaseStep(
            phase=StrengthPhase.POWER_ME,
            weeks=4,
            intensity_1rm_pct=(30, 60) if goal is PrimaryGoal.POWER_EXPLOSIVE else (50, 67),
            reps=(1, 5) if goal is PrimaryGoal.POWER_EXPLOSIVE else (12, 25),
            sets=(3, 5),
            rest_sec=(180, 300) if goal is PrimaryGoal.POWER_EXPLOSIVE else (30, 60),
            sessions_per_week_range=freq,
        ),
        StrengthPhaseStep(
            phase=StrengthPhase.MAINTENANCE,
            weeks=2,
            intensity_1rm_pct=_STRENGTH_PHASE_PRESETS[StrengthPhase.MAINTENANCE]["intensity_1rm_pct"],  # type: ignore[arg-type]
            reps=_STRENGTH_PHASE_PRESETS[StrengthPhase.MAINTENANCE]["reps"],  # type: ignore[arg-type]
            sets=_STRENGTH_PHASE_PRESETS[StrengthPhase.MAINTENANCE]["sets"],  # type: ignore[arg-type]
            rest_sec=_STRENGTH_PHASE_PRESETS[StrengthPhase.MAINTENANCE]["rest_sec"],  # type: ignore[arg-type]
            sessions_per_week_range=(1, 2),
        ),
    ]
    if target_race_days_away is not None and target_race_days_away <= 7:
        steps.append(
            StrengthPhaseStep(
                phase=StrengthPhase.CESSATION,
                weeks=1,
                intensity_1rm_pct=(0, 0),
                reps=(0, 0),
                sets=(0, 0),
                rest_sec=(0, 0),
                sessions_per_week_range=(0, 0),
            )
        )
    return steps


def check_weekly_volume_spike(
    prev_week_load: float | None,
    curr_week_load: float | None,
    *,
    cliff_pct: float = 30.0,
) -> tuple[float | None, bool]:
    """检测周负荷增幅是否突破伤病悬崖（>30%）。"""
    if prev_week_load is None or curr_week_load is None or prev_week_load <= 0.0:
        return None, False
    spike = (float(curr_week_load) - float(prev_week_load)) / float(prev_week_load) * 100.0
    return round(spike, 2), spike > cliff_pct


def audit_concurrent_plan(
    *,
    primary_goal: PrimaryGoal = PrimaryGoal.BODY_COMP_HEALTH,
    high_impact_endurance_per_week: int = 0,
    hiit_per_week: int = 0,
    endurance_before_strength_hours: float | None = None,
    strength_before_hard_endurance_hours: float | None = None,
    has_running_hiit_within_24h_before_strength: bool = False,
    target_race_weeks_away: int | None = None,
    has_regular_strength_base_8w: bool = True,
    adding_new_strength_program: bool = False,
    weekly_pattern_sets: dict[str, float] | None = None,
    proximal_hamstring_sets: float = 0.0,
    distal_hamstring_sets: float = 0.0,
    post_strength_cwi_minutes: float | None = None,
    prev_week_load: float | None = None,
    curr_week_load: float | None = None,
) -> ConcurrencyPlanAudit:
    """CR-01~CR-09 同期训练干扰与 >30% 周增幅伤病悬崖综合审计。"""
    violations: list[str] = []
    hard_blocks: list[str] = []
    advisories: list[str] = []

    is_strength_focus = primary_goal in (
        PrimaryGoal.STRENGTH_MAX,
        PrimaryGoal.HYPERTROPHY,
        PrimaryGoal.POWER_EXPLOSIVE,
    )
    if is_strength_focus:
        advisories.append(
            "CR-01/CR-04：力量主目标推荐优先 S→E 排序，高离心跑优先低冲击模态（≤30–40 min）"
        )
    elif primary_goal is PrimaryGoal.ENDURANCE_PERFORMANCE:
        advisories.append("CR-01：耐力主目标推荐优先 E→S 或分日执行")

    if (
        endurance_before_strength_hours is not None
        and endurance_before_strength_hours < 6.0
        and is_strength_focus
    ):
        violations.append(
            f"CR-02：E→S 间隔 {endurance_before_strength_hours:.1f}h < 6–8h，"
            "同肌群下肢力量应切上肢/核心或容量降权 20%"
        )

    if (
        strength_before_hard_endurance_hours is not None
        and strength_before_hard_endurance_hours < 24.0
    ):
        hard_blocks.append(
            f"CR-03：下肢大重量力量后 {strength_before_hard_endurance_hours:.1f}h < 24h，"
            "严禁高强 Z4/Z5 关键耐力课（仅允许 Z1–Z2 低强）"
        )

    if is_strength_focus and high_impact_endurance_per_week > 2:
        violations.append(
            f"CR-05：力量主目标周高冲击有氧 {high_impact_endurance_per_week} 次 > 2 次/周"
        )

    if has_running_hiit_within_24h_before_strength:
        hard_blocks.append(
            "CR-06：力量课前 24h 禁止路跑 HIIT/SIT，仅允许 Type 1/3 无冲击短中程"
        )
    if hiit_per_week > 2:
        violations.append(f"CR-06：本周高神经负荷 HIIT {hiit_per_week} 次 > 2 次/周")

    if (
        target_race_weeks_away is not None
        and target_race_weeks_away <= 10
        and not has_regular_strength_base_8w
        and adding_new_strength_program
    ):
        hard_blocks.append(
            f"CR-07：赛前 {target_race_weeks_away} 周（≤10周）且无 8 周力量基础，"
            "禁止新增系统力量计划"
        )

    if weekly_pattern_sets:
        sb = audit_structural_balance_8(
            weekly_pattern_sets,
            proximal_hamstring_sets=proximal_hamstring_sets,
            distal_hamstring_sets=distal_hamstring_sets,
        )
        violations.extend(sb.warnings)

    if (
        post_strength_cwi_minutes is not None
        and post_strength_cwi_minutes < 5.0
    ):
        hard_blocks.append(
            f"CR-09：力量后 {post_strength_cwi_minutes:.1f} min < 5 min 禁用冷水浸泡（CWI），"
            "并须在 45 min 内协同补给"
        )

    spike_pct, is_cliff = check_weekly_volume_spike(prev_week_load, curr_week_load)
    if is_cliff and spike_pct is not None:
        hard_blocks.append(
            f"周负荷增幅悬崖：+{spike_pct:.1f}% > 30%，触发强制伤病阻断"
        )

    return ConcurrencyPlanAudit(
        violations=violations,
        hard_blocks=hard_blocks,
        advisories=advisories,
        weekly_spike_pct=spike_pct,
        is_weekly_spike_cliff=is_cliff,
    )


__all__ = [
    "MESOCYCLE_WAVE_MULTIPLIERS",
    "SPST_TABLE_5_2_RATIOS",
    "ConcurrencyPlanAudit",
    "MacrocycleType",
    "MacrocycleWeekSpec",
    "MarathonTaperPlan",
    "MesocycleWave",
    "PeriodizationPhase",
    "PlyoGuardrailResult",
    "SpstLoadTier",
    "StrengthPhase",
    "StrengthPhaseStep",
    "audit_concurrent_plan",
    "build_macrocycle_plan",
    "build_marathon_3w_taper",
    "build_strength_periodization_plan",
    "check_plyometric_guardrails",
    "check_weekly_volume_spike",
    "daniels_detraining_retention",
    "exponential_taper_volume_factor",
    "generate_daily_prescription",
    "mesocycle_wave_factors",
    "plan_spst_nonlinear_week",
]
