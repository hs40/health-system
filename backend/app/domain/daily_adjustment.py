"""每日动态调课决策与护栏校验（纯计算、无 IO、消费 rule_specs 唯一风控源）。"""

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
    CoachDecision.REST: "休息", CoachDecision.DOWNGRADE: "降级",
    CoachDecision.MAINTAIN: "维持", CoachDecision.UPGRADE_MAKEUP: "进阶",
    CoachDecision.WEATHER_SWAP: "室内替代",
}
ZONE_LABELS_ZH: dict[str, str] = {
    "Z1": "热身恢复", "Z2": "轻松有氧", "Z3": "有氧节奏", "Z4": "阈值强度", "Z5": "极限强度",
}
_STATE_ATTRS = (
    "on_date", "hrv_status", "hrv_last_night_avg", "sleep_score", "body_battery_morning",
    "sleep_hours", "tsb", "monotony_7d", "training_streak_days", "hrv_low_upper",
    "hrv_baseline_std", "hrv_baseline_mature", "rhr_baseline_mature", "is_night_shift_today",
    "is_night_shift_yesterday", "alcohol_prev", "spo2_lowest",
)
_EVIDENCE_ATTRS = (
    "sleep_hours", "sleep_score", "hrv_last_night_avg", "hrv_status", "hrv_low_upper",
    "resting_heart_rate", "body_battery_morning", "acwr", "atl", "ctl", "tsb", "monotony_7d",
    "rest_days_streak", "training_streak_days", "is_night_shift_today", "is_night_shift_yesterday",
    "weather_force_indoor", "yesterday_sport", "yesterday_high_intensity_run", "alcohol_prev",
    "spo2_lowest",
)


@dataclass(slots=True)
class CoachRuleInput:
    """每日调课判定输入（全部来自本地 SQLite 与纯计算）。"""

    on_date: dt.date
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
    acwr: float | None = None
    atl: float = 0.0
    ctl: float = 0.0
    tsb: float = 0.0
    monotony_7d: float | None = None
    rest_days_streak: int = 0
    training_streak_days: int = 0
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

    def to_state_input(self) -> DataStateInput:
        return DataStateInput(
            acwr_ratio=self.acwr, rhr_today=self.resting_heart_rate,
            hrv_baseline=self.hrv_baseline_mean if self.hrv_baseline_mature else None,
            rhr_baseline=self.rhr_baseline_mean if self.rhr_baseline_mature else None,
            **{k: getattr(self, k) for k in _STATE_ATTRS},
        )


@dataclass(slots=True)
class CoachRuleVerdict:
    """确定性调课判决与安全护栏。"""

    decision: CoachDecision
    readiness_score: int | None
    readiness_grade: str
    max_hr_zone: str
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


def _is_hi(ts: TrainingSession | None) -> bool:
    if ts is None:
        return False
    z = zone_int(ts.target_hr_zone)
    return (z is not None and z >= 3) or any(
        isinstance(s, dict) and s.get("repeat") for s in ts.main
    )


def _pick_makeup(missed: list[dict[str, Any]], *, allow_str: bool) -> dict[str, Any] | None:
    pool = [x for x in missed if allow_str or str(x.get("sport") or "") != Sport.STRENGTH.value]
    if not pool:
        return None

    def _key(x: dict[str, Any]) -> tuple[int, str]:
        sp, z, d = str(x.get("sport") or ""), zone_int(x.get("target_hr_zone")) or 0, int(
            x.get("duration_min") or 0
        )
        p = (0 if z >= 3 or d >= 45 else 1) if sp == Sport.RUNNING.value else (
            2 if sp == Sport.STRENGTH.value else 3
        )
        return (p, str(x.get("date") or ""))

    return min(pool, key=_key)


def _strength_guard(inp: CoachRuleInput) -> tuple[bool, str | None]:
    if inp.yesterday_high_intensity_run:
        return True, "力量护栏：昨日为高强度跑步，今日不宜安排力量训练"
    return False, None


def _filter_allowed(sports: tuple[str, ...], sf: bool) -> tuple[str, ...]:
    return (
        tuple(s for s in sports if s != Sport.STRENGTH.value) or (Sport.MOBILITY.value,)
        if sf else sports
    )


def _downgrade_sports(sp: Sport | None, wx: bool, sf: bool) -> tuple[str, ...]:
    mob, ind = Sport.MOBILITY.value, Sport.INDOOR_CARDIO.value
    if sp is Sport.RUNNING:
        return (ind if wx else Sport.RUNNING.value, mob)
    if sp is Sport.INDOOR_CARDIO:
        return (ind, mob)
    if sp is Sport.STRENGTH:
        return (mob, ind) if sf else (Sport.STRENGTH.value, mob)
    return (mob,)


