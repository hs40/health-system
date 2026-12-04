"""确定性调课课表转换器（大模型超时/不可用/越界时的零断档兜底，纯函数无 IO）。"""

from __future__ import annotations

import datetime as dt
from typing import Any

from app.domain import equipment
from app.domain import rule_registry as rr
from app.domain.adjustment import apply_adjustment_name
from app.domain.coach_rules import CoachDecision, CoachRuleVerdict
from app.domain.indoor_cardio import build_no_equipment_indoor_cardio
from app.domain.prescription import complete_steps
from app.domain.training_profile import TrainingProfile, zone_bounds
from app.schemas.domain import StrengthSet, TrainingSession
from app.schemas.enums import SessionStatus, Sport


def _mmdd_name(day: dt.date, title: str, *, adjusted: bool) -> str:
    prefix = day.strftime("%m%d")
    body = f"{prefix}-{title}" if not title.startswith(prefix) else title
    return apply_adjustment_name("", body) if adjusted else body


def _z_bpm_text(zone: str, profile: TrainingProfile) -> str:
    bounds = zone_bounds(zone, profile)
    return f"@{bounds[0]}~{bounds[1]}" if bounds else f"@{zone}"


def _build_easy_run(
    day: dt.date, duration_min: int, profile: TrainingProfile, *, adjusted: bool
) -> TrainingSession:
    bounds = zone_bounds("Z2", profile) or (129, 142)
    warm_sec = 300
    cool_sec = 300
    main_sec = max(600, duration_min * 60 - warm_sec - cool_sec)
    title = f"有氧轻松跑 {duration_min}min {_z_bpm_text('Z2', profile)}"
    return TrainingSession(
        id=f"session-{day.isoformat()}",
        date=day,
        sport=Sport.RUNNING,
        name=_mmdd_name(day, title, adjusted=adjusted),
        target_hr_zone="Z2",
        duration_min=duration_min,
        warmup=[{"name": "慢走与动态关节激活", "duration_sec": warm_sec}],
        main=[
            {
                "name": f"Z2 有氧轻松跑 ({bounds[0]}~{bounds[1]} bpm)",
                "duration_sec": main_sec,
                "hr_zone": 2,
                "hr_low": bounds[0],
                "hr_high": bounds[1],
            }
        ],
        cooldown=[{"name": "下肢静态拉伸与放松", "duration_sec": cool_sec}],
        status=SessionStatus.DRAFT,
        upload_allowed=True,
    )


def _build_interval_or_endurance_run(
    day: dt.date,
    duration_min: int,
    profile: TrainingProfile,
    *,
    adjusted: bool,
    with_intervals: bool,
) -> TrainingSession:
    z2 = zone_bounds("Z2", profile) or (129, 142)
    z3 = zone_bounds("Z3", profile) or (142, 154)
    if with_intervals:
        title = f"4×4min 有氧间歇跑 {_z_bpm_text('Z3', profile)}"
        main_steps: list[dict[str, Any]] = [
            {
                "repeat": 4,
                "steps": [
                    {
                        "kind": "interval",
                        "name": f"有氧间歇快跑 ({z3[0]}~{z3[1]} bpm)",
                        "duration_sec": 240,
                        "hr_zone": 3,
                        "hr_low": z3[0],
                        "hr_high": z3[1],
                    },
                    {
                        "kind": "recovery",
                        "name": f"慢跑主动恢复 ({z2[0]}~{z2[1]} bpm)",
                        "duration_sec": 120,
                        "hr_zone": 2,
                        "hr_low": z2[0],
                        "hr_high": z2[1],
                    },
                ],
            }
        ]
        total_min = 42
        target_zone = "Z3"
    else:
        title = f"有氧耐力长跑 {duration_min}min {_z_bpm_text('Z2', profile)}"
        main_sec = max(1200, duration_min * 60 - 600)
        main_steps = [
            {
                "name": f"稳定有氧跑 ({z2[0]}~{z2[1]} bpm)",
                "duration_sec": main_sec,
                "hr_zone": 2,
                "hr_low": z2[0],
                "hr_high": z2[1],
            }
        ]
        total_min = duration_min
        target_zone = "Z2"
    return TrainingSession(
        id=f"session-{day.isoformat()}",
        date=day,
        sport=Sport.RUNNING,
        name=_mmdd_name(day, title, adjusted=adjusted),
        target_hr_zone=target_zone,
        duration_min=total_min,
        warmup=[{"name": "热身慢跑与动态拉伸", "duration_sec": 480}],
        main=main_steps,
        cooldown=[{"name": "冷身慢走与全身柔韧拉伸", "duration_sec": 360}],
        status=SessionStatus.DRAFT,
        upload_allowed=True,
    )


