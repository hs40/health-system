"""确定性调课课表转换器（大模型超时/不可用/越界时的零断档兜底，纯函数无 IO）。"""

from __future__ import annotations

import datetime as dt
from typing import Any

from app.domain import rule_registry as rr
from app.domain.daily_adjustment import CoachDecision, CoachRuleVerdict
from app.domain.indoor_cardio import (
    build_no_equipment_indoor_cardio,
    format_session_name,
    z_bpm_text,
)
from app.domain.prescription import complete_steps
from app.domain.strength_templates import build_strength_session
from app.domain.training_profile import TrainingProfile, zone_bounds
from app.domain.warmup_templates import build_ramp_warmup, build_static_cooldown
from app.schemas.domain import TrainingSession
from app.schemas.enums import SessionStatus, Sport

_RATIONALE_TPL: dict[CoachDecision, str] = {
    CoachDecision.REST: "【休息】{reasons}。已将「{orig}」调整为「{nxt}」，确保充分恢复。",
    CoachDecision.DOWNGRADE: "【降级】{reasons}。为避免过度疲劳，建议将「{orig}」降级为「{nxt}」。",
    CoachDecision.UPGRADE_MAKEUP: "【进阶】{reasons}。建议将「{orig}」调整为「{nxt}」。",
    CoachDecision.WEATHER_SWAP: "【室内替代】{reasons}。已切换为「{nxt}」。",
    CoachDecision.MAINTAIN: "【维持】{reasons}。今日保持「{nxt}」。",
}


def _hr_step(
    name: str, sec: int, z: int, bounds: tuple[int, int], *, kind: str | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "name": name, "duration_sec": sec, "hr_zone": z, "hr_low": bounds[0], "hr_high": bounds[1],
    }
    if kind is not None:
        out["kind"] = kind
    return out


def _mk_run(
    day: dt.date, title: str, zone: str, dur: int, warm_kind: str, warm_s: int, cool_s: int,
    main: list[dict[str, Any]], prof: TrainingProfile, *, adjusted: bool,
) -> TrainingSession:
    return TrainingSession(
        id=f"session-{day.isoformat()}", date=day, sport=Sport.RUNNING,
        name=format_session_name(day, title, adjusted=adjusted), target_hr_zone=zone,
        duration_min=dur, warmup=build_ramp_warmup(warm_kind, profile=prof, total_sec=warm_s),
        main=main, cooldown=build_static_cooldown("running", total_sec=cool_s),
        status=SessionStatus.DRAFT, upload_allowed=True,
    )


def _build_run(
    day: dt.date, dur: int, prof: TrainingProfile, *,
    mode: str, adjusted: bool,
) -> TrainingSession:
    z2 = zone_bounds("Z2", prof) or (129, 142)
    if mode == "interval":
        z3 = zone_bounds("Z3", prof) or (142, 154)
        steps = [
            _hr_step(f"有氧间歇快跑 ({z3[0]}~{z3[1]} bpm)", 240, 3, z3, kind="interval"),
            _hr_step(f"慢跑主动恢复 ({z2[0]}~{z2[1]} bpm)", 120, 2, z2, kind="recovery"),
        ]
        return _mk_run(
            day, f"4×4min 有氧间歇跑 {z_bpm_text('Z3', prof)}", "Z3", 42,
            "run_interval", 480, 360, [{"repeat": 4, "steps": steps}], prof, adjusted=adjusted,
        )
    if mode == "endurance":
        step = _hr_step(f"稳定有氧跑 ({z2[0]}~{z2[1]} bpm)", max(1200, dur * 60 - 600), 2, z2)
        return _mk_run(
            day, f"有氧耐力长跑 {dur}min {z_bpm_text('Z2', prof)}", "Z2", dur,
            "run_easy", 480, 360, [step], prof, adjusted=adjusted,
        )
    step = _hr_step(f"Z2 有氧轻松跑 ({z2[0]}~{z2[1]} bpm)", max(600, dur * 60 - 600), 2, z2)
    return _mk_run(
        day, f"有氧轻松跑 {dur}min {z_bpm_text('Z2', prof)}", "Z2", dur,
        "run_easy", 300, 300, [step], prof, adjusted=adjusted,
    )