def _can_upgrade(inp: CoachRuleInput, score: int | None, rhr_d: float | None) -> bool:
    rec_ok = (
        not inp.recent_sleep_scores
        or sum(inp.recent_sleep_scores) / len(inp.recent_sleep_scores) >= rr.SLEEP_SCORE_GOOD
    )
    hrv_ok = (
        inp.hrv_status is not None and inp.hrv_status.upper() == rr.HRV_BALANCED_STATUS
        and (
            not inp.hrv_baseline_mature or inp.hrv_last_night_avg is None
            or inp.hrv_baseline_mean is None
            or inp.hrv_last_night_avg >= inp.hrv_baseline_mean - 0.2 * (inp.hrv_baseline_std or 5.0)
        )
    )
    return (
        not inp.is_deload_week and not inp.is_night_shift_yesterday and not inp.alcohol_prev
        and (score is None or score >= rr.READINESS_UPGRADE_THRESHOLD) and rec_ok and hrv_ok
        and inp.sleep_score is not None and inp.sleep_score >= rr.SLEEP_SCORE_GOOD
        and (inp.sleep_hours is None or inp.sleep_hours >= rr.SLEEP_HOURS_GOOD)
        and (rhr_d is None or rhr_d <= rr.RHR_FLAT_TOLERANCE_BPM)
        and (inp.body_battery_morning is None or inp.body_battery_morning >= rr.BATTERY_GOOD)
        and ((inp.acwr is not None and inp.acwr < 0.95)
             or inp.rest_days_streak >= 2 or inp.tsb > 5.0)
    )


