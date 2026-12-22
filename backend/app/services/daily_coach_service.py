"""每日动态调课服务（本地规则护栏 + 通用大模型微调 + 零断档兜底 + 一键确认同步课程库）。"""

from __future__ import annotations

import datetime as dt
import json
import logging
import uuid

from sqlmodel import Session, select

from app.adapters.llm import DEFAULT_SCOPE, LlmAdapter
from app.config import Settings
from app.db.models import DailyPlanProposalRow, DailyReportRow
from app.domain import rule_registry as rr
from app.domain.adjustment import apply_adjustment_name
from app.domain.daily_adjustment import (
    CoachDecision,
    CoachRuleInput,
    CoachRuleVerdict,
    evaluate_daily_adjustment,
    validate_session_against_verdict,
)
from app.domain.dates import local_now, local_today
from app.domain.environment_rules import evaluate_environment
from app.domain.indoor_cardio import NO_EQUIPMENT_CARDIO_PROMPT_HINT
from app.domain.load.acwr import load_metrics_on
from app.domain.plan_rules import valid_zone as _valid_zone
from app.domain.plan_transformer import build_fallback_rationale, transform_session_fallback
from app.domain.prescription import complete_steps
from app.domain.training_profile import GOAL_LABELS, hr_zones_for
from app.errors import AppError
from app.schemas.api import DailyProposalConfirmResponse, DailyProposalResponse, UploadResult
from app.schemas.domain import DailyReport, StrengthSet, TrainingSession
from app.schemas.enums import AuditCategory, ErrorCode, PriorityLevel, SessionStatus, Sport
from app.services.daily_plan_gate import (
    evaluate_daily_plan_gate,
    is_deload_week,
    week_day_context,
    yesterday_training_context,
)
from app.services.environment_service import fetch_environment, get_or_fetch_today_environment
from app.services.knowledge_service import search_knowledge
from app.services.plan_context import (
    confirm_and_save_session,
    latest_active_proposal,
    save_daily_report_mutation,
    training_streak_days,
)
from app.services.plan_context import upsert_session_row as _upsert_session_row
from app.services.plan_upload import upload_session
from app.services.reports.lifestyle_context import load_daily_lifestyle
from app.services.sse_bridge import HostBridgeDecision, evaluate_day_for_host
from app.storage.audit_store import record as audit
from app.storage.config_store import effective_llm_config, effective_training_profile
from app.storage.derived_store import all_latest_baselines, load_range
from app.storage.environment_store import get_environment
from app.storage.standard_store import get_standard, load_standard_range
from sse.nutrition import NutritionInput, build_nutrition_plan
from sse.schemas import DataTier, PrimaryGoal, SportModality

logger = logging.getLogger("hs.services.daily_coach")
_SPORTS = {s.value: s for s in Sport}
_DAILY_COACH_SYSTEM = (
    "你是严谨且耐心的个人耐力与力量运动教练。必须严格遵守规则引擎给出的"
    "调课结论与安全护栏（allowed_sports / max_hr_zone / max_duration_min / strength_forbidden），"
    "绝不超越安全上限；原定跑步除非天气强制室内或降级护栏，不得擅自替换成力量训练；"
    "生活建议方面可温和提示力量训练尽量在 19:30 前完成以减少睡前交感兴奋，但绝不因时间阻断力量课；"
    "组间休息按目标分层控制（最大力量 120–240s，减脂增肌 60–90s，肌耐力循环 30–60s），"
    "若昨日已进行力量训练仅温和提醒错开目标肌群并注意组间恢复（不做硬禁止）；昨日高强度跑次日禁止力量。"
    f"{NO_EQUIPMENT_CARDIO_PROMPT_HINT}"
    "营养补水、CR-09 禁忌与执教口令必须严格复述给定 JSON 中的 deterministic_nutrition "
    "与 knowledge_refs（严禁擅自改写蛋白/碳水克重区间或放宽规则限制，只做通俗解读与口令呈现）。"
    "输出必须是合法 JSON 对象。"
)
_DAILY_COACH_ASK = (
    "请严格在 rule_verdict 允许范围内输出 JSON："
    '{"sport":"running|strength|mobility|indoorCardio|null",'
    '"name":"训练名称（发生调整时以 调整 开头）","duration_min":int,'
    '"target_hr_zone":"Z1|Z2|Z3|Z4|Z5","warmup":[{"name":"...","duration_sec":int}],'
    '"main":[{"name":"...","duration_sec":int,"hr_zone":1,"hr_low":int,"hr_high":int}],'
    '"cooldown":[{"name":"...","duration_sec":int}],'
    '"strength":[{"exercise":"...","sets":int,"reps":int,"load_kg":float|null,"rest_sec":int}],'
    '"coach_rationale":"结合具体生理、负荷与营养补水情景的通俗教练解读'
    '（若为力量课可温和附带 19:30 前完课的生活建议、按目标组休及练后蛋白补给）"}。'
)


