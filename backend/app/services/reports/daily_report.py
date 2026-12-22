"""日报生成 + 周计划卡片 + 冲突检测。"""

from __future__ import annotations

import datetime as dt

from sqlmodel import Session, select

from app.config import Settings
from app.db.models import AuditEventRow, DailyReportRow, TrainingConflictRow, TrainingSessionRow
from app.domain.adjustment import (
    ADJUSTMENT_PREFIX,
    DailyAdjustment,
    apply_adjustment_name,
    card_view,
    day_reason,
    judge_day,
)
from app.domain.algo_version import algo_versions
from app.domain.baseline import compute_all
from app.domain.dates import local_now
from app.domain.dates import week_start as _week_start_of
from app.domain.load import SPORT_TIERS, TIER_COUNTED, hr_mod
from app.domain.load.types import VS_INSUFFICIENT, VS_UNREGISTERED
from app.domain.quality import REQUIRED_METRICS, grade
from app.domain.risk import RECOVERY_ADVISORY, RiskInput, evaluate
from app.domain.rule_registry import ACWR_STALE_WINDOW_DAYS
from app.errors import AppError
from app.schemas.api import WeeklyPlan
from app.schemas.domain import DailyReport, DataConflict, StandardDaily, WeekPlanDay
from app.schemas.enums import AuditCategory, ErrorCode, PriorityLevel, QualityGrade, QualityLevel
from app.services.load_service import standardize_day_activities
from app.services.plan_context import latest_weekly_plan, training_streak_days
from app.services.report_link import build_strategy_link
from app.services.reports.daily_load import latest_weight, loads_and_acwr
from app.services.reports.goal_progress import load_goal_progress
from app.services.reports.lifestyle_context import load_daily_lifestyle
from app.services.reports.report_store import _persist
from app.services.sse_bridge import HostBridgeDecision, evaluate_day_for_host
from app.storage import raw_store
from app.storage.config_store import effective_training_profile
from app.storage.derived_store import load_acwr, load_range, upsert_baselines
from app.storage.standard_store import get_standard, load_standard_range
from app.storage.task_state import blocking_recompute_task
from sse.schemas import DataTier, SportModality

_BASELINE_HISTORY_START = dt.date(1970, 1, 1)
_VERIFY_NOTE = {
    VS_INSUFFICIENT: "可比性尚未验证（分值为可计算值，照常计入）",
    VS_UNREGISTERED: "可比性待验证（无专属公式，按通用公式兜底，分照常计入）",
}
_GARMIN_TO_PLAN_SPORT = {
    "running": "running", "strength_training": "strength", "indoor_cardio": "indoorCardio",
}


def _present_metrics(sd: StandardDaily, level: QualityLevel) -> set[str]:
    return {m for m in REQUIRED_METRICS[level] if getattr(sd, m, None) is not None}


def _plan_sport(type_key: str | None) -> str | None:
    return _GARMIN_TO_PLAN_SPORT.get(type_key, type_key) if type_key else None


def _hrv_balanced_streak(dailies: list, day: dt.date) -> int:
    by_date = {d.date: d.hrv_status for d in dailies if d.date <= day}
    streak, cur = 0, day
    while by_date.get(cur) == "BALANCED" and streak <= 30:
        streak += 1
        cur -= dt.timedelta(days=1)
    return streak