def _build_mobility_session(day: dt.date, duration_min: int, *, adjusted: bool) -> TrainingSession:
    return TrainingSession(
        id=f"session-{day.isoformat()}",
        date=day,
        sport=Sport.MOBILITY,
        name=_mmdd_name(day, f"主动恢复与全身柔韧拉伸 {duration_min}min", adjusted=adjusted),
        target_hr_zone="Z1",
        duration_min=duration_min,
        warmup=[{"name": "深呼吸与颈肩胸椎灵活性", "duration_sec": 240}],
        main=[
            {"name": "髋关节与腘绳肌动态/静态拉伸", "duration_sec": max(300, duration_min * 30)},
            {"name": "股四头肌、小腿与背部筋膜放松", "duration_sec": max(240, duration_min * 20)},
        ],
        cooldown=[{"name": "腹式呼吸放松", "duration_sec": 120}],
        status=SessionStatus.DRAFT,
        upload_allowed=True,
    )


def _build_indoor_strength(
    day: dt.date,
    duration_min: int,
    profile: TrainingProfile,
    *,
    light: bool,
    adjusted: bool,
) -> TrainingSession:
    weights = sorted(profile.dumbbell_weights_kg)
    w_light = equipment.snap_load_kg(4.0, weights) if weights else 4.0
    w_upper = equipment.snap_load_kg(8.0, weights) if (weights and not light) else w_light
    sets_n = 2 if light else 3
    reps_n = 10 if light else 12
    rest_main = 60 if light else 75
    strength = [
        StrengthSet(
            exercise="哑铃高脚杯深蹲",
            sets=sets_n,
            reps=reps_n,
            load_kg=w_light,
            rest_sec=rest_main,
        ),
        StrengthSet(
            exercise="哑铃地板卧推/上斜俯卧撑",
            sets=sets_n,
            reps=reps_n,
            load_kg=w_upper,
            rest_sec=rest_main,
        ),
        StrengthSet(
            exercise="双哑铃俯身划船",
            sets=sets_n,
            reps=reps_n,
            load_kg=w_upper,
            rest_sec=rest_main,
        ),
        StrengthSet(
            exercise="保加利亚分腿蹲/核心平板",
            sets=sets_n,
            reps=reps_n,
            load_kg=None,
            rest_sec=60,
        ),
    ]
    title = (
        f"居家哑铃轻负荷循环 {duration_min}min"
        if light
        else f"居家哑铃增肌与全身循环 {duration_min}min"
    )
    return complete_steps(
        TrainingSession(
            id=f"session-{day.isoformat()}",
            date=day,
            sport=Sport.STRENGTH,
            name=_mmdd_name(day, title, adjusted=adjusted),
            target_hr_zone="Z2",
            duration_min=duration_min,
            warmup=[{"name": "肩髋激活与动态热身", "duration_sec": 300}],
            main=[],
            cooldown=[{"name": "全身静力柔韧拉伸", "duration_sec": 420}],
            strength=strength,
            rationale=rr.STRENGTH_ANTI_INSOMNIA_NOTE,
            status=SessionStatus.DRAFT,
            upload_allowed=True,
        )
    )


