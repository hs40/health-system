"""宿主桥接层（Strangler Fig）：将客观生理/训练/环境记录注入 sse 内核并叠加个人策略。

硬约束：
1. 单用户男性个人化：固定传入 ``sex="male"``，无任何女性/经期字段。
2. 纯客观、零 P0 透出：固定 ``enable_p0=False``，不传主观字段，不消费主观打卡。
3. 叠加 PersonalPolicyOverlay（夜班护栏 / 19:30 力量截止 / 居家无有氧器械 / 5°C 室内偏好）。
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from dataclasses import dataclass, field

from sse.arbitration import ArbitrationContext, arbitrate
from sse.baseline import compute_ln_rmssd
from sse.environment import evaluate_environment
from sse.readiness import ReadinessContext, assess_readiness
from sse.schemas import (
    ArbitrationResult,
    AthleteProfile,
    DailyTelemetry,
    EnvironmentAdjustment,
    EnvironmentInput,
    PrimaryGoal,
    ReadinessState,
    Sex,
    SportModality,
    TrainingLevel,
)

logger = logging.getLogger("hs.services.sse_bridge")


@dataclass(frozen=True, slots=True)
class PersonalPolicyOverlay:
    """个人宿主策略覆盖层（来自 athlete_profile.personal_policy_json）。"""

    night_shift_day0_max_min: int = 45
    strength_cutoff_time: str = "19:30"
    home_no_cardio_machines: bool = True
    outdoor_min_temp_c: float = 5.0

    @classmethod
    def from_json(cls, raw_json: str | None) -> PersonalPolicyOverlay:
        if not raw_json:
            return cls()
        try:
            data = json.loads(raw_json)
        except json.JSONDecodeError:
            return cls()
        if not isinstance(data, dict):
            return cls()
        return cls(
            night_shift_day0_max_min=int(data.get("night_shift_day0_max_min") or 45),
            strength_cutoff_time=str(data.get("strength_cutoff_time") or "19:30"),
            home_no_cardio_machines=bool(data.get("home_no_cardio_machines", True)),
            outdoor_min_temp_c=float(
                data.get("outdoor_min_temp_c")
                if data.get("outdoor_min_temp_c") is not None
                else 5.0
            ),
        )


@dataclass(frozen=True, slots=True)
class HostBridgeDecision:
    readiness: ReadinessState
    environment: EnvironmentAdjustment
    arbitration: ArbitrationResult
    aerobic_acwr: float | None
    strength_acwr: float | None
    force_indoor: bool
    strength_forbidden: bool
    max_duration_min: int | None
    policy_notes: list[str] = field(default_factory=list)


def evaluate_host_arbitration(
    *,
    as_of_date: dt.date,
    age: int = 32,
    body_mass_kg: float = 70.0,
    hr_max_bpm: int = 180,
    hr_rest_bpm: int = 52,
    lthr_bpm: int | None = None,
    hrv_rmssd_ms: float | None = None,
    ln_rmssd_baseline_mean: float | None = None,
    ln_rmssd_baseline_std: float | None = None,
    rhr_bpm: float | None = None,
    rhr_baseline_mean: float | None = None,
    rhr_baseline_std: float | None = None,
    sleep_hours: float | None = None,
    sleep_score: float | None = None,
    body_battery_morning: float | None = None,
    aerobic_acwr: float | None = None,
    strength_acwr: float | None = None,
    monotony_7d: float | None = None,
    resistance_cv_pct: float | None = None,
    weekly_pattern_sets: dict[str, float] | None = None,
    env_input: EnvironmentInput | None = None,
    is_night_shift_today: bool = False,
    is_night_shift_yesterday: bool = False,
    planned_time_hhmm: str | None = None,
    planned_modality: SportModality = SportModality.RUNNING,
    primary_goal: PrimaryGoal = PrimaryGoal.BODY_COMP_HEALTH,
    policy: PersonalPolicyOverlay | None = None,
) -> HostBridgeDecision:
    """调用 ``sse`` 核心引擎（固定 ``sex=male``、``enable_p0=False``、零主观字段）。"""
    pol = policy or PersonalPolicyOverlay()
    profile = AthleteProfile(
        sex=Sex.MALE,
        age=age,
        body_mass_kg=body_mass_kg,
        hr_max_bpm=hr_max_bpm,
        hr_rest_bpm=hr_rest_bpm,
        lthr_bpm=lthr_bpm,
        training_level=TrainingLevel.INTERMEDIATE,
        primary_goal=primary_goal,
        available_equipment=("NONE_BODYWEIGHT", "DUMBBELL", "PULL_UP_BAR"),
    )

    ln_val = compute_ln_rmssd(hrv_rmssd_ms)
    # 仅填充客观生理维度：不传入 wellness / is_ill / acute_pain / nerve_red_flag
    telemetry = DailyTelemetry(
        telemetry_date=as_of_date,
        ln_rmssd=ln_val,
        rmssd_ms=hrv_rmssd_ms,
        rhr_bpm=rhr_bpm,
        sleep_hours=sleep_hours,
        sleep_score=sleep_score,
        body_battery_morning=body_battery_morning,
    )

    # 双轨风控取严者进入仲裁 ACWR 参照
    acwr_candidates = [v for v in (aerobic_acwr, strength_acwr) if v is not None]
    eff_acwr = max(acwr_candidates) if acwr_candidates else None

    rd_ctx = ReadinessContext(
        ln_rmssd_baseline_mean=ln_rmssd_baseline_mean,
        ln_rmssd_baseline_std=ln_rmssd_baseline_std,
        rhr_baseline_mean=rhr_baseline_mean,
        rhr_baseline_std=rhr_baseline_std,
        acwr_ratio=eff_acwr,
        monotony_7d=monotony_7d,
    )
    readiness = assess_readiness(telemetry, rd_ctx)
    env_adj = evaluate_environment(env_input or EnvironmentInput())

    arb_ctx = ArbitrationContext(
        acwr_ratio=eff_acwr,
        monotony_7d=monotony_7d,
        resistance_cv_pct=resistance_cv_pct,
        planned_modality=planned_modality,
        weekly_pattern_sets=dict(weekly_pattern_sets or {}),
    )
    arb = arbitrate(
        profile, telemetry, readiness, env_adj, arb_ctx, enable_p0=False
    )
    if arb.highest_priority == "P0":
        raise RuntimeError("宿主桥接层严禁透出 P0 裁决")

    # 叠加 PersonalPolicyOverlay（个人宿主策略）
    policy_notes: list[str] = []
    force_indoor = bool(env_adj.force_indoor_cardio)
    strength_forbidden = arb.highest_priority == "P1"
    max_dur: int | None = None

    if (
        env_input
        and env_input.ambient_temp_c is not None
        and env_input.ambient_temp_c < pol.outdoor_min_temp_c
    ):
        force_indoor = True
        policy_notes.append(
            f"个人低温偏好：预报/实测气温 {env_input.ambient_temp_c:.1f}°C < "
            f"{pol.outdoor_min_temp_c:.1f}°C，户外跑切换室内"
        )

    if pol.home_no_cardio_machines:
        policy_notes.append("居家无有氧器械约束：室内有氧仅限无器械徒手有氧（禁配跑步机/划船机）")

    if is_night_shift_today:
        max_dur = pol.night_shift_day0_max_min
        policy_notes.append(f"夜班当日护栏：单次时长上限 {max_dur} min，禁止高强力竭")
    if is_night_shift_yesterday:
        strength_forbidden = True
        policy_notes.append("下夜班次日护栏：禁止安排力量训练与高强度课")

    if planned_time_hhmm and planned_time_hhmm >= pol.strength_cutoff_time:
        strength_forbidden = True
        policy_notes.append(
            f"晚间防失眠护栏：计划时段 {planned_time_hhmm} >= {pol.strength_cutoff_time}，禁止力量"
        )

    logger.debug(
        "sse_bridge %s -> prio=%s aer_acwr=%s str_acwr=%s indoor=%s str_forb=%s",
        as_of_date, arb.highest_priority, aerobic_acwr, strength_acwr,
        force_indoor, strength_forbidden,
    )
    return HostBridgeDecision(
        readiness=readiness,
        environment=env_adj,
        arbitration=arb,
        aerobic_acwr=aerobic_acwr,
        strength_acwr=strength_acwr,
        force_indoor=force_indoor,
        strength_forbidden=strength_forbidden,
        max_duration_min=max_dur,
        policy_notes=policy_notes,
    )


__all__ = [
    "HostBridgeDecision",
    "PersonalPolicyOverlay",
    "evaluate_host_arbitration",
]