def _risk_input(
    day: dt.date, sd: StandardDaily, baselines: dict, *, session: Session,
    acwr_snap=None, dailies: list | None = None,
    missing_critical: list[str] | None = None, conflicts: list[str] | None = None,
) -> RiskInput:
    """组装风险判定输入；ACWR 缺失时向前回落最多 3 天并标记 acwr_stale。"""
    del missing_critical
    hrv_b, rhr_b = baselines.get("hrv_last_night_avg"), baselines.get("resting_heart_rate")
    acwr_ratio = acwr_snap.ratio if acwr_snap is not None else None
    acwr_source_date = day if acwr_ratio is not None else None
    acwr_stale = False
    if acwr_ratio is None:
        for k in range(1, ACWR_STALE_WINDOW_DAYS + 1):
            snap = load_acwr(session, day - dt.timedelta(days=k))
            if snap is not None and snap.ratio is not None:
                acwr_ratio, acwr_source_date, acwr_stale = snap.ratio, snap.date, True
                break

    loads_14 = {
        r.date: float(r.combined or 0.0)
        for r in load_range(session, day - dt.timedelta(days=14), day - dt.timedelta(days=1))
    }
    return RiskInput(
        on_date=day, acwr_ratio=acwr_ratio, acwr_stale=acwr_stale,
        acwr_source_date=acwr_source_date, hrv_status=sd.hrv_status,
        hrv_last_night_avg=sd.hrv_last_night_avg,
        hrv_baseline=hrv_b.mean if hrv_b is not None and hrv_b.mature else None,
        hrv_balanced_streak=_hrv_balanced_streak(dailies or [], day),
        resting_heart_rate=sd.resting_heart_rate,
        rhr_baseline=rhr_b.mean if rhr_b is not None and rhr_b.mature else None,
        sleep_score=sd.sleep_score, body_battery_morning=sd.body_battery_morning,
        hrv_low_upper=sd.hrv_low_upper, hrv_balanced_high=sd.hrv_balanced_high,
        conflicts=list(conflicts or []),
        sleep_hours=round(sd.sleep_duration_sec / 3600.0, 2) if sd.sleep_duration_sec else None,
        tsb=acwr_snap.tsb_42d if acwr_snap is not None else None,
        monotony_7d=acwr_snap.monotony_7d if acwr_snap is not None else None,
        training_streak_days=training_streak_days(loads_14, day),
        hrv_baseline_std=hrv_b.std if hrv_b is not None else None,
        hrv_baseline_mature=bool(hrv_b and hrv_b.mature),
        rhr_baseline_mature=bool(rhr_b and rhr_b.mature),
    )


def _sync_errors_from_audit(session: Session, day: dt.date) -> dict[str, str]:
    row = session.exec(
        select(AuditEventRow)
        .where(
            AuditEventRow.category == AuditCategory.DATA_SOURCE.value,
            AuditEventRow.ref == day.isoformat(),
        )
        .order_by(AuditEventRow.at.desc())  # type: ignore[attr-defined]
    ).first()
    errors = (row.detail or {}).get("errors") if row else None
    return {str(k): str(v) for k, v in (errors or {}).items()}


def detect_day_conflicts(sd: StandardDaily) -> list[DataConflict]:
    if len({r.source for r in sd.source_refs}) < 2:
        return []
    raise NotImplementedError(
        "多源读数尚未接入：请先实现逐源读取（raw/<source>/...）再放开冲突检测"
    )


def persist_conflicts(session: Session, day: dt.date, conflicts: list[DataConflict]) -> None:
    for c in conflicts:
        kept = next((x for x in c.values if "kept_value" in x), {})
        session.add(
            TrainingConflictRow(
                date=day, metric=c.metric, severity=c.severity.value,
                resolution=c.resolution.value, kept_source=str(kept.get("kept_source", "")),
                kept_value={"value": kept.get("kept_value")}, detail={"values": c.values},
            )
        )
    if conflicts:
        session.commit()


def _week_plan(session: Session, day: dt.date) -> list[WeekPlanDay] | None:
    ws = _week_start_of(day)
    wp = latest_weekly_plan(session, ws, confirmed_only=True)
    days: list[WeekPlanDay] = list(wp.days) if (wp and wp.days) else []
    if day.weekday() == 0:
        prev_wp = latest_weekly_plan(session, ws - dt.timedelta(days=7), confirmed_only=True)
        if prev_wp and prev_wp.days:
            seen = {d.date for d in days}
            days = [d for d in prev_wp.days if d.date not in seen] + days
    return days or None