def transform_session_fallback(
    day: dt.date,
    planned: TrainingSession | None,
    verdict: CoachRuleVerdict,
    profile: TrainingProfile | None = None,
) -> TrainingSession | None:
    """大模型不可用或越界时，按确定性规则转换生成完整可执行课表。"""
    prof = profile or TrainingProfile()
    d = verdict.decision

    if d is CoachDecision.REST:
        ts = _build_mobility_session(day, 20, adjusted=planned is not None)
        return ts.model_copy(update={"upload_allowed": False})

    if d is CoachDecision.DOWNGRADE:
        if planned is None:
            return _build_mobility_session(day, 25, adjusted=False)
        if planned.sport == Sport.RUNNING:
            if verdict.weather_swap:
                return build_no_equipment_indoor_cardio(
                    day,
                    duration_min=25,
                    profile=prof,
                    target_zone="Z2",
                    easy_only=True,
                    adjusted=True,
                )
            return _build_easy_run(day, 25, prof, adjusted=True)
        if planned.sport == Sport.INDOOR_CARDIO:
            return build_no_equipment_indoor_cardio(
                day, duration_min=25, profile=prof, target_zone="Z2", easy_only=True, adjusted=True
            )
        if planned.sport == Sport.STRENGTH:
            if verdict.strength_forbidden:
                return _build_mobility_session(day, 25, adjusted=True)
            return _build_indoor_strength(day, 30, prof, light=True, adjusted=True)
        return _build_mobility_session(day, 25, adjusted=True)

    if d is CoachDecision.WEATHER_SWAP:
        dur = max(
            30,
            min(
                prof.session_max_minutes,
                int((planned.duration_min if planned else None) or 40),
            ),
        )
        target_z = (planned.target_hr_zone if planned else None) or "Z2"
        return build_no_equipment_indoor_cardio(
            day,
            duration_min=dur,
            profile=prof,
            target_zone=target_z,
            adjusted=planned is not None,
        )

    if d is CoachDecision.UPGRADE_MAKEUP:
        if verdict.makeup_candidate and not verdict.weather_swap:
            cand = verdict.makeup_candidate
            sport_val = str(cand.get("sport") or Sport.RUNNING.value)
            if sport_val == Sport.STRENGTH.value and not verdict.strength_forbidden:
                return _build_indoor_strength(day, 45, prof, light=False, adjusted=True)
            dur = max(45, min(60, int(cand.get("duration_min") or 45)))
            is_iv = (cand.get("target_hr_zone") or "") in ("Z3", "Z4", "Z5")
            return _build_interval_or_endurance_run(
                day, dur, prof, adjusted=True, with_intervals=is_iv
            )
        if verdict.weather_swap:
            cand = verdict.makeup_candidate or {}
            cand_sport = str(cand.get("sport") or "")
            if cand_sport == Sport.STRENGTH.value and not verdict.strength_forbidden:
                return _build_indoor_strength(day, 45, prof, light=False, adjusted=True)
            target_z = (
                "Z3" if str(cand.get("target_hr_zone") or "") in ("Z3", "Z4", "Z5") else "Z2"
            )
            return build_no_equipment_indoor_cardio(
                day, duration_min=40, profile=prof, target_zone=target_z, adjusted=True
            )
        return _build_interval_or_endurance_run(day, 45, prof, adjusted=True, with_intervals=False)

    # MAINTAIN
    if planned is None:
        return None
    fixed = complete_steps(
        planned.model_copy(update={"id": f"session-{day.isoformat()}", "date": day})
    )
    return fixed


def build_fallback_rationale(
    verdict: CoachRuleVerdict,
    planned: TrainingSession | None,
    proposed: TrainingSession | None,
) -> str:
    """生成通俗可读的本地规则调课依据（不依赖 LLM）。"""
    orig = planned.name if planned else "原定休息"
    nxt = proposed.name if proposed else "休息"
    reasons = "；".join(verdict.reasons) or "依据近期生理恢复与训练负荷综合判定"
    if verdict.decision is CoachDecision.REST:
        return f"【休息】{reasons}。已将「{orig}」调整为「{nxt}」，确保充分恢复。"
    if verdict.decision is CoachDecision.DOWNGRADE:
        return f"【降级】{reasons}。为避免过度疲劳，建议将「{orig}」降级为「{nxt}」。"
    if verdict.decision is CoachDecision.UPGRADE_MAKEUP:
        return f"【进阶】{reasons}。建议将「{orig}」调整为「{nxt}」。"
    if verdict.decision is CoachDecision.WEATHER_SWAP:
        return f"【室内替代】{reasons}。已切换为「{nxt}」。"
    return f"【维持】{reasons}。今日保持「{nxt}」。"
