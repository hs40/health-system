"""每日动态调课确定性规则引擎（纯计算、无 IO、大模型不可覆盖）。

职责：
1. 基于本地生理指标（睡眠时长/评分、HRV 双轨偏离、静息心率趋势、晨起电量）
   计算可复现的每日恢复准备度（Readiness 0–100）；
2. 结合负荷指标（ACWR / ATL / CTL / TSB）、连续休息天数、夜班轮班标记、
   和风天气硬约束与近期缺练记录，判定每日调课结论（REST / DOWNGRADE /
   MAINTAIN / UPGRADE_MAKEUP / WEATHER_SWAP）及安全护栏边界；
3. 对 LLM 生成的微调课表执行硬性安全校验，越界即驳回并回退本地规则模板。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from app.domain import rule_registry as rr
from app.domain.indoor_cardio import has_forbidden_cardio_equipment
from app.domain.plan_rules import valid_zone, zone_int
from app.domain.readiness import compute_readiness_score as _compute_readiness_with_dims
from app.domain.training_profile import TrainingProfile
from app.schemas.domain import TrainingSession
from app.schemas.enums import Sport


class CoachDecision(StrEnum):
    REST = "REST"
    DOWNGRADE = "DOWNGRADE"
    MAINTAIN = "MAINTAIN"
    UPGRADE_MAKEUP = "UPGRADE_MAKEUP"
    WEATHER_SWAP = "WEATHER_SWAP"


DECISION_LABELS_ZH: dict[CoachDecision, str] = {
    CoachDecision.REST: "休息",
    CoachDecision.DOWNGRADE: "降级",
    CoachDecision.MAINTAIN: "维持",
    CoachDecision.UPGRADE_MAKEUP: "进阶",
    CoachDecision.WEATHER_SWAP: "室内替代",
}

ZONE_LABELS_ZH: dict[str, str] = {
    "Z1": "热身恢复",
    "Z2": "轻松有氧",
    "Z3": "有氧节奏",
    "Z4": "阈值强度",
    "Z5": "极限强度",
}


@dataclass(slots=True)
class CoachRuleInput:
    """每日调课判定输入（全部来自本地 SQLite 与纯计算）。"""

    on_date: dt.date
    # —— 恢复指标 ——
    sleep_hours: float | None = None
    sleep_score: int | None = None
    hrv_last_night_avg: float | None = None
    hrv_status: str | None = None  # BALANCED / UNBALANCED / LOW / HIGH / NONE
    hrv_low_upper: float | None = None
    hrv_baseline_mean: float | None = None
    hrv_baseline_std: float | None = None
    hrv_baseline_mature: bool = False
    resting_heart_rate: int | None = None
    rhr_baseline_mean: float | None = None
    rhr_baseline_mature: bool = False
    body_battery_morning: int | None = None
    recent_sleep_scores: tuple[int, ...] = ()
    # —— 负荷指标 ——
    acwr: float | None = None
    atl: float = 0.0
    ctl: float = 0.0
    tsb: float = 0.0
    monotony_7d: float | None = None
    rest_days_streak: int = 0
    training_streak_days: int = 0
    # —— 计划与轮班、天气、昨日运动与生活日志约束 ——
    planned_session: TrainingSession | None = None
    yesterday_sport: str | None = None
    yesterday_high_intensity_run: bool = False
    is_night_shift_today: bool = False
    is_night_shift_yesterday: bool = False
    is_deload_week: bool = False
    weather_force_indoor: bool = False
    weather_reason: str | None = None
    missed_sessions: list[dict[str, Any]] = field(default_factory=list)
    alcohol_prev: bool = False
    spo2_lowest: int | None = None
    pain_warning_flag: bool = False


@dataclass(slots=True)
class CoachRuleVerdict:
    """确定性调课判决与安全护栏。"""

    decision: CoachDecision
    readiness_score: int | None
    readiness_grade: str  # excellent | good | fair | poor | unknown
    max_hr_zone: str  # Z1–Z5
    max_duration_min: int
    min_duration_min: int
    allowed_sports: tuple[str, ...]
    reasons: list[str] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)
    makeup_candidate: dict[str, Any] | None = None
    weather_swap: bool = False
    night_shift_protected: bool = False
    strength_forbidden: bool = False
    strength_forbidden_reason: str | None = None


def compute_readiness_score(inp: CoachRuleInput) -> tuple[int | None, str]:
    """基于客观生理维度加权计算 Readiness（0–100），兼容旧 (score, grade) 签名。"""
    score, grade, _ = _compute_readiness_with_dims(inp)
    return score, grade


def _hrv_unbalanced(status: str | None) -> bool:
    if not status:
        return False
    s = status.strip().upper()
    return s not in ("", "NONE", "BALANCED")


def _is_high_intensity_session(ts: TrainingSession | None) -> bool:
    if ts is None:
        return False
    z = zone_int(ts.target_hr_zone)
    if z is not None and z >= 3:
        return True
    return any(isinstance(s, dict) and s.get("repeat") for s in ts.main)


def _pick_makeup(
    missed: list[dict[str, Any]], *, allow_strength: bool = True
) -> dict[str, Any] | None:
    """优先从近期缺练中选最重要的一节（跑步间歇/长跑 > 力量 > 其他）。"""
    pool = [
        item
        for item in missed
        if allow_strength or str(item.get("sport") or "") != Sport.STRENGTH.value
    ]
    if not pool:
        return None

    def _rank(item: dict[str, Any]) -> tuple[int, str]:
        sport = str(item.get("sport") or "")
        z = zone_int(item.get("target_hr_zone")) or 0
        dur = int(item.get("duration_min") or 0)
        if sport == Sport.RUNNING.value and (z >= 3 or dur >= 45):
            return (0, str(item.get("date") or ""))
        if sport == Sport.RUNNING.value:
            return (1, str(item.get("date") or ""))
        if sport == Sport.STRENGTH.value:
            return (2, str(item.get("date") or ""))
        return (3, str(item.get("date") or ""))

    return sorted(pool, key=_rank)[0]


def _strength_guardrail(inp: CoachRuleInput) -> tuple[bool, str | None]:
    """力量防失眠硬护栏：禁止连续两天力量，禁止高强度跑步次日安排力量。"""
    if inp.yesterday_sport == Sport.STRENGTH.value:
        return True, "力量防失眠护栏：昨日已进行力量训练，今日禁止连续安排力量"
    if inp.yesterday_high_intensity_run:
        return True, "力量防失眠护栏：昨日为高强度跑步，今日禁止安排力量训练"
    return False, None


def _filter_allowed(
    sports: tuple[str, ...], *, strength_forbidden: bool
) -> tuple[str, ...]:
    if not strength_forbidden:
        return sports
    filtered = tuple(s for s in sports if s != Sport.STRENGTH.value)
    return filtered or (Sport.MOBILITY.value,)


def evaluate_daily_adjustment(
    inp: CoachRuleInput,
    profile: TrainingProfile | None = None,
) -> CoachRuleVerdict:
    """执行确定性调课判定与安全护栏导出。"""
    prof = profile or TrainingProfile()
    score, grade, readiness_dims = _compute_readiness_with_dims(inp)

    rhr_ok = (
        inp.resting_heart_rate is not None
        and inp.rhr_baseline_mature
        and inp.rhr_baseline_mean is not None
    )
    rhr_delta = (
        round(inp.resting_heart_rate - inp.rhr_baseline_mean, 1)
        if rhr_ok and inp.rhr_baseline_mean is not None and inp.resting_heart_rate is not None
        else None
    )
    hrv_ok_base = (
        inp.hrv_last_night_avg is not None
        and inp.hrv_baseline_mature
        and inp.hrv_baseline_mean is not None
    )
    hrv_z = (
        round(
            (inp.hrv_last_night_avg - inp.hrv_baseline_mean)
            / max(inp.hrv_baseline_std or 5.0, 2.0),
            2,
        )
        if hrv_ok_base
        and inp.hrv_last_night_avg is not None
        and inp.hrv_baseline_mean is not None
        else None
    )
    strength_forbidden, strength_reason = _strength_guardrail(inp)
    evidence: dict[str, Any] = {
        "sleep_hours": inp.sleep_hours,
        "sleep_score": inp.sleep_score,
        "hrv_last_night_avg": inp.hrv_last_night_avg,
        "hrv_status": inp.hrv_status,
        "hrv_baseline_mean": (
            round(inp.hrv_baseline_mean, 1) if inp.hrv_baseline_mean is not None else None
        ),
        "hrv_low_upper": inp.hrv_low_upper,
        "hrv_z_score": hrv_z,
        "resting_heart_rate": inp.resting_heart_rate,
        "rhr_baseline_mean": (
            round(inp.rhr_baseline_mean, 1) if inp.rhr_baseline_mean is not None else None
        ),
        "rhr_delta_bpm": rhr_delta,
        "body_battery_morning": inp.body_battery_morning,
        "acwr": inp.acwr,
        "atl": inp.atl,
        "ctl": inp.ctl,
        "tsb": inp.tsb,
        "monotony_7d": inp.monotony_7d,
        "rest_days_streak": inp.rest_days_streak,
        "training_streak_days": inp.training_streak_days,
        "is_night_shift_today": inp.is_night_shift_today,
        "is_night_shift_yesterday": inp.is_night_shift_yesterday,
        "weather_force_indoor": inp.weather_force_indoor,
        "yesterday_sport": inp.yesterday_sport,
        "yesterday_high_intensity_run": inp.yesterday_high_intensity_run,
        "strength_forbidden": strength_forbidden,
        "alcohol_prev": inp.alcohol_prev,
        "spo2_lowest": inp.spo2_lowest,
        "pain_warning_flag": inp.pain_warning_flag,
    }

    # 1) 休息红线（统一引用 rule_registry 单一阈值源）
    rest_reasons: list[str] = []
    if inp.acwr is not None and inp.acwr > rr.ACWR_HIGH and _hrv_unbalanced(inp.hrv_status):
        rest_reasons.append(
            f"ACWR {inp.acwr:.2f} > {rr.ACWR_HIGH:.2f} 且 HRV 状态异常（{inp.hrv_status}）"
        )
    if (
        inp.sleep_score is not None
        and inp.body_battery_morning is not None
        and inp.sleep_score < rr.SLEEP_SCORE_CRITICAL
        and inp.body_battery_morning < rr.BATTERY_CRITICAL
    ):
        rest_reasons.append(
            f"睡眠评分极低（{inp.sleep_score} < {rr.SLEEP_SCORE_CRITICAL}）"
            f"且晨起电量极低（{inp.body_battery_morning} < {rr.BATTERY_CRITICAL}）"
        )
    elif inp.sleep_score is not None and inp.sleep_score < rr.SLEEP_SCORE_CRITICAL:
        rest_reasons.append(f"睡眠评分极低（{inp.sleep_score} < {rr.SLEEP_SCORE_CRITICAL}）")
    elif (
        inp.body_battery_morning is not None
        and inp.body_battery_morning < rr.BATTERY_REST_SINGLE
    ):
        rest_reasons.append(
            f"晨起身体电量过低（{inp.body_battery_morning} < {rr.BATTERY_REST_SINGLE}）"
        )
    if inp.sleep_hours is not None and inp.sleep_hours < rr.SLEEP_HOURS_CRITICAL:
        rest_reasons.append(
            f"睡眠时长严重不足（{inp.sleep_hours:.1f}h < {rr.SLEEP_HOURS_CRITICAL:.1f}h）"
        )
    if rhr_delta is not None and rhr_delta >= rr.RHR_REST_SINGLE_DELTA_BPM:
        rest_reasons.append(
            f"静息心率剧烈升高（+{rhr_delta:.1f} bpm >= {rr.RHR_REST_SINGLE_DELTA_BPM:.0f}）"
        )
    elif (
        rhr_delta is not None
        and rhr_delta >= rr.RHR_CRITICAL_DELTA_BPM
        and inp.hrv_last_night_avg is not None
        and inp.hrv_low_upper is not None
        and inp.hrv_last_night_avg < inp.hrv_low_upper
    ):
        rest_reasons.append(
            f"静息心率显著升高（+{rhr_delta:.1f} bpm）且 HRV 低于佳明低区阈值"
        )
    if inp.pain_warning_flag:
        rest_reasons.append("痛症/发热红线预警触发：停止常规训练，进入零负荷恢复模板")
    if (
        score is not None
        and readiness_dims >= rr.READINESS_MIN_DIMS
        and score < rr.READINESS_REST_THRESHOLD
    ):
        rest_reasons.append(
            f"综合准备度评分过低（{score} < {rr.READINESS_REST_THRESHOLD}）：进入休息日模板"
        )
    if inp.monotony_7d is not None and (
        (
            inp.monotony_7d >= rr.MONOTONY_REST_THRESHOLD
            and inp.training_streak_days >= rr.STREAK_REST_GUARD_DAYS
        )
        or (
            inp.monotony_7d >= rr.MONOTONY_HIGH_THRESHOLD
            and inp.training_streak_days >= 2
        )
    ):
        rest_reasons.append(
            f"连续训练 {inp.training_streak_days} 天且周负荷单一性过高"
            f"（Monotony={inp.monotony_7d:.2f}）：主动插休恢复，防止交感亢奋失眠"
        )

    if rest_reasons:
        return CoachRuleVerdict(
            decision=CoachDecision.REST,
            readiness_score=score,
            readiness_grade=grade,
            max_hr_zone="Z1",
            max_duration_min=rr.RECOVERY_TEMPLATE_MAX_SEC // 60,
            min_duration_min=rr.RECOVERY_TEMPLATE_MIN_SEC // 60,
            allowed_sports=(Sport.MOBILITY.value,),
            reasons=rest_reasons,
            evidence=evidence,
            night_shift_protected=inp.is_night_shift_yesterday,
            strength_forbidden=True,
            strength_forbidden_reason="休息日禁止力量训练",
        )

    # 2) 降级护栏：恢复不足 / 负荷偏高 / 下夜班次日保护（夜班 Day0 不设休不降级）
    down_reasons: list[str] = []
    if inp.sleep_hours is not None and inp.sleep_hours < rr.SLEEP_HOURS_LOW:
        down_reasons.append(
            f"昨晚睡眠偏短（{inp.sleep_hours:.1f}h < {rr.SLEEP_HOURS_LOW:.1f}h）"
        )
    if inp.sleep_score is not None and inp.sleep_score < rr.SLEEP_SCORE_LOW:
        down_reasons.append(f"睡眠评分偏低（{inp.sleep_score} < {rr.SLEEP_SCORE_LOW}）")
    if (
        inp.hrv_last_night_avg is not None
        and inp.hrv_baseline_mature
        and inp.hrv_baseline_mean is not None
    ):
        hrv_std = max(float(inp.hrv_baseline_std or 0.0), rr.HRV_STD_FLOOR_MS)
        hrv_delta = (
            hrv_std * rr.HRV_LOW_SIGMA_MULTIPLIER
            if inp.hrv_baseline_std is not None
            else rr.HRV_LOW_DELTA_MS
        )
        if inp.hrv_last_night_avg < inp.hrv_baseline_mean - hrv_delta:
            down_reasons.append(
                f"HRV {inp.hrv_last_night_avg:.0f}ms 低于 28 天基线"
                f"（{inp.hrv_baseline_mean:.0f} - {hrv_delta:.1f}ms）"
            )
    elif (
        inp.hrv_last_night_avg is not None
        and inp.hrv_low_upper is not None
        and inp.hrv_last_night_avg < inp.hrv_low_upper
    ):
        down_reasons.append(f"HRV {inp.hrv_last_night_avg:.0f}ms 跌破佳明个人下限")
    elif inp.hrv_status and inp.hrv_status.upper() in ("LOW", "UNBALANCED"):
        down_reasons.append(f"HRV 状态未平衡（{inp.hrv_status}）")

    if rhr_delta is not None and rhr_delta >= rr.RHR_ELEVATED_BPM:
        down_reasons.append(f"静息心率高于基线 +{rhr_delta:.1f} bpm")
    if inp.acwr is not None and inp.acwr >= rr.ACWR_ELEVATED:
        down_reasons.append(f"ACWR {inp.acwr:.2f} ≥ {rr.ACWR_ELEVATED:.2f}，急性负荷偏高")
    elif inp.tsb < rr.TSB_FATIGUE_THRESHOLD:
        down_reasons.append(
            f"疲劳状态差 TSB={inp.tsb:.1f} < {rr.TSB_FATIGUE_THRESHOLD:.0f}，累计疲劳明显"
        )
    if inp.monotony_7d is not None and inp.monotony_7d >= rr.MONOTONY_HIGH_THRESHOLD:
        down_reasons.append(
            f"周负荷单一性过高 Monotony={inp.monotony_7d:.2f} "
            f"≥ {rr.MONOTONY_HIGH_THRESHOLD:.1f}，主动减荷插入恢复"
        )

    if inp.alcohol_prev and (
        (inp.sleep_score is not None and inp.sleep_score < 68)
        or _hrv_unbalanced(inp.hrv_status)
    ):
        down_reasons.append("昨夜饮酒叠加恢复下滑（Day+1 窗口）：主动降级为轻松再生")
    if (
        score is not None
        and readiness_dims >= rr.READINESS_MIN_DIMS
        and rr.READINESS_REST_THRESHOLD <= score < rr.READINESS_DOWNGRADE_THRESHOLD
    ):
        down_reasons.append(
            f"综合准备度评分偏低（{score} < {rr.READINESS_DOWNGRADE_THRESHOLD}）：减量再生"
        )

    night_protected = False
    if inp.is_night_shift_yesterday and _is_high_intensity_session(inp.planned_session):
        down_reasons.append("下夜班恢复窗口受限：原定高强度课降级为轻松有氧或柔韧拉伸")
        night_protected = True

    if down_reasons:
        planned_sp = inp.planned_session.sport if inp.planned_session else None
        if planned_sp is Sport.RUNNING:
            raw_allowed = (
                (Sport.INDOOR_CARDIO.value, Sport.MOBILITY.value)
                if inp.weather_force_indoor
                else (Sport.RUNNING.value, Sport.MOBILITY.value)
            )
        elif planned_sp is Sport.INDOOR_CARDIO:
            raw_allowed = (Sport.INDOOR_CARDIO.value, Sport.MOBILITY.value)
        elif planned_sp is Sport.STRENGTH:
            raw_allowed = (
                (Sport.MOBILITY.value, Sport.INDOOR_CARDIO.value)
                if strength_forbidden
                else (Sport.STRENGTH.value, Sport.MOBILITY.value)
            )
            if strength_forbidden and strength_reason:
                down_reasons.append(strength_reason)
        else:
            raw_allowed = (Sport.MOBILITY.value,)

        allowed = _filter_allowed(raw_allowed, strength_forbidden=strength_forbidden)
        if inp.weather_force_indoor and inp.weather_reason:
            down_reasons.append(f"叠加天气约束（{inp.weather_reason}）：转室内执行")
        return CoachRuleVerdict(
            decision=CoachDecision.DOWNGRADE,
            readiness_score=score,
            readiness_grade=grade,
            max_hr_zone="Z2",
            max_duration_min=35,
            min_duration_min=20,
            allowed_sports=allowed,
            reasons=down_reasons,
            evidence=evidence,
            weather_swap=inp.weather_force_indoor,
            night_shift_protected=night_protected,
            strength_forbidden=strength_forbidden,
            strength_forbidden_reason=strength_reason,
        )

    # 3) 状态极佳 + 负荷偏低/近期缺练 → 进阶或补课（夜班 Day0 不阻断，仅下夜班次日禁进阶）
    recent_sleep_ok = (
        not inp.recent_sleep_scores
        or (sum(inp.recent_sleep_scores) / len(inp.recent_sleep_scores)) >= rr.SLEEP_SCORE_GOOD
    )
    hrv_ok = (
        inp.hrv_status is not None
        and inp.hrv_status.upper() == rr.HRV_BALANCED_STATUS
        and (
            not inp.hrv_baseline_mature
            or inp.hrv_last_night_avg is None
            or inp.hrv_baseline_mean is None
            or inp.hrv_last_night_avg >= inp.hrv_baseline_mean - 0.2 * (inp.hrv_baseline_std or 5.0)
        )
    )
    can_upgrade = (
        not inp.is_deload_week
        and not inp.is_night_shift_yesterday
        and not inp.alcohol_prev
        and (score is None or score >= rr.READINESS_UPGRADE_THRESHOLD)
        and recent_sleep_ok
        and (inp.sleep_score is not None and inp.sleep_score >= rr.SLEEP_SCORE_GOOD)
        and (inp.sleep_hours is None or inp.sleep_hours >= rr.SLEEP_HOURS_GOOD)
        and hrv_ok
        and (rhr_delta is None or rhr_delta <= rr.RHR_FLAT_TOLERANCE_BPM)
        and (inp.body_battery_morning is None or inp.body_battery_morning >= rr.BATTERY_GOOD)
        and (
            (inp.acwr is not None and inp.acwr < 0.95)
            or inp.rest_days_streak >= 2
            or inp.tsb > 5.0
        )
    )

    if can_upgrade:
        makeup = _pick_makeup(inp.missed_sessions, allow_strength=not strength_forbidden)
        planned_dur = inp.planned_session.duration_min if inp.planned_session else None
        planned_is_easy_or_rest = (
            inp.planned_session is None
            or inp.planned_session.sport == Sport.MOBILITY
            or (
                (zone_int(inp.planned_session.target_hr_zone) or 2) <= 2
                and (planned_dur or 0) <= 35
            )
        )
        if makeup is not None and planned_is_easy_or_rest:
            up_reasons = [
                f"恢复优良（睡眠 {inp.sleep_score} 分、HRV {inp.hrv_status}）",
                (
                    f"近期负荷偏低（ACWR {inp.acwr:.2f}）且连续休息 {inp.rest_days_streak} 天"
                    if inp.acwr is not None
                    else f"连续休息 {inp.rest_days_streak} 天，储备充沛"
                ),
                f"建议补练近期缺练课：{makeup.get('name')}",
            ]
            if inp.weather_force_indoor and inp.weather_reason:
                up_reasons.append(f"天气提示（{inp.weather_reason}）：若为户外跑则改室内等负荷训练")
            makeup_sport = str(makeup.get("sport") or Sport.RUNNING.value)
            if makeup_sport == Sport.STRENGTH.value and not strength_forbidden:
                raw_allowed: tuple[str, ...] = (Sport.STRENGTH.value, Sport.MOBILITY.value)
            elif inp.weather_force_indoor:
                raw_allowed = (Sport.INDOOR_CARDIO.value, Sport.MOBILITY.value)
            else:
                raw_allowed = (Sport.RUNNING.value, Sport.MOBILITY.value)
            allowed = _filter_allowed(raw_allowed, strength_forbidden=strength_forbidden)
            return CoachRuleVerdict(
                decision=CoachDecision.UPGRADE_MAKEUP,
                readiness_score=score,
                readiness_grade=grade,
                max_hr_zone="Z4",
                max_duration_min=prof.session_max_minutes,
                min_duration_min=prof.session_min_minutes,
                allowed_sports=allowed,
                reasons=up_reasons,
                evidence=evidence,
                makeup_candidate=makeup,
                weather_swap=inp.weather_force_indoor,
                strength_forbidden=strength_forbidden,
                strength_forbidden_reason=strength_reason,
            )

        if planned_is_easy_or_rest and not inp.weather_force_indoor:
            up_reasons = [
                f"近几日睡眠良好（今日 {inp.sleep_score} 分）、HRV 稳定平衡且静息心率平稳",
                (
                    f"当日 ACWR {inp.acwr:.2f} 偏低、有余力"
                    if inp.acwr is not None
                    else f"连续休息 {inp.rest_days_streak} 天，恢复充沛"
                ),
                "可适当延长有氧耐力或加入适度有氧刺激（严格控制在 45–60 分钟安全区间内）",
            ]
            return CoachRuleVerdict(
                decision=CoachDecision.UPGRADE_MAKEUP,
                readiness_score=score,
                readiness_grade=grade,
                max_hr_zone="Z3",
                max_duration_min=prof.session_max_minutes,
                min_duration_min=prof.session_min_minutes,
                allowed_sports=(Sport.RUNNING.value, Sport.MOBILITY.value),
                reasons=up_reasons,
                evidence=evidence,
                strength_forbidden=strength_forbidden,
                strength_forbidden_reason=strength_reason,
            )

    # 4) 天气强制切室内（仅当原定户外跑：严禁把跑步覆盖成力量）
    if (
        inp.weather_force_indoor
        and inp.planned_session is not None
        and inp.planned_session.sport == Sport.RUNNING
    ):
        return CoachRuleVerdict(
            decision=CoachDecision.WEATHER_SWAP,
            readiness_score=score,
            readiness_grade=grade,
            max_hr_zone=inp.planned_session.target_hr_zone or "Z3",
            max_duration_min=prof.session_max_minutes,
            min_duration_min=30,
            allowed_sports=(Sport.INDOOR_CARDIO.value, Sport.MOBILITY.value),
            reasons=[
                f"天气触发室内护栏（{inp.weather_reason or '低温/雨雪'}），"
                "将原定户外跑步平滑切换为居家无器械室内有氧"
            ],
            evidence=evidence,
            weather_swap=True,
            strength_forbidden=strength_forbidden,
            strength_forbidden_reason=strength_reason,
        )

    # 5) 若原定为力量但触碰力量防失眠硬护栏 → 强制降级切换为柔韧拉伸或轻松有氧
    if (
        inp.planned_session is not None
        and inp.planned_session.sport == Sport.STRENGTH
        and strength_forbidden
    ):
        safe_sports = (
            (Sport.MOBILITY.value, Sport.INDOOR_CARDIO.value)
            if inp.weather_force_indoor
            else (Sport.MOBILITY.value, Sport.RUNNING.value)
        )
        return CoachRuleVerdict(
            decision=CoachDecision.DOWNGRADE,
            readiness_score=score,
            readiness_grade=grade,
            max_hr_zone="Z2",
            max_duration_min=35,
            min_duration_min=20,
            allowed_sports=safe_sports,
            reasons=[strength_reason or "力量防失眠护栏：今日不宜再安排力量训练"],
            evidence=evidence,
            weather_swap=inp.weather_force_indoor,
            night_shift_protected=inp.is_night_shift_yesterday,
            strength_forbidden=True,
            strength_forbidden_reason=strength_reason,
        )

    # 6) 维持原计划：锁定原计划运动类型；夜班 Day 0 限 <=45min 且禁 Z5
    maintain_reasons = ["生理恢复与负荷指标均在适宜区间，建议按原计划稳步推进"]
    if score is not None:
        maintain_reasons[0] = f"恢复准备度 {score} 分，负荷平稳，按原定计划执行"
    max_dur = prof.session_max_minutes
    max_z = "Z5"
    if inp.is_night_shift_today:
        max_dur = min(max_dur, rr.NIGHT_SHIFT_DAY0_MAX_MIN)
        max_z = "Z4"
        maintain_reasons.append(
            "夜班当日（Day 0）：单次上限 45min 且禁 Z5 力竭；"
            "下班优先 20min 或 90min 暗室补觉（避开 45min 昏沉）"
        )
    if inp.planned_session is not None:
        allowed_maintain = _filter_allowed(
            (inp.planned_session.sport.value,),
            strength_forbidden=strength_forbidden,
        )
    else:
        allowed_maintain = (Sport.MOBILITY.value,)
    return CoachRuleVerdict(
        decision=CoachDecision.MAINTAIN,
        readiness_score=score,
        readiness_grade=grade,
        max_hr_zone=max_z,
        max_duration_min=max_dur,
        min_duration_min=20,
        allowed_sports=allowed_maintain,
        reasons=maintain_reasons,
        evidence=evidence,
        night_shift_protected=inp.is_night_shift_yesterday,
        strength_forbidden=strength_forbidden,
        strength_forbidden_reason=strength_reason,
    )


def validate_session_against_verdict(
    ts: TrainingSession,
    verdict: CoachRuleVerdict,
    allowed_weights: tuple[float, ...] | list[float],
) -> tuple[bool, list[str]]:
    """硬校验模型产出课表是否越过规则引擎安全护栏。"""
    errors: list[str] = []
    if ts.sport.value not in verdict.allowed_sports:
        errors.append(f"运动类型 {ts.sport.value} 不在允许范围 {verdict.allowed_sports}")

    dur = ts.duration_min or 0
    if dur > verdict.max_duration_min + 5:
        errors.append(f"训练时长 {dur}min 超出护栏上限 {verdict.max_duration_min}min")

    max_z = zone_int(verdict.max_hr_zone) or 5
    max_z_lbl = ZONE_LABELS_ZH.get(f"Z{max_z}", f"Z{max_z}")
    z = zone_int(valid_zone(ts.target_hr_zone))
    if z is not None and z > max_z:
        z_lbl = ZONE_LABELS_ZH.get(f"Z{z}", f"Z{z}")
        errors.append(f"目标强度（{z_lbl}）超出护栏上限（{max_z_lbl}）")

    if ts.sport is Sport.INDOOR_CARDIO:
        bad_equip = has_forbidden_cardio_equipment(ts)
        if bad_equip:
            errors.append(f"无器械室内有氧禁止包含家中不存在的有氧器械: {', '.join(bad_equip)}")

    for step in ts.main:
        if not isinstance(step, dict):
            continue
        if step.get("repeat") and verdict.decision in (CoachDecision.REST, CoachDecision.DOWNGRADE):
            errors.append("降级/恢复护栏下禁止安排间歇循环")
        if step.get("repeat") and isinstance(step.get("steps"), list):
            for sub in step["steps"]:
                if isinstance(sub, dict):
                    sub_z = zone_int(sub.get("hr_zone"))
                    if sub_z is not None and sub_z > max_z:
                        sub_lbl = ZONE_LABELS_ZH.get(f"Z{sub_z}", f"Z{sub_z}")
                        errors.append(f"主项循环步骤强度（{sub_lbl}）超出护栏上限（{max_z_lbl}）")
        sz = zone_int(step.get("hr_zone"))
        if sz is not None and sz > max_z:
            sz_lbl = ZONE_LABELS_ZH.get(f"Z{sz}", f"Z{sz}")
            errors.append(f"主项步骤强度（{sz_lbl}）超出护栏上限（{max_z_lbl}）")

    if ts.sport is Sport.STRENGTH and verdict.strength_forbidden:
        errors.append(
            verdict.strength_forbidden_reason
            or "力量防失眠护栏：昨日已完成力量或高强度跑，今日禁止再安排力量训练"
        )

    if ts.strength:
        valid_set = {round(float(w), 2) for w in allowed_weights}
        for item in ts.strength:
            if item.rest_sec < rr.STRENGTH_REST_MIN_SEC:
                errors.append(
                    f"力量组间休息 {item.rest_sec}s 过短（要求 >= {rr.STRENGTH_REST_MIN_SEC}s）"
                )
            elif item.rest_sec > rr.STRENGTH_REST_MAX_ALLOWED_SEC:
                errors.append(
                    f"力量组间休息 {item.rest_sec}s 超上限 {rr.STRENGTH_REST_MAX_ALLOWED_SEC}s"
                )
            if (
                item.load_kg is not None
                and item.load_kg > 0
                and round(float(item.load_kg), 2) not in valid_set
            ):
                errors.append(f"哑铃重量 {item.load_kg}kg 不在实有档位 {sorted(valid_set)} 内")

    return len(errors) == 0, errors