def _day_actual_summary(settings: Settings, day: dt.date) -> str | None:
    raw = raw_store.read_raw_json(settings.raw_data_dir / "garmin", "activities", day) or []
    parts = [
        f"{(a.get('activityType') or {}).get('typeKey') or 'other'} {mins}min"
        for a in raw
        if (mins := round(float(a.get("durationSeconds") or a.get("duration") or 0) / 60.0)) > 0
    ]
    return "；".join(parts) if parts else None


def build_week_cards(session: Session, settings: Settings, plan: WeeklyPlan) -> dict[str, dict]:
    """周计划卡片视图：逐日 card_view（现算不落库；调整日附完整调整详情）。"""
    cards: dict[str, dict] = {}
    for d in plan.days:
        day, planned_name = d.date, d.session.name if d.session else None
        row = session.get(TrainingSessionRow, f"session-{day.isoformat()}")
        rep = session.exec(select(DailyReportRow).where(DailyReportRow.date == day)).first()
        reason = (rep.payload or {}).get("adjustment_reason") if rep else None
        adjusted = bool(reason) or (row is not None and row.name.startswith(ADJUSTMENT_PREFIX))
        adjustments = (
            [
                DailyAdjustment(
                    date=day, original_name=planned_name or "",
                    adjusted_name=apply_adjustment_name(planned_name or "", row.name),
                    reason=reason or "", report_ref=f"daily:{day.isoformat()}",
                    actual=_day_actual_summary(settings, day),
                )
            ]
            if adjusted and row is not None else []
        )
        cards[day.isoformat()] = card_view(planned_name, adjustments, date=day)
    return cards


def _yesterday_completion(session: Session, day: dt.date, settings: Settings) -> dict | None:
    y = day - dt.timedelta(days=1)
    planned_day = next((d for d in (_week_plan(session, y) or []) if d.date == y), None)
    planned = planned_day.session if planned_day else None
    eff_sport = planned.sport.value if planned else None
    eff_min, eff_zone = (planned.duration_min, planned.target_hr_zone) if planned else (None, None)

    adjusted = False
    if (daily_row := session.get(TrainingSessionRow, f"session-{y.isoformat()}")) is not None:
        payload = daily_row.payload or {}
        rep = session.exec(select(DailyReportRow).where(DailyReportRow.date == y)).first()
        reason = (rep.payload or {}).get("adjustment_reason") if rep else None
        adjusted = bool(reason) or daily_row.name.startswith(ADJUSTMENT_PREFIX)
        if adjusted:
            eff_sport = str(payload.get("sport") or daily_row.sport)
            eff_min, eff_zone = payload.get("duration_min"), payload.get("target_hr_zone")

    raw = raw_store.read_raw_json(settings.raw_data_dir / "garmin", "activities", y) or []
    acts = [
        {
            "sport": _plan_sport((a.get("activityType") or {}).get("typeKey")),
            "minutes": float(a.get("durationSeconds") or a.get("duration") or 0) / 60.0,
            "average_hr": a.get("averageHR"),
        }
        for a in raw
    ]
    counted = frozenset(_plan_sport(k) for k, v in SPORT_TIERS.items() if v == TIER_COUNTED)
    j = judge_day(
        y, planned_sport=eff_sport, planned_min=eff_min, target_zone=eff_zone,
        adjusted=adjusted, activities=acts, counted_sports=counted, as_of=day,
    )
    if j.status is None:
        return None
    return {**j.to_dict(), "reason": day_reason(j)}


