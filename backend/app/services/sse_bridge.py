"""宿主桥接层（Strangler Fig）：将客观生理/训练/环境记录注入 sse 内核并叠加个人策略。

硬约束：
1. 单用户男性个人化：固定传入 ``sex="male"``，无任何女性/经期字段。
2. 纯客观、零 P0 透出：固定 ``enable_p0=False``，不传主观字段，不消费主观打卡。
3. 叠加 PersonalPolicyOverlay（夜班 / 居家无器械 / 5°C 室内；19:30 仅作软提醒）。
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from dataclasses import dataclass, field
from typing import Any

from sqlmodel import Session

from app.config import Settings
from app.schemas.enums import PriorityLevel
from app.services.reports.lifestyle_context import load_daily_lifestyle
from app.storage.config_store import effective_training_profile, get_latest_athlete_profile
from app.storage.derived_store import all_latest_baselines, load_acwr, load_range
from app.storage.environment_store import get_environment
from app.storage.standard_store import get_standard, load_standard_range
from sse.arbitration import ArbitrationContext, arbitrate
from sse.baseline import compute_ln_rmssd, compute_ln_rmssd_rr_ratio, z_score
from sse.environment import evaluate_environment
from sse.readiness import ReadinessContext, assess_readiness
from sse.schemas import (
    ArbitrationResult,
    AthleteProfile,
    DailyTelemetry,
    DataTier,
    EnvironmentAdjustment,
    EnvironmentInput,
    PrimaryGoal,
    ReadinessState,
    ReadinessZone,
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
    ln_rmssd: float | None = None
    ln_rmssd_rr_ratio: float | None = None
    ln_rmssd_rr_ratio_baseline_mean: float | None = None
    in_activity_env: dict[str, Any] | None = None
    policy_notes: list[str] = field(default_factory=list)
    host_priority: PriorityLevel = PriorityLevel.MAINTAIN
    progress_eligible: bool = False
    concurrent_guardrails: list[str] = field(default_factory=list)
    acute_redline_triggers: list[str] = field(default_factory=list)


def evaluate_host_arbitration(
    *,
    as_of_date: dt.date,
    age: int = 32,
    body_mass_kg: float = 70.0,
    hr_max_bpm: int = 180,
    hr_rest_bpm: int = 52,
    lthr_bpm: int | None = None,
    hrv_rmssd_ms: float | None = None,
    hrv_low_upper: float | None = None,
    ln_rmssd_baseline_mean: float | None = None,
    ln_rmssd_baseline_std: float | None = None,
    ln_rmssd_rr_ratio_baseline_mean: float | None = None,
    rhr_bpm: float | None = None,
    rhr_baseline_mean: float | None = None,
    rhr_baseline_std: float | None = None,
    rhr_is_14d_low: bool = False,
    consecutive_rhr_elevated_days: int = 0,
    sleep_hours: float | None = None,
    sleep_score: float | None = None,
    body_battery_morning: float | None = None,
    aerobic_acwr: float | None = None,
    strength_acwr: float | None = None,
    monotony_7d: float | None = None,
    resistance_cv_pct: float | None = None,
    weekly_pattern_sets: dict[str, float] | None = None,
    min_pair_sets: float = 0.0,
    env_input: EnvironmentInput | None = None,
    in_activity_env: dict[str, Any] | None = None,
    is_night_shift_today: bool = False,
    is_night_shift_yesterday: bool = False,
    alcohol_prev: bool = False,
    spo2_lowest: int | None = None,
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
    ln_rr_val = compute_ln_rmssd_rr_ratio(hrv_rmssd_ms, rhr_bpm)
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
        rhr_is_14d_low=rhr_is_14d_low,
        acwr_ratio=eff_acwr,
        monotony_7d=monotony_7d,
        altitude_m=float(env_input.altitude_m) if env_input else 0.0,
        consecutive_rhr_elevated_days=consecutive_rhr_elevated_days,
    )
    readiness = assess_readiness(telemetry, rd_ctx)
    env_adj = evaluate_environment(env_input or EnvironmentInput())

    arb_ctx = ArbitrationContext(
        acwr_ratio=eff_acwr,
        monotony_7d=monotony_7d,
        resistance_cv_pct=resistance_cv_pct,
        planned_modality=planned_modality,
        weekly_pattern_sets=dict(weekly_pattern_sets or {}),
        min_pair_sets=min_pair_sets,
    )
    arb = arbitrate(
        profile, telemetry, readiness, env_adj, arb_ctx, enable_p0=False
    )
    if arb.highest_priority == "P0":
        raise RuntimeError("宿主桥接层严禁透出 P0 裁决")

    # ---- 单维度急性红线兜底（防高加权分稀释单项崩盘，含 Rountree 复合判据）----
    acute_redlines: list[str] = []
    if sleep_hours is not None and sleep_hours < 5.0:
        acute_redlines.append(f"ACUTE-SLEEP-HOURS ({sleep_hours:.2f}h < 5.0h)")
    if sleep_score is not None and sleep_score < 50:
        acute_redlines.append(f"ACUTE-SLEEP-SCORE ({sleep_score:.0f} < 50)")
    if body_battery_morning is not None and body_battery_morning < 35:
        acute_redlines.append(f"ACUTE-BODY-BATTERY ({body_battery_morning:.0f} < 35)")

    rhr_delta = (
        float(rhr_bpm - rhr_baseline_mean)
        if (rhr_bpm is not None and rhr_baseline_mean is not None)
        else None
    )
    ln_z = (
        z_score(
            ln_val,
            ln_rmssd_baseline_mean,
            ln_rmssd_baseline_std or 0.15,
            lower_is_better=False,
            std_floor=0.05,
        )
        if (ln_val is not None and ln_rmssd_baseline_mean is not None)
        else None
    )
    if rhr_delta is not None and rhr_delta >= 10.0:
        acute_redlines.append(f"ACUTE-RHR-SPIKE (+{rhr_delta:.1f} >= +10 bpm)")
    elif rhr_delta is not None and rhr_delta >= 5.0 and (
        (hrv_rmssd_ms is not None and hrv_low_upper is not None and hrv_rmssd_ms < hrv_low_upper)
        or (ln_z is not None and ln_z < -1.5)
    ):
        acute_redlines.append(
            f"ACUTE-ROUNTREE-RHR-HRV (RHR +{rhr_delta:.1f} >= +5 bpm 且 HRV 偏低)"
        )

    # ---- 宿主 PriorityLevel 严格映射（与 sse P3 CR 解耦）----
    concurrent_guardrails = [n for n in arb.arbitration_notes if n.startswith("CR-")]
    has_wearable = readiness.data_tier is not DataTier.TIER_0_SUBJECTIVE_ONLY
    spo2_low = spo2_lowest is not None and spo2_lowest < 80
    progress_eligible = False

    if arb.highest_priority == "P1" or acute_redlines:
        host_prio = PriorityLevel.REST
    elif (
        readiness.zone is ReadinessZone.ORANGE
        or (eff_acwr is not None and 1.50 <= eff_acwr < 2.00)
        or (monotony_7d is not None and monotony_7d > 2.0)
        or env_adj.volume_multiplier < 1.0
    ):
        host_prio = PriorityLevel.REDUCE
    elif (
        has_wearable
        and readiness.zone is ReadinessZone.GREEN
        and not readiness.parasympathetic_saturation
        and not is_night_shift_today
        and not is_night_shift_yesterday
        and not alcohol_prev
        and not spo2_low
        and (aerobic_acwr is None or 0.80 <= aerobic_acwr <= 1.30)
        and (strength_acwr is None or strength_acwr <= 1.30)
    ):
        host_prio = PriorityLevel.PROGRESS
        progress_eligible = True
    else:
        # 宿主策略下沉：YELLOW (65–79) 与未达进阶条件的 GREEN 均维持原计划（不强行降量）
        host_prio = PriorityLevel.MAINTAIN
        if (
            readiness.zone is ReadinessZone.YELLOW
            and not readiness.velocity_drop_triggered
            and arb.highest_priority == "P2"
        ):
            arb = arb.model_copy(update={"volume_multiplier": 1.0})

    # 叠加 PersonalPolicyOverlay（个人宿主策略）
    policy_notes: list[str] = []
    if alcohol_prev:
        policy_notes.append("昨日饮酒恢复观察（alcohol_prev=True）：关闭 P3 进阶通道")
    if spo2_low:
        policy_notes.append(f"夜间最低血氧 {spo2_lowest}% (<80%)：关闭 P3 进阶并建议保守恢复")
    force_indoor = bool(env_adj.force_indoor_cardio)
    strength_forbidden = host_prio is PriorityLevel.REST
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

    # 19:30 移出硬护栏，仅当显式传入晚间时段作记录/软提醒时保留提示而不阻断力量
    if planned_time_hhmm and planned_time_hhmm >= pol.strength_cutoff_time:
        policy_notes.append(
            f"生活建议：计划时段 {planned_time_hhmm} 晚于 {pol.strength_cutoff_time}，"
            "日常可尽量提前完成力量训练以减少睡前交感兴奋"
        )

    logger.debug(
        "sse_bridge %s -> host=%s sse=%s aer_acwr=%s str_acwr=%s indoor=%s str_forb=%s",
        as_of_date, host_prio.value, arb.highest_priority, aerobic_acwr, strength_acwr,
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
        ln_rmssd=round(ln_val, 4) if ln_val is not None else None,
        ln_rmssd_rr_ratio=round(ln_rr_val, 4) if ln_rr_val is not None else None,
        ln_rmssd_rr_ratio_baseline_mean=ln_rmssd_rr_ratio_baseline_mean,
        in_activity_env=in_activity_env,
        policy_notes=policy_notes,
        host_priority=host_prio,
        progress_eligible=progress_eligible,
        concurrent_guardrails=concurrent_guardrails,
        acute_redline_triggers=acute_redlines,
    )


def _extract_in_activity_env(session: Session, day: dt.date) -> dict[str, Any] | None:
    """严格只读取当日（``day``）训练中 FIT/Garmin 实测气象与海拔（严禁跨天借用或使用预报）。"""
    rows = load_range(session, day, day)
    for r in reversed(rows):
        if any(
            v is not None
            for v in (
                r.activity_temp_c,
                r.activity_altitude_m,
                r.activity_wbgt_c,
                r.activity_humidity_pct,
                r.activity_wind_mps,
            )
        ):
            return {
                "date": r.date.isoformat(),
                "temp_c": r.activity_temp_c,
                "humidity_pct": r.activity_humidity_pct,
                "wind_mps": r.activity_wind_mps,
                "altitude_m": r.activity_altitude_m,
                "wbgt_c": r.activity_wbgt_c,
                "temp_source": r.activity_temp_source,
            }
    return None


def _rolling_28d_pattern_sets(session: Session, day: dt.date) -> dict[str, float]:
    out: dict[str, float] = {}
    for row in load_range(session, day - dt.timedelta(days=27), day):
        for pat, sets in (row.strength_pattern_sets or {}).items():
            out[pat] = out.get(pat, 0.0) + float(sets or 0.0)
    return out


def evaluate_day_for_host(
    session: Session,
    day: dt.date,
    settings: Settings,
    *,
    sd: Any | None = None,
    baselines: dict[str, Any] | None = None,
    acwr_snap: Any | None = None,
    env_input: EnvironmentInput | None = None,
    lifestyle: dict[str, Any] | None = None,
    week_plan: list[Any] | None = None,
    is_night_shift_today: bool = False,
    is_night_shift_yesterday: bool = False,
    alcohol_prev: bool = False,
    spo2_lowest: int | None = None,
    planned_time_hhmm: str | None = None,
    planned_modality: SportModality = SportModality.RUNNING,
) -> HostBridgeDecision:
    """唯一事实源宿主上下文装配与 ``sse_bridge`` 仲裁入口。"""
    prof = effective_training_profile(session, settings)
    row_prof = get_latest_athlete_profile(session)
    policy = PersonalPolicyOverlay.from_json(
        row_prof.personal_policy_json if row_prof is not None else None
    )
    sd_eff = sd if sd is not None else get_standard(session, day)
    bs = baselines if baselines is not None else all_latest_baselines(session)
    snap = acwr_snap if acwr_snap is not None else load_acwr(session, day)
    for k in range(1, 4):
        if snap is not None:
            break
        snap = load_acwr(session, day - dt.timedelta(days=k))

    ls = lifestyle
    if ls is None:
        try:
            ls = load_daily_lifestyle(
                session, day, settings, sd=sd_eff, week_plan=week_plan
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("加载每日生活日志失败(%s): %s", day, exc)
            ls = {}
    eff_night_today = bool(is_night_shift_today or ls.get("night_shift_today"))
    eff_night_yest = bool(is_night_shift_yesterday or ls.get("night_shift_prev"))
    eff_alcohol = bool(alcohol_prev or ls.get("alcohol_prev"))
    raw_spo2 = ls.get("spo2_lowest")
    eff_spo2 = (
        spo2_lowest
        if spo2_lowest is not None
        else (int(raw_spo2) if raw_spo2 is not None else None)
    )

    ln_b = bs.get("ln_rmssd")
    ln_rr_b = bs.get("ln_rmssd_rr_ratio")
    rhr_b = bs.get("resting_heart_rate")

    recent_std_rows = load_standard_range(
        session, day - dt.timedelta(days=14), day - dt.timedelta(days=1)
    )
    recent_rhr = [
        float(d.resting_heart_rate)
        for d in recent_std_rows
        if d.resting_heart_rate is not None
    ]
    rhr_val = float(sd_eff.resting_heart_rate) if (sd_eff and sd_eff.resting_heart_rate) else None
    rhr_14d_low = bool(
        rhr_val is not None and len(recent_rhr) >= 7 and rhr_val <= min(recent_rhr)
    )
    rhr_by_day = {
        d.date: float(d.resting_heart_rate)
        for d in recent_std_rows
        if d.resting_heart_rate is not None
    }
    if rhr_val is not None:
        rhr_by_day[day] = rhr_val
    consec_rhr_elev = 0
    if rhr_b is not None and rhr_b.mature:
        for offset in range(3):
            v = rhr_by_day.get(day - dt.timedelta(days=offset))
            if v is not None and v - float(rhr_b.mean) >= 5.0:
                consec_rhr_elev += 1
            else:
                break

    in_act_env = _extract_in_activity_env(session, day)
    eff_env = env_input
    if eff_env is None:
        env_daily = get_environment(session, day)
        env_ok = env_daily is not None and env_daily.available
        if in_act_env is not None or env_ok:
            eff_env = EnvironmentInput(
                ambient_temp_c=(
                    in_act_env.get("temp_c")
                    if (in_act_env and in_act_env.get("temp_c") is not None)
                    else (env_daily.temp_c if env_ok else None)
                ),
                humidity_pct=(
                    in_act_env.get("humidity_pct")
                    if (in_act_env and in_act_env.get("humidity_pct") is not None)
                    else (env_daily.humidity if env_ok else None)
                ),
                wind_mps=in_act_env.get("wind_mps") if in_act_env else None,
                wbgt_c=in_act_env.get("wbgt_c") if in_act_env else None,
                altitude_m=float((in_act_env or {}).get("altitude_m") or 0.0),
                is_rain=bool(env_daily.is_rain) if env_ok else False,
                is_snow=bool(env_daily.is_snow) if env_ok else False,
                precip_mm=env_daily.precip_mm if env_ok else None,
            )

    aer_acwr = (
        snap.aerobic_acwr_28d if (snap and snap.aerobic_acwr_28d is not None)
        else (snap.acwr_42d if snap else None)
    )
    str_acwr = snap.strength_acwr_28d if snap else None
    monotony = (
        snap.aerobic_monotony_7d if (snap and snap.aerobic_monotony_7d is not None)
        else (snap.monotony_7d if snap else None)
    )
    sleep_h = (
        round(sd_eff.sleep_duration_sec / 3600.0, 2)
        if (sd_eff and sd_eff.sleep_duration_sec) else None
    )

    return evaluate_host_arbitration(
        as_of_date=day,
        age=int(prof.age or 40),
        body_mass_kg=float((sd_eff.weight_kg if sd_eff else None) or 70.0),
        hr_max_bpm=int(prof.max_hr or 180),
        hr_rest_bpm=int(prof.rest_hr or 52),
        lthr_bpm=int(prof.lthr_bpm) if prof.lthr_bpm else None,
        hrv_rmssd_ms=(
            float(sd_eff.hrv_last_night_avg)
            if (sd_eff and sd_eff.hrv_last_night_avg) else None
        ),
        hrv_low_upper=(
            float(sd_eff.hrv_low_upper)
            if (sd_eff and sd_eff.hrv_low_upper is not None) else None
        ),
        ln_rmssd_baseline_mean=ln_b.mean if (ln_b and ln_b.mature) else None,
        ln_rmssd_baseline_std=ln_b.std if (ln_b and ln_b.mature) else None,
        ln_rmssd_rr_ratio_baseline_mean=ln_rr_b.mean if (ln_rr_b and ln_rr_b.mature) else None,
        rhr_bpm=rhr_val,
        rhr_baseline_mean=rhr_b.mean if (rhr_b and rhr_b.mature) else None,
        rhr_baseline_std=rhr_b.std if (rhr_b and rhr_b.mature) else None,
        rhr_is_14d_low=rhr_14d_low,
        consecutive_rhr_elevated_days=consec_rhr_elev,
        sleep_hours=sleep_h,
        sleep_score=(
            float(sd_eff.sleep_score)
            if (sd_eff and sd_eff.sleep_score is not None) else None
        ),
        body_battery_morning=(
            float(sd_eff.body_battery_morning)
            if (sd_eff and sd_eff.body_battery_morning is not None) else None
        ),
        aerobic_acwr=aer_acwr,
        strength_acwr=str_acwr,
        monotony_7d=monotony,
        weekly_pattern_sets=_rolling_28d_pattern_sets(session, day),
        min_pair_sets=12.0,
        env_input=eff_env,
        in_activity_env=in_act_env,
        is_night_shift_today=eff_night_today,
        is_night_shift_yesterday=eff_night_yest,
        alcohol_prev=eff_alcohol,
        spo2_lowest=eff_spo2,
        planned_time_hhmm=planned_time_hhmm,
        planned_modality=planned_modality,
        policy=policy,
    )


__all__ = [
    "HostBridgeDecision",
    "PersonalPolicyOverlay",
    "evaluate_day_for_host",
    "evaluate_host_arbitration",
]