def evaluate_daily_adjustment(
    inp: CoachRuleInput, profile: TrainingProfile | None = None,
) -> CoachRuleVerdict:
    """执行确定性调课判定：消费 ``rule_specs.py`` 的 P1/P2 结论并叠加教练情境护栏。"""
    prof = profile or TrainingProfile()
    score, grade, _ = _compute_readiness_with_dims(inp)
    rhr_d = (
        round(inp.resting_heart_rate - inp.rhr_baseline_mean, 1)
        if inp.resting_heart_rate is not None
        and inp.rhr_baseline_mature and inp.rhr_baseline_mean is not None else None
    )
    hrv_z = (
        round(
            (inp.hrv_last_night_avg - inp.hrv_baseline_mean)
            / max(inp.hrv_baseline_std or 5.0, 2.0), 2,
        )
        if inp.hrv_last_night_avg is not None
        and inp.hrv_baseline_mature and inp.hrv_baseline_mean is not None else None
    )
    sf, sr = _strength_guard(inp)
    prio = judge_priority(inp.to_state_input(), DataState.FULL)
    ev: dict[str, Any] = {
        **{k: getattr(inp, k) for k in _EVIDENCE_ATTRS},
        "hrv_baseline_mean": (
            round(inp.hrv_baseline_mean, 1) if inp.hrv_baseline_mean is not None else None
        ),
        "hrv_z_score": hrv_z,
        "rhr_baseline_mean": (
            round(inp.rhr_baseline_mean, 1) if inp.rhr_baseline_mean is not None else None
        ),
        "rhr_delta_bpm": rhr_d, "strength_forbidden": sf,
        "risk_priority": prio.priority.value, "triggered_rules": list(prio.triggered_rules),
    }

    def _v(
        dec: CoachDecision, z: str, hi: int, lo: int, sp: tuple[str, ...], rs: list[str], *,
        mk: dict[str, Any] | None = None, wx: bool = False, np_: bool = False,
        s_forb: bool = sf, s_rsn: str | None = sr,
    ) -> CoachRuleVerdict:
        final_rs = list(rs)
        if inp.yesterday_sport == Sport.STRENGTH.value:
            note = "提醒：昨日已进行力量训练，今日可错开目标肌群并注意组间恢复"
            if note not in final_rs:
                final_rs.append(note)
        return CoachRuleVerdict(
            decision=dec, readiness_score=score, readiness_grade=grade, max_hr_zone=z,
            max_duration_min=hi, min_duration_min=lo, allowed_sports=sp, reasons=final_rs,
            evidence=ev, makeup_candidate=mk, weather_swap=wx, night_shift_protected=np_,
            strength_forbidden=s_forb, strength_forbidden_reason=s_rsn,
        )

    if prio.priority is PriorityLevel.REST:
        return _v(
            CoachDecision.REST, "Z1", rr.RECOVERY_TEMPLATE_MAX_SEC // 60,
            rr.RECOVERY_TEMPLATE_MIN_SEC // 60, (Sport.MOBILITY.value,), list(prio.reasons),
            np_=inp.is_night_shift_yesterday, s_forb=True, s_rsn="休息日禁止力量训练",
        )

    down = list(prio.reasons) if prio.priority is PriorityLevel.REDUCE else []
    if inp.alcohol_prev and (
        (inp.sleep_score is not None and inp.sleep_score < 68) or hrv_unbalanced(inp.hrv_status)
    ):
        down.append("昨夜饮酒叠加恢复下滑（Day+1 窗口）：主动降级为轻松再生")
    night_prot = inp.is_night_shift_yesterday and _is_hi(inp.planned_session)
    if night_prot:
        down.append("下夜班恢复窗口受限：原定高强度课降级为轻松有氧或柔韧拉伸")
    ps = inp.planned_session
    if down:
        sp = ps.sport if ps else None
        raw = _downgrade_sports(sp, inp.weather_force_indoor, sf)
        if sp is Sport.STRENGTH and sf and sr:
            down.append(sr)
        if inp.weather_force_indoor and inp.weather_reason:
            down.append(f"叠加天气约束（{inp.weather_reason}）：转室内执行")
        return _v(CoachDecision.DOWNGRADE, "Z2", 35, 20, _filter_allowed(raw, sf), down,
                  wx=inp.weather_force_indoor, np_=night_prot)

    if _can_upgrade(inp, score, rhr_d):
        mk = _pick_makeup(inp.missed_sessions, allow_str=not sf)
        easy = (
            ps is None or ps.sport == Sport.MOBILITY
            or ((zone_int(ps.target_hr_zone) or 2) <= 2 and (ps.duration_min or 0) <= 35)
        )
        if mk is not None and easy:
            rs = [
                f"恢复优良（睡眠 {inp.sleep_score} 分、HRV {inp.hrv_status}）",
                (
                    f"近期负荷偏低（ACWR {inp.acwr:.2f}）且连续休息 {inp.rest_days_streak} 天"
                    if inp.acwr is not None else f"连续休息 {inp.rest_days_streak} 天，储备充沛"
                ),
                f"建议补练近期缺练课：{mk.get('name')}",
            ]
            if inp.weather_force_indoor and inp.weather_reason:
                rs.append(f"天气提示（{inp.weather_reason}）：若为户外跑则改室内等负荷训练")
            mk_sp = str(mk.get("sport") or Sport.RUNNING.value)
            alt = Sport.INDOOR_CARDIO.value if inp.weather_force_indoor else Sport.RUNNING.value
            pri = Sport.STRENGTH.value if (mk_sp == Sport.STRENGTH.value and not sf) else alt
            return _v(
                CoachDecision.UPGRADE_MAKEUP, "Z4", prof.session_max_minutes,
                prof.session_min_minutes, _filter_allowed((pri, Sport.MOBILITY.value), sf),
                rs, mk=mk, wx=inp.weather_force_indoor,
            )
        if easy and not inp.weather_force_indoor:
            return _v(
                CoachDecision.UPGRADE_MAKEUP, "Z3", prof.session_max_minutes,
                prof.session_min_minutes, (Sport.RUNNING.value, Sport.MOBILITY.value), [
                    f"近几日睡眠良好（今日 {inp.sleep_score} 分）、HRV 稳定平衡且静息心率平稳",
                    (
                        f"当日 ACWR {inp.acwr:.2f} 偏低、有余力" if inp.acwr is not None
                        else f"连续休息 {inp.rest_days_streak} 天，恢复充沛"
                    ),
                    "可适当延长有氧耐力或加入适度有氧刺激（严格控制在 45–60 分钟安全区间内）",
                ],
            )

    if inp.weather_force_indoor and ps is not None and ps.sport == Sport.RUNNING:
        return _v(
            CoachDecision.WEATHER_SWAP, ps.target_hr_zone or "Z3", prof.session_max_minutes, 30,
            (Sport.INDOOR_CARDIO.value, Sport.MOBILITY.value), [
                f"天气触发室内护栏（{inp.weather_reason or '低温/雨雪'}），"
                "将原定户外跑步平滑切换为居家无器械室内有氧"
            ], wx=True,
        )
    if ps is not None and ps.sport == Sport.STRENGTH and sf:
        alt = Sport.INDOOR_CARDIO.value if inp.weather_force_indoor else Sport.RUNNING.value
        return _v(
            CoachDecision.DOWNGRADE, "Z2", 35, 20, (Sport.MOBILITY.value, alt),
            [sr or "力量防失眠护栏：今日不宜再安排力量训练"],
            wx=inp.weather_force_indoor, np_=inp.is_night_shift_yesterday, s_forb=True,
        )

    rs = [
        f"恢复准备度 {score} 分，负荷平稳，按原定计划执行" if score is not None
        else "生理恢复与负荷指标均在适宜区间，建议按原计划稳步推进"
    ]
    max_dur, max_z = prof.session_max_minutes, "Z5"
    if inp.is_night_shift_today:
        max_dur, max_z = min(max_dur, rr.NIGHT_SHIFT_DAY0_MAX_MIN), "Z4"
        rs.append(
            "夜班当日（Day 0）：单次上限 45min 且禁 Z5 力竭；"
            "下班优先 20min 或 90min 暗室补觉（避开 45min 昏沉）"
        )
    allowed = _filter_allowed((ps.sport.value,), sf) if ps else (Sport.MOBILITY.value,)
    return _v(CoachDecision.MAINTAIN, max_z, max_dur, 20, allowed, rs,
              np_=inp.is_night_shift_yesterday)