def _yesterday_training(
    session: Session, settings: Settings, day: dt.date, *, completion: dict | None = None
) -> dict | None:
    y, garmin_root = day - dt.timedelta(days=1), settings.raw_data_dir / "garmin"
    raw = raw_store.read_raw_json(garmin_root, "activities", y) or []
    if not raw:
        return None
    sd = get_standard(session, y) or StandardDaily(date=y)
    daily = standardize_day_activities(
        garmin_root, y, sd, body_weight_kg=latest_weight(session, y) or sd.weight_kg,
        raw_activities=raw, session=session, settings=settings,
    )
    score_by_id = {str(c.activity_id): c.score for c in daily.contributions}
    status = (completion or {}).get("status")
    items = []
    for a in raw:
        aid = str(a.get("activityId"))
        dur_sec = int(round(float(a.get("duration") or a.get("durationSeconds") or 0)))
        items.append({
            "sport": _plan_sport((a.get("activityType") or {}).get("typeKey")) or "other",
            "name": a.get("activityName") or "训练记录",
            "duration_sec": dur_sec,
            "load": round(score_by_id[aid], 1) if aid in score_by_id else None,
            "status": status,
        })
    return {"date": y.isoformat(), "activities": items}


def _build_disclosures(
    quality, baselines, acwr_snap, load, risk, conflict_note, sync_errors, lifestyle
) -> tuple[list[str], list[str]]:
    limitations: list[str] = []
    if quality.grade.value != "ok":
        missing_txt = "、".join(quality.missing) or "无"
        limitations.append(f"数据质量：{quality.grade.value}（缺失：{missing_txt}）")
    if not baselines or not all(b.mature for b in baselines.values()):
        limitations.append("个人基线尚未成熟，风险判定走保守分支")
    if acwr_snap is None:
        limitations.append("训练负荷历史不足，ACWR 暂不可用")
    elif not acwr_snap.sufficient and acwr_snap.note:
        limitations.append(f"ACWR 仅供参考：{acwr_snap.note}")
    for item in (load.not_computable if load else ()):
        aid, sp, rsn = item.get("activity_id"), item.get("sport"), item.get("reason")
        limitations.append(f"活动 {aid}（{sp}）负荷不可计算：{rsn}")
    for sport_key, status in (load.unverified_sports if load else {}).items():
        limitations.append(f"运动类型 {sport_key}：{_VERIFY_NOTE.get(status, '')}（{status}）")
    if conflict_note:
        limitations.append(conflict_note)
    if act_err := (sync_errors or {}).get("activities"):
        limitations.append(
            f"活动数据同步失败（{act_err}）：当天负荷与 ACWR 可能偏低，不能据此判断训练量"
        )

    advisory: list[str] = []
    if risk.priority is PriorityLevel.REST:
        advisory.append(RECOVERY_ADVISORY)
        rules_txt = ", ".join(risk.triggered_rules)
        limitations.append(f"优先级 P1（强制休息）：不生成当天训练计划、不上传；命中 {rules_txt}")
    elif risk.priority is PriorityLevel.REDUCE:
        parts = [
            txt for cond, txt in (
                (risk.volume_halved, "容量减半（负荷偏高）"),
                (risk.intensity_reduced, "强度减量（恢复不足）"),
                (risk.floored_at_recovery_template, "叠加执行后不低于恢复日模板（15–20min Z1）"),
            ) if cond
        ]
        parts_txt = "；".join(parts) or "减量调整"
        limitations.append(f"优先级 P2（减量）：{parts_txt}；需人工确认后才能上传")
    elif risk.priority is PriorityLevel.PROGRESS:
        advisory.append(
            f"优先级 P3（进阶加量）：时长/距离 +{risk.progress_duration_pct[0]}~"
            f"{risk.progress_duration_pct[1]}%，力量 +{risk.progress_strength_pct[0]}~"
            f"{risk.progress_strength_pct[1]}% 或 +{risk.progress_strength_reps[0]}~"
            f"{risk.progress_strength_reps[1]} 次"
        )

    for alert in lifestyle.get("gentle_alerts") or ():
        code = str(alert.get("code") or "")
        if code == "spo2_below_80" or code.startswith("weight_weekly_"):
            msg = str(alert.get("message") or "").strip()
            if msg and msg not in advisory:
                advisory.append(msg)
    return limitations, advisory