def _proposal_to_response(row: DailyPlanProposalRow) -> DailyProposalResponse:
    return DailyProposalResponse(
        id=row.id, date=row.date, kind=row.kind, decision=row.decision,
        readiness_score=row.readiness_score,
        original_session=TrainingSession(**row.original_session) if row.original_session else None,
        proposed_session=TrainingSession(**row.proposed_session) if row.proposed_session else None,
        evidence=dict(row.evidence or {}), coach_rationale=row.coach_rationale,
        source=row.source, status=row.status, garmin_workout_id=row.garmin_workout_id,
        confirmed_at=row.confirmed_at, created_at=row.created_at, updated_at=row.updated_at,
    )


def get_daily_proposal(session: Session, day: dt.date) -> DailyProposalResponse | None:
    row = latest_active_proposal(session, day)
    return _proposal_to_response(row) if row is not None else None


def _parse_strength(raw: object) -> list[StrengthSet] | None:
    if not isinstance(raw, list) or not raw:
        return None
    out: list[StrengthSet] = []
    for item in raw:
        if isinstance(item, dict):
            try:
                out.append(StrengthSet(**item))
            except Exception:  # noqa: BLE001
                continue
    return out or None


def _attach_report_today_plan(session: Session, day: dt.date, session_id: str | None) -> None:
    row = session.exec(select(DailyReportRow).where(DailyReportRow.date == day)).first()
    if row is None:
        return
    report = DailyReport(**row.payload)
    report.today_plan_id = session_id
    save_daily_report_mutation(session, row, report)


