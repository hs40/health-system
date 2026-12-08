"""每日动态调课服务（本地规则护栏 + 通用大模型微调 + 零断档兜底 + 一键确认同步课程库）。

核心链路：
1. 读取本地事实源（睡眠时长/评分、HRV 双轨偏离、静息心率趋势、晨起电量、
   ATL/CTL/TSB/ACWR、夜班轮班标记、和风天气硬约束、近期缺练账本、本周原定课表）；
2. 本地确定性规则引擎 ``evaluate_daily_adjustment`` 判定结论与安全护栏（大模型不可越界）；
3. 默认优先调用日常模型（``deepseek-chat``）给出结构化微调课表与通俗解读，
   经 ``validate_session_against_verdict`` 校验；不可用或越界时自动回退本地规则模板；
4. 仅落库 ``DailyPlanProposalRow(status="pending")`` + 草稿 ``TrainingSessionRow``，
   **绝不静默写手表**；用户前端一键确认后原位写入佳明课程库（``schedule=False``、不删旧课）。
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import uuid
from typing import Any

from sqlmodel import Session, select

from app.adapters.llm import DEFAULT_SCOPE, LlmAdapter
from app.config import Settings
from app.db.models import DailyPlanProposalRow, DailyReportRow, TrainingSessionRow, WeeklyPlanRow
from app.domain import rule_registry as rr
from app.domain.adjustment import apply_adjustment_name
from app.domain.coach_rules import (
    CoachDecision,
    CoachRuleInput,
    CoachRuleVerdict,
    evaluate_daily_adjustment,
    validate_session_against_verdict,
)
from app.domain.dates import week_start as _week_start_of
from app.domain.environment_rules import evaluate_environment
from app.domain.indoor_cardio import NO_EQUIPMENT_CARDIO_PROMPT_HINT
from app.domain.load.acwr import load_metrics_on
from app.domain.plan_rules import valid_zone as _valid_zone
from app.domain.plan_transformer import build_fallback_rationale, transform_session_fallback
from app.domain.prescription import complete_steps
from app.domain.training_profile import GOAL_LABELS, hr_zones_for
from app.errors import AppError
from app.schemas.api import (
    DailyProposalConfirmResponse,
    DailyProposalResponse,
    Plan12Week,
    UploadResult,
    WeeklyPlan,
)
from app.schemas.domain import DailyReport, StrengthSet, TrainingSession
from app.schemas.enums import AuditCategory, ErrorCode, SessionStatus, Sport
from app.services.plan_upload import upload_session
from app.services.reports.lifestyle_context import load_daily_lifestyle
from app.storage import raw_store
from app.storage.audit_store import record as audit
from app.storage.config_store import effective_llm_config, effective_training_profile
from app.storage.derived_store import all_latest_baselines, load_range
from app.storage.environment_store import get_environment
from app.storage.standard_store import get_standard, load_standard_range

logger = logging.getLogger("hs.services.daily_coach")

_SPORTS = {s.value: s for s in Sport}

_DAILY_COACH_SYSTEM = (
    "你是严谨且耐心的个人耐力与力量运动教练。必须严格遵守规则引擎给出的"
    "调课结论与安全护栏（allowed_sports / max_hr_zone / max_duration_min / strength_forbidden），"
    "绝不超越安全上限；原定跑步除非天气强制室内或降级护栏，不得擅自替换成力量训练；"
    "力量训练必须安排在 19:30 前完成，组间休息按目标分层控制"
    "（最大力量 120–240s，减脂增肌 60–90s，肌耐力循环 30–60s），"
    "严禁连续两天力量或高强度跑次日力量。"
    f"{NO_EQUIPMENT_CARDIO_PROMPT_HINT}"
    "营养与补水决策树（写入 coach_rationale）："
    "1) 短/中低强度且减脂期：仅充分补水与电解质，严禁额外喝含糖运动饮料抵消赤字；"
    "2) 高强间歇/大汗长跑：按体重丢失 150% 补含钠（~500 mg/L）液体，"
    "30min–2h 窗配 1.0–1.2 g/kg 碳水 + 10–20g 蛋白；"
    "3) 力量课后 2h 内保证 15–25g 优质蛋白，全天蛋白 1.6–2.0 g/kg/d 保瘦体重。"
    "输出必须是合法 JSON 对象。"
)


def _proposal_to_response(row: DailyPlanProposalRow) -> DailyProposalResponse:
    orig = TrainingSession(**row.original_session) if row.original_session else None
    prop = TrainingSession(**row.proposed_session) if row.proposed_session else None
    return DailyProposalResponse(
        id=row.id,
        date=row.date,
        kind=row.kind,
        decision=row.decision,
        readiness_score=row.readiness_score,
        original_session=orig,
        proposed_session=prop,
        evidence=dict(row.evidence or {}),
        coach_rationale=row.coach_rationale,
        source=row.source,
        status=row.status,
        garmin_workout_id=row.garmin_workout_id,
        confirmed_at=row.confirmed_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def get_daily_proposal(session: Session, day: dt.date) -> DailyProposalResponse | None:
    row = session.exec(
        select(DailyPlanProposalRow)
        .where(
            DailyPlanProposalRow.date == day,
            DailyPlanProposalRow.status != "superseded",
        )
        .order_by(DailyPlanProposalRow.created_at.desc())  # type: ignore[attr-defined]
    ).first()
    return _proposal_to_response(row) if row is not None else None


def _week_day_context(
    session: Session, day: dt.date
) -> tuple[TrainingSession | None, bool, bool, list[dict[str, Any]]]:
    """返回 (今日原计划, 今日是否夜班, 昨日是否夜班, 近4天缺练关键课列表)。"""
    ws_today = _week_start_of(day)
    ws_prev = _week_start_of(day - dt.timedelta(days=4))
    week_days_map: dict[dt.date, Any] = {}
    for ws in sorted({ws_prev, ws_today}):
        row = session.exec(
            select(WeeklyPlanRow)
            .where(
                WeeklyPlanRow.week_start == ws,
                WeeklyPlanRow.status == "confirmed",
            )
            .order_by(WeeklyPlanRow.version.desc())  # type: ignore[attr-defined]
        ).first()
        if row is not None:
            wp = WeeklyPlan(**row.payload)
            for d in wp.days:
                week_days_map[d.date] = d

    today_entry = week_days_map.get(day)
    yest_entry = week_days_map.get(day - dt.timedelta(days=1))
    planned = today_entry.session if today_entry is not None else None
    night_today = bool(today_entry.is_night_shift) if today_entry is not None else False
    night_yest = bool(yest_entry.is_night_shift) if yest_entry is not None else False

    missed: list[dict[str, Any]] = []
    for k in range(1, 5):
        past_d = day - dt.timedelta(days=k)
        past_entry = week_days_map.get(past_d)
        if past_entry is None or past_entry.session is None:
            continue
        rep_row = session.exec(
            select(DailyReportRow).where(DailyReportRow.date == past_d + dt.timedelta(days=1))
        ).first()
        comp = (rep_row.payload or {}).get("yesterday_completion") if rep_row else None
        if comp and comp.get("status") == "missed":
            missed.append(
                {
                    "date": past_d.isoformat(),
                    "name": past_entry.session.name,
                    "sport": past_entry.session.sport.value,
                    "duration_min": past_entry.session.duration_min,
                    "target_hr_zone": past_entry.session.target_hr_zone,
                }
            )
    return planned, night_today, night_yest, missed


def _yesterday_training_context(
    session: Session,
    day: dt.date,
    settings: Settings,
    prof,
) -> tuple[str | None, bool]:
    """判定昨日实际运动类型（若无活动记录则回退昨日课表），以及昨日是否为高强度跑。"""
    yest = day - dt.timedelta(days=1)
    garmin_root = settings.raw_data_dir / "garmin"
    acts = raw_store.read_raw_json(garmin_root, "activities", yest) or []
    z3_bounds = next((z for z in hr_zones_for(prof) if z.name == "Z3"), None)
    z3_low = z3_bounds.low_bpm if z3_bounds else 142

    if isinstance(acts, list) and acts:
        has_run = False
        has_strength = False
        high_run = False
        for a in acts:
            if not isinstance(a, dict):
                continue
            tk = str((a.get("activityType") or {}).get("typeKey") or "").lower()
            name = str(a.get("activityName") or "")
            avg_hr = a.get("averageHR")
            if "strength" in tk:
                has_strength = True
            elif "run" in tk:
                has_run = True
                if (avg_hr is not None and float(avg_hr) >= z3_low) or any(
                    kw in name for kw in ("间歇", "节奏", "阈值", "Z3", "Z4", "Z5", "strides")
                ):
                    high_run = True
        if has_strength:
            return Sport.STRENGTH.value, high_run
        if has_run:
            return Sport.RUNNING.value, high_run

    # 回退昨日周计划或已确认的当日训练记录
    yest_session = session.get(TrainingSessionRow, f"session-{yest.isoformat()}")
    if yest_session is not None:
        sp = yest_session.sport
        z_str = str((yest_session.payload or {}).get("target_hr_zone") or "").upper()
        high_run = sp == Sport.RUNNING.value and z_str in ("Z3", "Z4", "Z5")
        return sp, high_run

    ws_yest = _week_start_of(yest)
    wp_row = session.exec(
        select(WeeklyPlanRow)
        .where(
            WeeklyPlanRow.week_start == ws_yest,
            WeeklyPlanRow.status == "confirmed",
        )
        .order_by(WeeklyPlanRow.version.desc())  # type: ignore[attr-defined]
    ).first()
    if wp_row is not None:
        wp = WeeklyPlan(**wp_row.payload)
        entry = next((d for d in wp.days if d.date == yest), None)
        if entry is not None and entry.session is not None:
            sp = entry.session.sport.value
            z_str = str(entry.session.target_hr_zone or "").upper()
            high_run = sp == Sport.RUNNING.value and (
                z_str in ("Z3", "Z4", "Z5")
                or any(isinstance(s, dict) and s.get("repeat") for s in entry.session.main)
            )
            return sp, high_run
    return None, False
def _is_deload_week(session: Session, day: dt.date) -> bool:
    from app.db.models import Plan12WeekRow

    row = session.exec(
        select(Plan12WeekRow).order_by(  # type: ignore[attr-defined]
            Plan12WeekRow.start_date.desc(), Plan12WeekRow.version.desc()
        )
    ).first()
    if row is None:
        return False
    p12 = Plan12Week(**row.payload)
    ws = _week_start_of(day)
    return any(w.week_start == ws and w.phase == "deload" for w in p12.weeks)


def _parse_strength(raw: object) -> list[StrengthSet] | None:
    if not isinstance(raw, list) or not raw:
        return None
    out: list[StrengthSet] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            out.append(StrengthSet(**item))
        except Exception:  # noqa: BLE001
            continue
    return out or None


def _upsert_session_row(session: Session, ts: TrainingSession) -> None:
    existing = session.get(TrainingSessionRow, ts.id)
    if existing is None:
        session.add(
            TrainingSessionRow(
                id=ts.id,
                date=ts.date,
                sport=ts.sport.value,
                name=ts.name,
                payload=ts.model_dump(mode="json"),
                status=ts.status.value,
            )
        )
    else:
        existing.sport = ts.sport.value
        existing.name = ts.name
        existing.payload = ts.model_dump(mode="json")
        existing.status = ts.status.value
        session.add(existing)
    session.commit()


def _attach_report_today_plan(session: Session, day: dt.date, session_id: str | None) -> None:
    row = session.exec(select(DailyReportRow).where(DailyReportRow.date == day)).first()
    if row is None:
        return
    report = DailyReport(**row.payload)
    report.today_plan_id = session_id
    report.version += 1
    row.payload = report.model_dump(mode="json")
    row.version = report.version
    session.add(row)
    session.commit()


def _call_daily_coach_llm(
    session: Session,
    settings: Settings,
    day: dt.date,
    planned: TrainingSession | None,
    verdict: CoachRuleVerdict,
) -> tuple[TrainingSession | None, str] | None:
    """尝试调用日常模型生成符合安全护栏的微调课表；失败或越界返回 None 以触发本地兜底。"""
    llm_cfg = effective_llm_config(session, settings)
    adapter = LlmAdapter(settings, runtime=llm_cfg)
    if not adapter.ready:
        return None

    prof = effective_training_profile(session, settings)
    zones = [
        {"zone": z.name, "low_bpm": z.low_bpm, "high_bpm": z.high_bpm}
        for z in hr_zones_for(prof)
    ]
    context = {
        "date": day.isoformat(),
        "goal_priorities": [GOAL_LABELS[k] for k in prof.goal_priorities],
        "dumbbell_weights_kg": list(prof.dumbbell_weights_kg),
        "hr_zones_karvonen": zones,
        "planned_session": (
            {
                "sport": planned.sport.value,
                "name": planned.name,
                "duration_min": planned.duration_min,
                "target_hr_zone": planned.target_hr_zone,
            }
            if planned
            else None
        ),
        "rule_verdict": {
            "decision": verdict.decision.value,
            "readiness_score": verdict.readiness_score,
            "max_hr_zone": verdict.max_hr_zone,
            "min_duration_min": verdict.min_duration_min,
            "max_duration_min": verdict.max_duration_min,
            "allowed_sports": list(verdict.allowed_sports),
            "strength_forbidden": verdict.strength_forbidden,
            "strength_forbidden_reason": verdict.strength_forbidden_reason,
            "reasons": verdict.reasons,
            "evidence": verdict.evidence,
            "makeup_candidate": verdict.makeup_candidate,
        },
    }
    ask = (
        "请严格在 rule_verdict 允许范围内输出 JSON："
        '{"sport":"running|strength|mobility|indoorCardio|null",'
        '"name":"训练名称（发生调整时以 调整 开头）","duration_min":int,'
        '"target_hr_zone":"Z1|Z2|Z3|Z4|Z5",'
        '"warmup":[{"name":"...","duration_sec":int}],'
        '"main":[{"name":"...","duration_sec":int,"hr_zone":1,"hr_low":int,"hr_high":int}],'
        '"cooldown":[{"name":"...","duration_sec":int}],'
        '"strength":[{"exercise":"...","sets":int,"reps":int,"load_kg":float|null,"rest_sec":int}],'
        '"coach_rationale":"结合具体生理、负荷与营养补水情景的通俗教练解读'
        '（若为力量课请明确提示 19:30 前完成、按目标组休及练后蛋白补给）"}。'
    )
    try:
        data = adapter.chat_json(
            [
                {"role": "system", "content": _DAILY_COACH_SYSTEM},
                {"role": "user", "content": json.dumps(context, ensure_ascii=False) + "\n" + ask},
            ],
            model=llm_cfg.model_daily,
            max_tokens=1800,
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
            id=f"session-{day.isoformat()}",
            date=day,
            sport=_SPORTS[sport_raw],
            name=raw_name,
            warmup=list(data.get("warmup") or []),
            main=list(data.get("main") or []),
            cooldown=list(data.get("cooldown") or []),
            target_hr_zone=_valid_zone(data.get("target_hr_zone")) or verdict.max_hr_zone,
            strength=_parse_strength(data.get("strength")),
            duration_min=int(data.get("duration_min") or 0) or None,
            status=SessionStatus.DRAFT,
            upload_allowed=verdict.decision is not CoachDecision.REST,
        )
    )
    ok, errs = validate_session_against_verdict(ts, verdict, prof.dumbbell_weights_kg)
    if not ok:
        logger.warning("LLM 调课结果越过安全护栏 %s，回退本地规则模板", errs)
        return None

    audit(
        session,
        AuditCategory.MODEL_CHANGE,
        ref=day.isoformat(),
        detail={
            "purpose": "daily_coach_proposal",
            "scope": DEFAULT_SCOPE,
            "model": llm_cfg.model_daily,
            "result": "ok",
            "decision": verdict.decision.value,
        },
        audit_dir=settings.audit_dir,
    )
    rationale_txt = str(data.get("coach_rationale") or "")
    if ts.sport is Sport.STRENGTH and rr.STRENGTH_LATEST_END_TIME not in rationale_txt:
        rationale_txt = (
            f"{rationale_txt} {rr.STRENGTH_ANTI_INSOMNIA_NOTE}".strip()
        )
    return ts, rationale_txt


def _build_rule_input(session: Session, day: dt.date, settings: Settings) -> CoachRuleInput:
    sd = get_standard(session, day)
    baselines = all_latest_baselines(session)
    hrv_b = baselines.get("hrv_last_night_avg")
    rhr_b = baselines.get("resting_heart_rate")

    recent_dailies = load_standard_range(
        session, day - dt.timedelta(days=3), day - dt.timedelta(days=1)
    )
    recent_scores = tuple(
        int(d.sleep_score) for d in recent_dailies if d.sleep_score is not None
    )

    loads_rows = load_range(session, day - dt.timedelta(days=56), day)
    loads = {r.date: float(r.combined or 0.0) for r in loads_rows}
    lm = load_metrics_on(loads, day)
    training_streak = 0
    for k in range(1, 15):
        if float(loads.get(day - dt.timedelta(days=k), 0.0)) > 10.0:
            training_streak += 1
        else:
            break

    prof = effective_training_profile(session, settings)
    env = get_environment(session, day)
    if env is not None:
        env_dec = evaluate_environment(
            temp_c=env.temp_c,
            is_rain=env.is_rain,
            is_snow=env.is_snow,
            weather_available=env.available,
        )
        weather_indoor = env_dec.indoor_required
        weather_reason = "；".join(env_dec.hard_reasons) or None
    else:
        weather_indoor = False
        weather_reason = None

    planned, night_today, night_yest, missed = _week_day_context(session, day)
    yest_sport, yest_high_run = _yesterday_training_context(session, day, settings, prof)
    lifestyle = load_daily_lifestyle(session, day, settings, sd=sd)
    night_today = night_today or bool(lifestyle.get("night_shift_today"))
    night_yest = night_yest or bool(lifestyle.get("night_shift_prev"))
    sleep_h = (
        round(sd.sleep_duration_sec / 3600.0, 2)
        if (sd is not None and sd.sleep_duration_sec)
        else None
    )
    return CoachRuleInput(
        on_date=day,
        sleep_hours=sleep_h,
        sleep_score=sd.sleep_score if sd else None,
        hrv_last_night_avg=sd.hrv_last_night_avg if sd else None,
        hrv_status=sd.hrv_status if sd else None,
        hrv_low_upper=sd.hrv_low_upper if sd else None,
        hrv_baseline_mean=hrv_b.mean if hrv_b else None,
        hrv_baseline_std=hrv_b.std if hrv_b else None,
        hrv_baseline_mature=bool(hrv_b and hrv_b.mature),
        resting_heart_rate=sd.resting_heart_rate if sd else None,
        rhr_baseline_mean=rhr_b.mean if rhr_b else None,
        rhr_baseline_mature=bool(rhr_b and rhr_b.mature),
        body_battery_morning=sd.body_battery_morning if sd else None,
        recent_sleep_scores=recent_scores,
        acwr=float(lm["acwr"]) if lm["acwr"] is not None else None,
        atl=float(lm["atl"] or 0.0),
        ctl=float(lm["ctl"] or 0.0),
        tsb=float(lm["tsb"] or 0.0),
        monotony_7d=float(lm["monotony_7d"]) if lm.get("monotony_7d") is not None else None,
        rest_days_streak=int(lm["rest_days_streak"] or 0),
        training_streak_days=training_streak,
        planned_session=planned,
        yesterday_sport=yest_sport,
        yesterday_high_intensity_run=yest_high_run,
        is_night_shift_today=night_today,
        is_night_shift_yesterday=night_yest,
        is_deload_week=_is_deload_week(session, day),
        weather_force_indoor=weather_indoor,
        weather_reason=weather_reason,
        missed_sessions=missed,
        alcohol_prev=bool(lifestyle.get("alcohol_prev")),
        spo2_lowest=lifestyle.get("spo2_lowest"),
    )


def generate_daily_proposal(
    session: Session,
    day: dt.date,
    settings: Settings,
    *,
    use_llm: bool = True,
) -> DailyProposalResponse:
    """生成并落库今日动态调课建议单（绝不静默上传佳明）。"""
    prof = effective_training_profile(session, settings)
    inp = _build_rule_input(session, day, settings)
    verdict = evaluate_daily_adjustment(inp, prof)

    proposed: TrainingSession | None = None
    rationale = ""
    source = "fallback_rule"

    if (
        verdict.decision is CoachDecision.REST
        or (verdict.decision is CoachDecision.MAINTAIN and inp.planned_session is None)
        or not use_llm
    ):
        proposed = transform_session_fallback(day, inp.planned_session, verdict, prof)
        rationale = build_fallback_rationale(verdict, inp.planned_session, proposed)
    else:
        llm_res = _call_daily_coach_llm(session, settings, day, inp.planned_session, verdict)
        if llm_res is not None:
            proposed, rationale = llm_res
            source = "llm"
        else:
            proposed = transform_session_fallback(day, inp.planned_session, verdict, prof)
            rationale = build_fallback_rationale(verdict, inp.planned_session, proposed)

    # 将同日未决的旧建议单标为 superseded
    old_pending = session.exec(
        select(DailyPlanProposalRow).where(
            DailyPlanProposalRow.date == day,
            DailyPlanProposalRow.status == "pending",
        )
    ).all()
    now = dt.datetime.now()
    for old in old_pending:
        old.status = "superseded"
        old.updated_at = now
        session.add(old)

    row = DailyPlanProposalRow(
        id=f"prop-{day.isoformat()}-{uuid.uuid4().hex[:8]}",
        date=day,
        kind="daily_adjustment",
        decision=verdict.decision.value,
        readiness_score=verdict.readiness_score,
        original_session=(
            inp.planned_session.model_dump(mode="json") if inp.planned_session else None
        ),
        proposed_session=proposed.model_dump(mode="json") if proposed else None,
        evidence={
            **verdict.evidence,
            "reasons": verdict.reasons,
            "readiness_grade": verdict.readiness_grade,
            "max_hr_zone": verdict.max_hr_zone,
            "max_duration_min": verdict.max_duration_min,
            "makeup_candidate": verdict.makeup_candidate,
        },
        coach_rationale=rationale,
        source=source,
        status="pending",
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    session.commit()
    session.refresh(row)

    if proposed is not None:
        _upsert_session_row(session, proposed)
        _attach_report_today_plan(session, day, proposed.id)
    else:
        _attach_report_today_plan(session, day, None)

    return _proposal_to_response(row)


def confirm_daily_proposal(
    session: Session,
    proposal_id: str,
    settings: Settings,
    *,
    action: str = "confirm_proposed",
    edited_session: TrainingSession | None = None,
    sync_garmin: bool = True,
) -> DailyProposalConfirmResponse:
    """用户一键确认建议（或保持原计划 / 手动微调后确认），同步进佳明课程库（不排期）。"""
    row = session.get(DailyPlanProposalRow, proposal_id)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, f"调课建议不存在: {proposal_id}")

    chosen: TrainingSession | None
    if action == "keep_original":
        if row.original_session is None:
            raise AppError(ErrorCode.VALIDATION, "当天无原定计划，无法按原计划确认")
        chosen = TrainingSession(**row.original_session)
        new_status = "kept_original"
    else:
        base_dict = (
            edited_session.model_dump(mode="json") if edited_session else row.proposed_session
        )
        chosen = TrainingSession(**base_dict) if base_dict else None
        new_status = "confirmed"

    now = dt.datetime.now()
    upload_res: UploadResult | None = None
    if chosen is not None:
        chosen = complete_steps(
            chosen.model_copy(
                update={
                    "id": f"session-{row.date.isoformat()}",
                    "date": row.date,
                    "status": SessionStatus.CONFIRMED,
                    "upload_allowed": True,
                }
            )
        )
        _upsert_session_row(session, chosen)
        _attach_report_today_plan(session, row.date, chosen.id)

        if sync_garmin:
            upload_res = upload_session(
                session,
                chosen.id,
                settings,
                schedule=False,
                force_update=True,
            )
            if upload_res.garmin_workout_id:
                row.garmin_workout_id = upload_res.garmin_workout_id

    row.status = new_status
    if edited_session is not None and action == "confirm_proposed" and chosen is not None:
        row.proposed_session = chosen.model_dump(mode="json")
    row.confirmed_at = now
    row.updated_at = now
    session.add(row)
    session.commit()
    session.refresh(row)

    audit(
        session,
        AuditCategory.PLAN_VERSION,
        ref=row.id,
        detail={
            "op": "confirm_daily_proposal",
            "action": action,
            "date": row.date.isoformat(),
            "sync_garmin": sync_garmin,
            "garmin_workout_id": row.garmin_workout_id,
        },
        audit_dir=settings.audit_dir,
    )
    return DailyProposalConfirmResponse(
        proposal=_proposal_to_response(row),
        session=chosen,
        garmin_upload=upload_res,
    )
