"""每日动态调课决策与护栏校验（纯计算、无 IO、消费 rule_specs 唯一风控源）。

设计原则：
1. 所有 P1/P2 生理与负荷判定统一由 ``priority.judge_priority()``（即 ``rule_specs.py``）
   完成，本模块不再重复编写任何 P1/P2 生理/负荷阈值判断，彻底消除日报风控与每日教练口径漂移；
2. 本模块只负责在风控结论之上叠加**教练情境护栏**（昨夜饮酒、下夜班次日保护、天气转室内、
   力量防失眠、进阶/补课、夜班 Day 0 限额）以及 LLM 课表的安全硬校验。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from app.domain import rule_registry as rr
from app.domain.indoor_cardio import has_forbidden_cardio_equipment
from app.domain.plan_rules import valid_zone, zone_int
from app.domain.priority import DataStateInput, judge_priority
from app.domain.readiness import compute_readiness_score as _compute_readiness_with_dims
from app.domain.rule_specs import hrv_unbalanced
from app.domain.training_profile import TrainingProfile
from app.schemas.domain import TrainingSession
from app.schemas.enums import DataState, PriorityLevel, Sport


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
    hrv_status: str | None = None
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

    def to_state_input(self) -> DataStateInput:
        """转换为 ``judge_priority`` 标准输入（共用 ``rule_specs.py`` 唯一判定引擎）。"""
        return DataStateInput(
            on_date=self.on_date,
            acwr_ratio=self.acwr,
            hrv_status=self.hrv_status,
            hrv_last_night_avg=self.hrv_last_night_avg,
            hrv_baseline=self.hrv_baseline_mean if self.hrv_baseline_mature else None,
            rhr_today=self.resting_heart_rate,
            rhr_baseline=self.rhr_baseline_mean if self.rhr_baseline_mature else None,
            sleep_score=self.sleep_score,
            body_battery_morning=self.body_battery_morning,
            sleep_hours=self.sleep_hours,
            tsb=self.tsb,
            monotony_7d=self.monotony_7d,
            training_streak_days=self.training_streak_days,
            hrv_low_upper=self.hrv_low_upper,
            hrv_baseline_std=self.hrv_baseline_std,
            hrv_baseline_mature=self.hrv_baseline_mature,
            rhr_baseline_mature=self.rhr_baseline_mature,
            is_night_shift_today=self.is_night_shift_today,
            is_night_shift_yesterday=self.is_night_shift_yesterday,
            alcohol_prev=self.alcohol_prev,
            spo2_lowest=self.spo2_lowest,
            pain_warning_flag=self.pain_warning_flag,
        )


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
    """执行确定性调课判定：先消费 ``rule_specs.py`` 的 P1/P2 结论，再叠加教练情境护栏。"""
    prof = profile or TrainingProfile()
    score, grade, _ = _compute_readiness_with_dims(inp)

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
    prio = judge_priority(inp.to_state_input(), DataState.FULL)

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
        "risk_priority": prio.priority.value,
        "triggered_rules": list(prio.triggered_rules),
    }

    # 1) P1 休息红线（完全由 rule_specs.py / judge_priority 单源导出）
    if prio.priority is PriorityLevel.REST:
        return CoachRuleVerdict(
            decision=CoachDecision.REST,
            readiness_score=score,
            readiness_grade=grade,
            max_hr_zone="Z1",
            max_duration_min=rr.RECOVERY_TEMPLATE_MAX_SEC // 60,
            min_duration_min=rr.RECOVERY_TEMPLATE_MIN_SEC // 60,
            allowed_sports=(Sport.MOBILITY.value,),
            reasons=list(prio.reasons),
            evidence=evidence,
            night_shift_protected=inp.is_night_shift_yesterday,
            strength_forbidden=True,
            strength_forbidden_reason="休息日禁止力量训练",
        )

    # 2) P2 降级护栏（消费 rule_specs.py P2 结论 + 叠加教练情境护栏）
    down_reasons: list[str] = (
        list(prio.reasons) if prio.priority is PriorityLevel.REDUCE else []
    )
    if inp.alcohol_prev and (
        (inp.sleep_score is not None and inp.sleep_score < 68)
        or hrv_unbalanced(inp.hrv_status)
    ):
        down_reasons.append("昨夜饮酒叠加恢复下滑（Day+1 窗口）：主动降级为轻松再生")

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
                raw_allowed_up: tuple[str, ...] = (Sport.STRENGTH.value, Sport.MOBILITY.value)
            elif inp.weather_force_indoor:
                raw_allowed_up = (Sport.INDOOR_CARDIO.value, Sport.MOBILITY.value)
            else:
                raw_allowed_up = (Sport.RUNNING.value, Sport.MOBILITY.value)
            allowed = _filter_allowed(raw_allowed_up, strength_forbidden=strength_forbidden)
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

    # 5) 原定力量但触碰力量防失眠硬护栏 → 降级切换为柔韧拉伸或轻松有氧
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