def _call_daily_coach_llm(
    session: Session, settings: Settings, day: dt.date,
    planned: TrainingSession | None, verdict: CoachRuleVerdict,
) -> tuple[TrainingSession | None, str] | None:
    llm_cfg = effective_llm_config(session, settings)
    adapter = LlmAdapter(settings, runtime=llm_cfg)
    if not adapter.ready:
        return None
    prof = effective_training_profile(session, settings)
    sd_today = get_standard(session, day)
    env_today = get_environment(session, day)
    modality = (
        SportModality.STRENGTH
        if (planned and planned.sport is Sport.STRENGTH)
        else SportModality.RUNNING
    )
    goal_p = str(prof.goal_priorities[0]) if prof.goal_priorities else "body_comp"
    sse_goal = (
        PrimaryGoal.HYPERTROPHY if "strength" in goal_p
        else (PrimaryGoal.ENDURANCE_PERFORMANCE if "endurance" in goal_p
              else PrimaryGoal.BODY_COMP_HEALTH)
    )
    det_nutr = build_nutrition_plan(
        NutritionInput(
            body_mass_kg=float((sd_today.weight_kg if sd_today else None) or 70.0),
            modality=modality,
            primary_goal=sse_goal,
            duration_min=float((planned.duration_min if planned else None) or 45.0),
            intensity_zone=str(
                (planned.target_hr_zone if planned else None) or verdict.max_hr_zone or "Z2"
            ),
            ambient_temp_c=env_today.temp_c if (env_today and env_today.available) else None,
            is_fat_loss_phase="fat" in goal_p or "body" in goal_p,
        )
    )
    cr_codes = [
        str(n).split(" ")[0]
        for n in (verdict.evidence.get("sse") or {}).get("concurrent_guardrails", [])
        if str(n).startswith("CR-")
    ]
    kb_hits = search_knowledge(
        settings.knowledge_db_path,
        query=planned.name if planned else "",
        tags=("strength" if modality is SportModality.STRENGTH else "running", "nutrition"),
        codes=cr_codes,
        limit=3,
    )
    context = {
        "date": day.isoformat(),
        "goal_priorities": [GOAL_LABELS[k] for k in prof.goal_priorities],
        "dumbbell_weights_kg": list(prof.dumbbell_weights_kg),
        "hr_zones_karvonen": [
            {"zone": z.name, "low_bpm": z.low_bpm, "high_bpm": z.high_bpm}
            for z in hr_zones_for(prof)
        ],
        "planned_session": (
            {"sport": planned.sport.value, "name": planned.name,
             "duration_min": planned.duration_min, "target_hr_zone": planned.target_hr_zone}
            if planned else None
        ),
        "deterministic_nutrition": det_nutr.to_prompt_dict(),
        "lifestyle_tips": ["力量训练可尽量安排在 19:30 前完成，减少晚间交感兴奋对睡眠的影响"],
        "knowledge_refs": [
            {"title": s.title, "section": s.section_path, "codes": s.codes, "excerpt": s.excerpt}
            for s in kb_hits
        ],
        "rule_verdict": {
            "decision": verdict.decision.value, "readiness_score": verdict.readiness_score,
            "max_hr_zone": verdict.max_hr_zone, "min_duration_min": verdict.min_duration_min,
            "max_duration_min": verdict.max_duration_min,
            "allowed_sports": list(verdict.allowed_sports),
            "strength_forbidden": verdict.strength_forbidden,
            "strength_forbidden_reason": verdict.strength_forbidden_reason,
            "reasons": verdict.reasons, "evidence": verdict.evidence,
            "makeup_candidate": verdict.makeup_candidate,
        },
    }
    try:
        data = adapter.chat_json(
            [
                {"role": "system", "content": _DAILY_COACH_SYSTEM},
                {"role": "user",
                 "content": json.dumps(context, ensure_ascii=False) + "\n" + _DAILY_COACH_ASK},
            ],
            model=llm_cfg.model_daily, max_tokens=1800,
            required_keys=("name", "duration_min", "coach_rationale"),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("每日动态调课 LLM 调用失败，切换本地规则模板: %s", exc)
        return None

    sport_raw = data.get("sport")
    if not sport_raw or sport_raw not in _SPORTS:
        return None
    raw_name = str(data.get("name") or "训练")
    if verdict.decision is not CoachDecision.MAINTAIN and planned is not None:
        raw_name = apply_adjustment_name(planned.name, raw_name)
    ts = complete_steps(
        TrainingSession(
            id=f"session-{day.isoformat()}", date=day, sport=_SPORTS[sport_raw], name=raw_name,
            warmup=list(data.get("warmup") or []), main=list(data.get("main") or []),
            cooldown=list(data.get("cooldown") or []),
            target_hr_zone=_valid_zone(data.get("target_hr_zone")) or verdict.max_hr_zone,
            strength=_parse_strength(data.get("strength")),
            duration_min=int(data.get("duration_min") or 0) or None,
            status=SessionStatus.DRAFT, upload_allowed=verdict.decision is not CoachDecision.REST,
        )
    )
    ok, errs = validate_session_against_verdict(ts, verdict, prof.dumbbell_weights_kg)
    if not ok:
        logger.warning("LLM 调课结果越过安全护栏 %s，回退本地规则模板", errs)
        return None

    audit(
        session, AuditCategory.MODEL_CHANGE, ref=day.isoformat(),
        detail={
            "purpose": "daily_coach_proposal", "scope": DEFAULT_SCOPE,
            "model": llm_cfg.model_daily, "result": "ok", "decision": verdict.decision.value,
        },
        audit_dir=settings.audit_dir,
    )
    rationale = str(data.get("coach_rationale") or "")
    if ts.sport is Sport.STRENGTH and rr.STRENGTH_LATEST_END_TIME not in rationale:
        rationale = f"{rationale} {rr.STRENGTH_ANTI_INSOMNIA_NOTE}".strip()
    return ts, rationale


def _build_rule_input(
    session: Session, day: dt.date, settings: Settings, *, env_max_age_sec: float = 0.0
) -> CoachRuleInput:
    sd = get_standard(session, day)
    baselines = all_latest_baselines(session)
    hrv_b, rhr_b = baselines.get("hrv_last_night_avg"), baselines.get("resting_heart_rate")
    recent_dailies = load_standard_range(
        session, day - dt.timedelta(days=3), day - dt.timedelta(days=1)
    )
    loads = {
        r.date: float(r.combined or 0.0)
        for r in load_range(session, day - dt.timedelta(days=84), day)
    }
    lm = load_metrics_on(loads, day)
    prof = effective_training_profile(session, settings)
    weather_indoor, weather_reason = False, None
    env = get_or_fetch_today_environment(session, day, settings, max_age_sec=env_max_age_sec)
    if env is not None:
        env_dec = evaluate_environment(
            temp_c=env.temp_c, is_rain=env.is_rain,
            is_snow=env.is_snow, weather_available=env.available,
        )
        weather_indoor = env_dec.indoor_required
        weather_reason = "；".join(env_dec.hard_reasons) or None

    planned, night_today, night_yest, missed = week_day_context(session, day)
    yest_sport, yest_high_run = yesterday_training_context(session, day, settings, prof)
    lifestyle = load_daily_lifestyle(session, day, settings, sd=sd)
    sleep_h = round(sd.sleep_duration_sec / 3600.0, 2) if (sd and sd.sleep_duration_sec) else None
    scores = tuple(int(d.sleep_score) for d in recent_dailies if d.sleep_score is not None)
    return CoachRuleInput(
        on_date=day, sleep_hours=sleep_h, sleep_score=sd.sleep_score if sd else None,
        hrv_last_night_avg=sd.hrv_last_night_avg if sd else None,
        hrv_status=sd.hrv_status if sd else None, hrv_low_upper=sd.hrv_low_upper if sd else None,
        hrv_baseline_mean=hrv_b.mean if hrv_b else None,
        hrv_baseline_std=hrv_b.std if hrv_b else None,
        hrv_baseline_mature=bool(hrv_b and hrv_b.mature),
        resting_heart_rate=sd.resting_heart_rate if sd else None,
        rhr_baseline_mean=rhr_b.mean if rhr_b else None,
        rhr_baseline_mature=bool(rhr_b and rhr_b.mature),
        body_battery_morning=sd.body_battery_morning if sd else None,
        recent_sleep_scores=scores,
        acwr=float(lm["acwr"]) if lm["acwr"] is not None else None,
        atl=float(lm["atl"] or 0.0), ctl=float(lm["ctl"] or 0.0), tsb=float(lm["tsb"] or 0.0),
        monotony_7d=float(lm["monotony_7d"]) if lm.get("monotony_7d") is not None else None,
        rest_days_streak=int(lm["rest_days_streak"] or 0),
        training_streak_days=training_streak_days(loads, day),
        planned_session=planned, yesterday_sport=yest_sport,
        yesterday_high_intensity_run=yest_high_run,
        is_night_shift_today=night_today or bool(lifestyle.get("night_shift_today")),
        is_night_shift_yesterday=night_yest or bool(lifestyle.get("night_shift_prev")),
        is_deload_week=is_deload_week(session, day),
        weather_force_indoor=weather_indoor, weather_reason=weather_reason,
        missed_sessions=missed, alcohol_prev=bool(lifestyle.get("alcohol_prev")),
        spo2_lowest=lifestyle.get("spo2_lowest"),
    )


def _readiness_grade_for(score: int) -> str:
    if score >= 80:
        return "excellent"
    if score >= 65:
        return "good"
    if score >= 45:
        return "fair"
    return "poor"


def _merge_sse_bridge_verdict(
    verdict: CoachRuleVerdict, inp: CoachRuleInput, bridge: HostBridgeDecision,
) -> CoachRuleVerdict:
    if bridge.arbitration.highest_priority == "P0":
        raise RuntimeError("每日调课服务严禁透出 P0 裁决")

    has_wearable = bridge.readiness.data_tier is not DataTier.TIER_0_SUBJECTIVE_ONLY
    decision = verdict.decision
    max_hr_zone = verdict.max_hr_zone
    strength_forbidden = verdict.strength_forbidden or bridge.strength_forbidden
    strength_reason = verdict.strength_forbidden_reason
    allowed = list(verdict.allowed_sports)
    reasons = list(verdict.reasons)

    if has_wearable:
        weather_swap_needed = (
            (bridge.force_indoor or inp.weather_force_indoor)
            and inp.planned_session is not None
            and inp.planned_session.sport is Sport.RUNNING
        )
        consec_str = inp.yesterday_sport == Sport.STRENGTH.value
        high_run_yest = inp.yesterday_high_intensity_run
        strength_forbidden = bool(bridge.strength_forbidden or high_run_yest)
        if bridge.strength_forbidden and not strength_reason:
            strength_reason = next(
                (n for n in bridge.policy_notes if "力量" in n),
                "SSE 策略护栏今日禁止力量训练",
            )
        elif high_run_yest:
            strength_reason = "昨日高强度跑，今日禁止力量训练"
        elif not strength_forbidden:
            strength_reason = None
        if consec_str:
            consec_note = "提醒：昨日已进行力量训练，今日可错开目标肌群并注意组间恢复"
            if consec_note not in reasons:
                reasons.append(consec_note)

        if bridge.host_priority is PriorityLevel.REST:
            decision = CoachDecision.REST
            max_hr_zone = "Z1"
            allowed = [Sport.MOBILITY.value]
            strength_forbidden = True
            strength_reason = strength_reason or "P1 休息日禁止力量训练"
        elif bridge.host_priority is PriorityLevel.REDUCE:
            decision = (
                CoachDecision.WEATHER_SWAP if weather_swap_needed else CoachDecision.DOWNGRADE
            )
            max_hr_zone = "Z2"
            allowed = (
                [Sport.INDOOR_CARDIO.value, Sport.MOBILITY.value]
                if weather_swap_needed
                else (
                    [Sport.RUNNING.value, Sport.MOBILITY.value]
                    if strength_forbidden
                    else [Sport.RUNNING.value, Sport.STRENGTH.value, Sport.MOBILITY.value]
                )
            )
        elif bridge.host_priority is PriorityLevel.PROGRESS:
            if weather_swap_needed:
                decision = CoachDecision.WEATHER_SWAP
                allowed = [Sport.INDOOR_CARDIO.value, Sport.MOBILITY.value]
            elif inp.is_night_shift_yesterday:
                decision = CoachDecision.DOWNGRADE
                allowed = [Sport.RUNNING.value, Sport.MOBILITY.value]
                if max_hr_zone not in ("Z1", "Z2"):
                    max_hr_zone = "Z2"
            else:
                decision = (
                    CoachDecision.MAINTAIN if inp.is_deload_week else CoachDecision.UPGRADE_MAKEUP
                )
                allowed = (
                    [Sport.RUNNING.value, Sport.MOBILITY.value]
                    if strength_forbidden
                    else [Sport.RUNNING.value, Sport.STRENGTH.value, Sport.MOBILITY.value]
                )
            if decision is not CoachDecision.DOWNGRADE and max_hr_zone in ("Z1", "Z2"):
                max_hr_zone = "Z4"
        else:
            if weather_swap_needed:
                decision = CoachDecision.WEATHER_SWAP
                allowed = [Sport.INDOOR_CARDIO.value, Sport.MOBILITY.value]
            elif inp.is_night_shift_yesterday:
                decision = CoachDecision.DOWNGRADE
                allowed = [Sport.RUNNING.value, Sport.MOBILITY.value]
                if max_hr_zone not in ("Z1", "Z2"):
                    max_hr_zone = "Z2"
            else:
                decision = CoachDecision.MAINTAIN
                allowed = (
                    [Sport.RUNNING.value, Sport.MOBILITY.value]
                    if strength_forbidden
                    else [Sport.RUNNING.value, Sport.STRENGTH.value, Sport.MOBILITY.value]
                )
            if (
                decision is not CoachDecision.DOWNGRADE
                and max_hr_zone in ("Z1", "Z2")
                and verdict.decision in (CoachDecision.REST, CoachDecision.DOWNGRADE)
            ):
                max_hr_zone = "Z4"
            # 若释放了旧规则的休息/降级误报，清除旧阻断理由避免自相矛盾
            if decision is not CoachDecision.DOWNGRADE and verdict.decision in (
                CoachDecision.REST, CoachDecision.DOWNGRADE
            ):
                reasons = [
                    "SSE 客观仲裁判定维持原计划（已释放旧规则误报）",
                ]
    elif strength_forbidden and Sport.STRENGTH.value in allowed:
        allowed = [s for s in allowed if s != Sport.STRENGTH.value] or [Sport.MOBILITY.value]

    max_dur = verdict.max_duration_min
    if bridge.max_duration_min is not None:
        max_dur = min(max_dur, bridge.max_duration_min) if max_dur else bridge.max_duration_min

    for note in [
        *bridge.acute_redline_triggers,
        *bridge.arbitration.arbitration_notes,
        *bridge.policy_notes,
    ]:
        if note not in reasons:
            reasons.append(note)

    ev = dict(verdict.evidence)
    ev["legacy_shadow"] = {"decision": verdict.decision.value}
    ev["sse"] = {
        "highest_priority": bridge.arbitration.highest_priority,
        "host_priority": bridge.host_priority.value,
        "progress_eligible": bridge.progress_eligible,
        "readiness_score": bridge.readiness.score,
        "readiness_zone": bridge.readiness.zone.value,
        "parasympathetic_saturation": bridge.readiness.parasympathetic_saturation,
        "aerobic_acwr_28d": bridge.aerobic_acwr,
        "strength_acwr_28d": bridge.strength_acwr,
        "concurrent_guardrails": list(bridge.concurrent_guardrails),
        "acute_redline_triggers": list(bridge.acute_redline_triggers),
        "policy_notes": list(bridge.policy_notes),
    }
    eff_score = (
        int(round(float(bridge.readiness.score))) if has_wearable else verdict.readiness_score
    )
    eff_grade = (
        _readiness_grade_for(eff_score)
        if (has_wearable and eff_score is not None)
        else verdict.readiness_grade
    )
    return CoachRuleVerdict(
        decision=decision,
        readiness_score=eff_score,
        readiness_grade=eff_grade,
        max_hr_zone=max_hr_zone,
        max_duration_min=max_dur,
        min_duration_min=verdict.min_duration_min,
        allowed_sports=tuple(allowed),
        reasons=reasons,
        evidence=ev,
        night_shift_protected=verdict.night_shift_protected,
        strength_forbidden=strength_forbidden,
        strength_forbidden_reason=strength_reason,
        makeup_candidate=verdict.makeup_candidate,
        weather_swap=bool(
            decision is CoachDecision.WEATHER_SWAP
            or (verdict.weather_swap and decision is not CoachDecision.REST)
        ),
    )


def _generate_daily_proposal_core(
    session: Session, day: dt.date, settings: Settings, *,
    use_llm: bool = True, require_report: bool = False,
    require_confirmed_week: bool = False, allow_blocked_none: bool = False,
    planned_time_hhmm: str | None = None, env_max_age_sec: float = 0.0,
) -> DailyProposalResponse | None:
    """每日计划唯一核心生成链路：统一门禁 → 规则判定/恢复日模板 → 落库与挂接日报。"""
    gate = evaluate_daily_plan_gate(
        session, day, settings,
        require_report=require_report, require_confirmed_week=require_confirmed_week,
    )
    if gate.blocked_reason is not None:
        if allow_blocked_none:
            return None
        raise AppError(ErrorCode.VALIDATION, gate.blocked_reason)

    prof = effective_training_profile(session, settings)
    inp = _build_rule_input(session, day, settings, env_max_age_sec=env_max_age_sec)
    verdict = evaluate_daily_adjustment(inp, prof)
    planned_mod = (
        SportModality.STRENGTH
        if (inp.planned_session and inp.planned_session.sport is Sport.STRENGTH)
        else SportModality.RUNNING
    )
    bridge = evaluate_day_for_host(
        session, day, settings,
        is_night_shift_today=inp.is_night_shift_today,
        is_night_shift_yesterday=inp.is_night_shift_yesterday,
        alcohol_prev=inp.alcohol_prev,
        spo2_lowest=inp.spo2_lowest,
        planned_time_hhmm=planned_time_hhmm,
        planned_modality=planned_mod,
    )
    verdict = _merge_sse_bridge_verdict(verdict, inp, bridge)
    if gate.force_recovery_day and verdict.decision is not CoachDecision.REST:
        verdict = CoachRuleVerdict(
            decision=CoachDecision.REST, readiness_score=verdict.readiness_score,
            readiness_grade=verdict.readiness_grade, max_hr_zone="Z1",
            max_duration_min=rr.RECOVERY_TEMPLATE_MAX_SEC // 60,
            min_duration_min=rr.RECOVERY_TEMPLATE_MIN_SEC // 60,
            allowed_sports=(Sport.MOBILITY.value,),
            reasons=(
                list(gate.risk.reasons)
                if (gate.risk and gate.risk.reasons)
                else verdict.reasons
            ),
            evidence=verdict.evidence, night_shift_protected=verdict.night_shift_protected,
            strength_forbidden=True, strength_forbidden_reason="休息日禁止力量训练",
        )

    use_fallback = (
        verdict.decision is CoachDecision.REST
        or (verdict.decision is CoachDecision.MAINTAIN and inp.planned_session is None)
        or not use_llm
    )
    llm_res = (
        None if use_fallback
        else _call_daily_coach_llm(session, settings, day, inp.planned_session, verdict)
    )
    if llm_res is not None:
        proposed, rationale, source = llm_res[0], llm_res[1], "llm"
    else:
        proposed = transform_session_fallback(day, inp.planned_session, verdict, prof)
        rationale = build_fallback_rationale(verdict, inp.planned_session, proposed)
        source = "fallback_rule"
    if proposed is not None and (gate.upload_blocked or verdict.decision is CoachDecision.REST):
        proposed = proposed.model_copy(update={"upload_allowed": False})

    now = local_now(settings).replace(tzinfo=None)
    for old in session.exec(
        select(DailyPlanProposalRow).where(
            DailyPlanProposalRow.date == day, DailyPlanProposalRow.status == "pending"
        )
    ).all():
        old.status, old.updated_at = "superseded", now
        session.add(old)

    orig_dump = inp.planned_session.model_dump(mode="json") if inp.planned_session else None
    row = DailyPlanProposalRow(
        id=f"prop-{day.isoformat()}-{uuid.uuid4().hex[:8]}", date=day, kind="daily_adjustment",
        decision=verdict.decision.value, readiness_score=verdict.readiness_score,
        original_session=orig_dump,
        proposed_session=proposed.model_dump(mode="json") if proposed else None,
        evidence={
            **verdict.evidence, "reasons": verdict.reasons,
            "readiness_grade": verdict.readiness_grade, "max_hr_zone": verdict.max_hr_zone,
            "max_duration_min": verdict.max_duration_min,
            "makeup_candidate": verdict.makeup_candidate,
        },
        coach_rationale=rationale, source=source, status="pending", created_at=now, updated_at=now,
    )
    session.add(row)
    session.commit()
    session.refresh(row)

    if proposed is not None:
        _upsert_session_row(session, proposed)
    _attach_report_today_plan(session, day, proposed.id if proposed else None)

    if gate.force_recovery_day and proposed is not None and gate.risk is not None:
        audit(
            session, AuditCategory.RISK, ref=day.isoformat(),
            detail={
                "op": "recovery_plan", "reason": "休息判定命中，输出 15–20min 轻度恢复日模板",
                "priority": gate.risk.priority.value, "data_state": gate.risk.data_state.value,
                "rules": gate.risk.triggered_rules, "session_id": proposed.id,
                "upload_allowed": False,
            },
            audit_dir=settings.audit_dir,
        )
    return _proposal_to_response(row)


def generate_daily_proposal(
    session: Session, day: dt.date, settings: Settings, *,
    use_llm: bool = True, planned_time_hhmm: str | None = None,
) -> DailyProposalResponse:
    """生成并落库今日动态调课建议单（绝不静默上传佳明）。"""
    res = _generate_daily_proposal_core(
        session, day, settings, use_llm=use_llm, planned_time_hhmm=planned_time_hhmm
    )
    assert res is not None
    return res


def refresh_today_weather_and_proposal(
    session: Session, target: dt.date, settings: Settings,
) -> None:
    """当日手动同步或重算日报后，现拉实时天气并自动刷新未确认的今日建议课表。"""
    if target != local_today(settings):
        return
    latest = session.exec(
        select(DailyPlanProposalRow)
        .where(DailyPlanProposalRow.date == target)
        .order_by(DailyPlanProposalRow.created_at.desc())  # type: ignore[attr-defined]
    ).first()
    if latest is None or latest.status not in ("confirmed", "kept_original", "synced"):
        try:
            generate_daily_proposal(session, target, settings, use_llm=False)
        except Exception as exc:  # noqa: BLE001
            logger.warning("联动刷新当日建议课表失败（跳过）: %s", exc)
            if getattr(settings, "qweather_ready", False):
                try:
                    fetch_environment(session, target, settings)
                except Exception as env_exc:  # noqa: BLE001
                    logger.warning("门控回退刷新当日实时天气失败（跳过）: %s", env_exc)
    elif getattr(settings, "qweather_ready", False):
        try:
            fetch_environment(session, target, settings)
        except Exception as exc:  # noqa: BLE001
            logger.warning("刷新当日实时天气失败（跳过）: %s", exc)


def confirm_daily_proposal(
    session: Session, proposal_id: str, settings: Settings, *,
    action: str = "confirm_proposed", edited_session: TrainingSession | None = None,
    sync_garmin: bool = True,
) -> DailyProposalConfirmResponse:
    """一键确认建议（或保持原计划 / 手动微调后确认），同步进佳明课程库（不排期）。"""
    if (row := session.get(DailyPlanProposalRow, proposal_id)) is None:
        raise AppError(ErrorCode.NOT_FOUND, f"调课建议不存在: {proposal_id}")
    if action == "keep_original":
        if row.original_session is None:
            raise AppError(ErrorCode.VALIDATION, "当天无原定计划，无法按原计划确认")
        chosen, new_status = TrainingSession(**row.original_session), "kept_original"
    else:
        base = edited_session.model_dump(mode="json") if edited_session else row.proposed_session
        chosen, new_status = (TrainingSession(**base) if base else None), "confirmed"

    is_rest = row.decision == CoachDecision.REST.value
    block_keep_original = action == "keep_original" and row.decision in (
        CoachDecision.REST.value,
        CoachDecision.DOWNGRADE.value,
        CoachDecision.WEATHER_SWAP.value,
    )
    allow_upload = not is_rest and not block_keep_original
    upload_res: UploadResult | None = None
    if chosen is not None:
        chosen = confirm_and_save_session(session, chosen, row.date, upload_allowed=allow_upload)
        _attach_report_today_plan(session, row.date, chosen.id)
        if sync_garmin and allow_upload:
            upload_res = upload_session(
                session, chosen.id, settings, schedule=False, force_update=True
            )
            if upload_res.garmin_workout_id:
                row.garmin_workout_id = upload_res.garmin_workout_id

    now = local_now(settings).replace(tzinfo=None)
    row.status = new_status
    if edited_session is not None and action == "confirm_proposed" and chosen is not None:
        row.proposed_session = chosen.model_dump(mode="json")
    row.confirmed_at = row.updated_at = now
    session.add(row)
    session.commit()
    session.refresh(row)

    audit(
        session, AuditCategory.PLAN_VERSION, ref=row.id,
        detail={
            "op": "confirm_daily_proposal", "action": action, "date": row.date.isoformat(),
            "sync_garmin": sync_garmin, "garmin_workout_id": row.garmin_workout_id,
        },
        audit_dir=settings.audit_dir,
    )
    return DailyProposalConfirmResponse(
        proposal=_proposal_to_response(row), session=chosen, garmin_upload=upload_res
    )