def _apply_sse_bridge_to_risk(risk, bridge: HostBridgeDecision, advisory: list[str]) -> None:
    """将 sse_bridge 客观仲裁结果设为 RiskAssessment 唯一权威裁决源（保留 legacy_shadow 对照）。"""
    sse_prio = bridge.arbitration.highest_priority
    if sse_prio == "P0":
        raise RuntimeError("日报管线严禁透出 P0 裁决")

    risk.evidence["legacy_shadow"] = {
        "priority": risk.priority.value,
        "triggered_rules": list(risk.triggered_rules),
        "readiness_score": risk.evidence.get("readiness_score"),
    }
    risk.evidence["sse"] = {
        "highest_priority": sse_prio,
        "host_priority": bridge.host_priority.value,
        "progress_eligible": bridge.progress_eligible,
        "readiness_score": bridge.readiness.score,
        "readiness_zone": bridge.readiness.zone.value,
        "data_tier": bridge.readiness.data_tier.value,
        "parasympathetic_saturation": bridge.readiness.parasympathetic_saturation,
        "ln_rmssd": bridge.ln_rmssd,
        "ln_rmssd_rr_ratio": bridge.ln_rmssd_rr_ratio,
        "ln_rmssd_rr_ratio_baseline_mean": bridge.ln_rmssd_rr_ratio_baseline_mean,
        "aerobic_acwr_28d": bridge.aerobic_acwr,
        "strength_acwr_28d": bridge.strength_acwr,
        "in_activity_env": bridge.in_activity_env,
        "arbitration_notes": list(bridge.arbitration.arbitration_notes),
        "concurrent_guardrails": list(bridge.concurrent_guardrails),
        "acute_redline_triggers": list(bridge.acute_redline_triggers),
        "policy_notes": list(bridge.policy_notes),
        "blocked_modalities": list(bridge.arbitration.blocked_modalities),
        "volume_multiplier": bridge.arbitration.volume_multiplier,
        "force_indoor": bridge.force_indoor,
        "strength_forbidden": bridge.strength_forbidden,
    }

    has_wearable = bridge.readiness.data_tier is not DataTier.TIER_0_SUBJECTIVE_ONLY
    if has_wearable:
        prev_prio = risk.priority
        non_legacy_rules = [
            r for r in risk.triggered_rules
            if not (r.startswith("P1-") or r.startswith("P2-") or r.startswith("P3-"))
        ]
        risk.priority = bridge.host_priority

        if bridge.host_priority is PriorityLevel.REST:
            risk.volume_halved = True
            risk.intensity_reduced = True
            risk.floored_at_recovery_template = True
            if "SSE-P1" not in non_legacy_rules:
                non_legacy_rules.append("SSE-P1")
            risk.triggered_rules = non_legacy_rules
            risk.reasons = list(
                dict.fromkeys(
                    [*(bridge.acute_redline_triggers or bridge.arbitration.arbitration_notes)]
                )
            )
        elif bridge.host_priority is PriorityLevel.REDUCE:
            risk.volume_halved = bridge.arbitration.volume_multiplier <= 0.70
            risk.intensity_reduced = True
            risk.floored_at_recovery_template = False
            if "SSE-P2" not in non_legacy_rules:
                non_legacy_rules.append("SSE-P2")
            risk.triggered_rules = non_legacy_rules
            risk.reasons = list(
                dict.fromkeys(
                    [n for n in bridge.arbitration.arbitration_notes if not n.startswith("CR-")]
                    or ["SSE 客观仲裁判定减量调整（P2）"]
                )
            )
        elif bridge.host_priority is PriorityLevel.PROGRESS:
            risk.volume_halved = False
            risk.intensity_reduced = False
            risk.floored_at_recovery_template = False
            if "SSE-P3" not in non_legacy_rules:
                non_legacy_rules.append("SSE-P3")
            risk.triggered_rules = non_legacy_rules
            risk.progress_duration_pct = risk.progress_duration_pct or [5, 10]
            risk.progress_strength_pct = risk.progress_strength_pct or [2, 5]
            risk.progress_strength_reps = risk.progress_strength_reps or [1, 2]
            risk.reasons = ["SSE 状态优异且双轨平衡（P3）：可温和进阶"]
        else:
            # MAINTAIN (P4): 彻底释放旧规则误报，仅维持原计划
            risk.volume_halved = False
            risk.intensity_reduced = False
            risk.floored_at_recovery_template = False
            if "SSE-P4" not in non_legacy_rules:
                non_legacy_rules.append("SSE-P4")
            risk.triggered_rules = non_legacy_rules
            if prev_prio in (PriorityLevel.REST, PriorityLevel.REDUCE):
                risk.reasons = [
                    "SSE 客观仲裁判定维持原计划（P4，已释放旧规则误报）",
                    *bridge.policy_notes,
                ]
            elif bridge.policy_notes:
                risk.reasons.extend(n for n in bridge.policy_notes if n not in risk.reasons)

    for cr_note in bridge.concurrent_guardrails:
        if cr_note not in advisory:
            advisory.append(cr_note)

    if bridge.readiness.parasympathetic_saturation:
        msg = "SSE 双轨 HRV 识别为副交感神经饱和（Parasympathetic Saturation），避免假红旗误判"
        if msg not in advisory:
            advisory.append(msg)