def validate_session_against_verdict(
    ts: TrainingSession, verdict: CoachRuleVerdict,
    allowed_weights: tuple[float, ...] | list[float],
) -> tuple[bool, list[str]]:
    """硬校验模型产出课表是否越过规则引擎安全护栏。"""
    errors: list[str] = []
    if ts.sport.value not in verdict.allowed_sports:
        errors.append(f"运动类型 {ts.sport.value} 不在允许范围 {verdict.allowed_sports}")
    if (dur := ts.duration_min or 0) > verdict.max_duration_min + 5:
        errors.append(f"训练时长 {dur}min 超出护栏上限 {verdict.max_duration_min}min")

    max_z = zone_int(verdict.max_hr_zone) or 5
    max_lbl = ZONE_LABELS_ZH.get(f"Z{max_z}", f"Z{max_z}")

    def _chk_z(zv: int | None, pre: str) -> None:
        if zv is not None and zv > max_z:
            errors.append(
                f"{pre}（{ZONE_LABELS_ZH.get(f'Z{zv}', f'Z{zv}')}）超出护栏上限（{max_lbl}）"
            )

    _chk_z(zone_int(valid_zone(ts.target_hr_zone)), "目标强度")
    if ts.sport is Sport.INDOOR_CARDIO and (bad := has_forbidden_cardio_equipment(ts)):
        errors.append(f"无器械室内有氧禁止包含家中不存在的有氧器械: {', '.join(bad)}")

    for step in (s for s in ts.main if isinstance(s, dict)):
        if step.get("repeat") and verdict.decision in (CoachDecision.REST, CoachDecision.DOWNGRADE):
            errors.append("降级/恢复护栏下禁止安排间歇循环")
        if step.get("repeat") and isinstance(step.get("steps"), list):
            for sub in step["steps"]:
                if isinstance(sub, dict):
                    _chk_z(zone_int(sub.get("hr_zone")), "主项循环步骤强度")
        _chk_z(zone_int(step.get("hr_zone")), "主项步骤强度")

    if ts.sport is Sport.STRENGTH and verdict.strength_forbidden:
        errors.append(
            verdict.strength_forbidden_reason
            or "力量防失眠护栏：昨日已完成力量或高强度跑，今日禁止再安排力量训练"
        )
    if ts.strength:
        valid_w = {round(float(w), 2) for w in allowed_weights}
        for it in ts.strength:
            if it.rest_sec < rr.STRENGTH_REST_MIN_SEC:
                errors.append(
                    f"力量组间休息 {it.rest_sec}s 过短（要求 >= {rr.STRENGTH_REST_MIN_SEC}s）"
                )
            elif it.rest_sec > rr.STRENGTH_REST_MAX_ALLOWED_SEC:
                errors.append(
                    f"力量组间休息 {it.rest_sec}s 超上限 {rr.STRENGTH_REST_MAX_ALLOWED_SEC}s"
                )
            if (
                it.load_kg is not None and it.load_kg > 0
                and round(float(it.load_kg), 2) not in valid_w
            ):
                errors.append(f"哑铃重量 {it.load_kg}kg 不在实有档位 {sorted(valid_w)} 内")
    return len(errors) == 0, errors