def _build_mobility_session(day: dt.date, dur: int, *, adjusted: bool) -> TrainingSession:
    title = format_session_name(day, f"主动恢复与全身柔韧拉伸 {dur}min", adjusted=adjusted)
    return TrainingSession(
        id=f"session-{day.isoformat()}", date=day, sport=Sport.MOBILITY, name=title,
        target_hr_zone="Z1", duration_min=dur,
        warmup=[{"name": "深呼吸与颈肩胸椎灵活性", "duration_sec": 240}],
        main=[
            {
                "name": "髋关节与腘绳肌动态/静态拉伸",
                "duration_sec": max(300, dur * 30), "hr_zone": 1,
            },
            {"name": "股四头肌、小腿与背部筋膜放松", "duration_sec": max(240, dur * 20)},
        ],
        cooldown=[{"name": "腹式呼吸放松", "duration_sec": 120}],
        status=SessionStatus.DRAFT, upload_allowed=True,
    )


def _build_indoor_strength(
    day: dt.date, dur: int, prof: TrainingProfile, *, light: bool, adjusted: bool
) -> TrainingSession:
    return build_strength_session(
        day, "deload" if light else "build", prof,
        focus_max=False, session_variant="A", adjusted=adjusted,
    ).model_copy(update={"duration_min": min(prof.session_max_minutes, dur)})


def transform_session_fallback(
    day: dt.date, planned: TrainingSession | None, verdict: CoachRuleVerdict,
    profile: TrainingProfile | None = None,
) -> TrainingSession | None:
    """大模型不可用或越界时，按确定性规则转换生成完整可执行课表。"""
    prof, d = profile or TrainingProfile(), verdict.decision
    if d is CoachDecision.REST:
        return _build_mobility_session(
            day, rr.RECOVERY_TEMPLATE_MAX_SEC // 60, adjusted=planned is not None
        ).model_copy(update={
            "target_hr_zone": rr.RECOVERY_TEMPLATE_ZONE,
            "rationale": rr.RECOVERY_TEMPLATE_NOTE, "upload_allowed": False,
        })
    if d is CoachDecision.DOWNGRADE:
        if planned is None:
            return _build_mobility_session(day, 25, adjusted=False)
        if planned.sport == Sport.INDOOR_CARDIO or (
            planned.sport == Sport.RUNNING and verdict.weather_swap
        ):
            return build_no_equipment_indoor_cardio(
                day, duration_min=25, profile=prof, target_zone="Z2", easy_only=True, adjusted=True,
            )
        if planned.sport == Sport.RUNNING:
            return _build_run(day, 25, prof, mode="easy", adjusted=True)
        if planned.sport == Sport.STRENGTH and not verdict.strength_forbidden:
            return _build_indoor_strength(day, 30, prof, light=True, adjusted=True)
        return _build_mobility_session(day, 25, adjusted=True)
    if d is CoachDecision.WEATHER_SWAP:
        base_dur = int((planned.duration_min if planned else None) or 40)
        dur = max(30, min(prof.session_max_minutes, base_dur))
        tz = (planned.target_hr_zone if planned else None) or "Z2"
        return build_no_equipment_indoor_cardio(
            day, duration_min=dur, profile=prof, target_zone=tz, adjusted=planned is not None,
        )
    if d is CoachDecision.UPGRADE_MAKEUP:
        if verdict.makeup_candidate or verdict.weather_swap:
            c = verdict.makeup_candidate or {}
            if str(c.get("sport") or "") == Sport.STRENGTH.value and not verdict.strength_forbidden:
                return _build_indoor_strength(day, 45, prof, light=False, adjusted=True)
            is_iv = str(c.get("target_hr_zone") or "") in ("Z3", "Z4", "Z5")
            if verdict.weather_swap:
                return build_no_equipment_indoor_cardio(
                    day, duration_min=40, profile=prof,
                    target_zone="Z3" if is_iv else "Z2", adjusted=True,
                )
            dur = max(45, min(60, int(c.get("duration_min") or 45)))
            return _build_run(
                day, dur, prof, mode="interval" if is_iv else "endurance", adjusted=True
            )
        return _build_run(day, 45, prof, mode="endurance", adjusted=True)
    if planned is None:
        return None
    updates: dict[str, Any] = {"id": f"session-{day.isoformat()}", "date": day}
    if planned.sport in (Sport.RUNNING, Sport.INDOOR_CARDIO) and not planned.target_hr_zone:
        updates["target_hr_zone"] = "Z2"
    return complete_steps(planned.model_copy(update=updates))


def build_fallback_rationale(
    verdict: CoachRuleVerdict, planned: TrainingSession | None, proposed: TrainingSession | None,
) -> str:
    """生成通俗可读的本地规则调课依据（不依赖 LLM）。"""
    tpl = _RATIONALE_TPL.get(verdict.decision, _RATIONALE_TPL[CoachDecision.MAINTAIN])
    return tpl.format(
        reasons="；".join(verdict.reasons) or "依据近期生理恢复与训练负荷综合判定",
        orig=planned.name if planned else "原定休息",
        nxt=proposed.name if proposed else "休息",
    )