def generate_daily(
    session: Session, day: dt.date, settings: Settings, *,
    during_recompute: bool = False, reuse_persisted_load: bool = False,
    sync_errors: dict[str, str] | None = None,
) -> DailyReport:
    """生成并落库指定日期日报（重算期间外部调用被闸门拦截）。"""
    if sync_errors is None:
        sync_errors = _sync_errors_from_audit(session, day)
    if (
        not during_recompute
        and (running := blocking_recompute_task(session, audit_dir=settings.audit_dir)) is not None
    ):
            raise AppError(
                ErrorCode.TASK_IN_PROGRESS,
                f"训练负荷重算进行中（task={running.id}），重算结束后会自动生成当天日报",
                {"taskId": running.id, "startedAt": running.started_at.isoformat()},
            )

    dailies = load_standard_range(session, _BASELINE_HISTORY_START, day)
    sd = get_standard(session, day) or StandardDaily(date=day)
    baselines = compute_all(dailies, day)
    upsert_baselines(session, baselines)

    conflict_note: str | None = None
    try:
        conflicts = detect_day_conflicts(sd)
    except NotImplementedError as exc:
        conflicts, conflict_note = [], f"多源冲突检测未接入：{exc}"
    persist_conflicts(session, day, conflicts)

    level = QualityLevel.ADJUSTMENT
    quality = grade(day, level, _present_metrics(sd, level), conflicts=conflicts, notes=[])
    missing_critical = quality.missing if quality.grade == QualityGrade.INSUFFICIENT else []
    if reuse_persisted_load:
        day_loads = load_range(session, day, day)
        load, acwr_snap = (day_loads[0] if day_loads else None), load_acwr(session, day)
    else:
        load, acwr_snap = loads_and_acwr(session, day, sd, settings)

    week_days = _week_plan(session, day)
    lifestyle = load_daily_lifestyle(session, day, settings, sd=sd, week_plan=week_days)
    r_inp = _risk_input(
        day, sd, baselines, session=session, acwr_snap=acwr_snap,
        dailies=dailies, missing_critical=missing_critical,
        conflicts=[c.metric for c in conflicts],
    )
    r_inp.alcohol_prev = bool(lifestyle.get("alcohol_prev"))
    r_inp.spo2_lowest = lifestyle.get("spo2_lowest")
    r_inp.is_night_shift_today = bool(lifestyle.get("night_shift_today"))
    r_inp.is_night_shift_yesterday = bool(lifestyle.get("night_shift_prev"))
    risk = evaluate(r_inp)

    planned_mod = SportModality.RUNNING
    if week_days:
        today_wp = next((d for d in week_days if d.date == day), None)
        if today_wp and today_wp.session and today_wp.session.sport.value == "strength":
            planned_mod = SportModality.STRENGTH
    bridge = evaluate_day_for_host(
        session, day, settings, sd=sd, baselines=baselines, acwr_snap=acwr_snap,
        lifestyle=lifestyle, week_plan=week_days,
        is_night_shift_today=r_inp.is_night_shift_today,
        is_night_shift_yesterday=r_inp.is_night_shift_yesterday,
        alcohol_prev=r_inp.alcohol_prev,
        spo2_lowest=r_inp.spo2_lowest,
        planned_modality=planned_mod,
    )

    sse_advisory: list[str] = []
    _apply_sse_bridge_to_risk(risk, bridge, sse_advisory)
    limitations, advisory = _build_disclosures(
        quality, baselines, acwr_snap, load, risk, conflict_note, sync_errors, lifestyle
    )
    for msg in sse_advisory:
        if msg not in advisory:
            advisory.append(msg)
    yest_comp = _yesterday_completion(session, day, settings)
    yest_train = _yesterday_training(session, settings, day, completion=yest_comp)
    hrv_b = baselines.get("hrv_last_night_avg")
    eff_weight = sd.weight_kg if sd.weight_kg is not None else latest_weight(session, day)

    prof = effective_training_profile(session, settings)
    report = DailyReport(
        date=day, yesterday_training=yest_train, load=load, acwr=acwr_snap,
        hr_params=hr_mod.params(max_hr=prof.max_hr, rest_hr=prof.rest_hr).to_dict(),
        sleep={
            "duration_sec": sd.sleep_duration_sec,
            "start_ts": sd.sleep_start_ts.isoformat() if sd.sleep_start_ts else None,
            "end_ts": sd.sleep_end_ts.isoformat() if sd.sleep_end_ts else None,
            "lowest_spo2": lifestyle.get("spo2_lowest"),
        },
        recovery={
            "resting_heart_rate": sd.resting_heart_rate,
            "hrv_last_night_avg": sd.hrv_last_night_avg,
            "weight_kg": eff_weight,
            "ln_rmssd": bridge.ln_rmssd,
            "ln_rmssd_rr_ratio": bridge.ln_rmssd_rr_ratio,
            "parasympathetic_saturation": bridge.readiness.parasympathetic_saturation,
            "aerobic_acwr_28d": bridge.aerobic_acwr,
            "strength_acwr_28d": bridge.strength_acwr,
            "in_activity_env": bridge.in_activity_env,
            "body_battery_morning": sd.body_battery_morning,
            "body_battery_wake": sd.body_battery_wake, "sleep_score": sd.sleep_score,
        },
        capability={"hrv_baseline_p10": hrv_b.p10 if hrv_b is not None else None},
        over_under_analysis=None, today_plan_id=None,
        adjustment_reason="；".join(limitations) or None,
        yesterday_completion=yest_comp, week_start=_week_start_of(day), week_plan=week_days,
        goal_progress={
            "range": {"start": (day - dt.timedelta(days=6)).isoformat(), "end": day.isoformat()},
            "goals": load_goal_progress(session, day - dt.timedelta(days=6), day),
        },
        quality=quality, risk=risk, limitations=limitations, advisory=advisory,
        lifestyle=lifestyle, algo_versions=algo_versions(), version=1,
    )
    report.strategy = build_strategy_link(
        session, report_generated_at=local_now(settings).replace(tzinfo=None),
        data_range=(_BASELINE_HISTORY_START, day), rule_version=risk.rule_version,
        model_version=getattr(settings, "llm_model_daily", "") or "",
        risk_state=risk.priority.value, strategy_type=settings.strategy_type,
    )
    _persist(session, report, settings)
    return report
