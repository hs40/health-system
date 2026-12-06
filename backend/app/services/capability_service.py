"""AI 历史运动能力回溯与基线评估服务。

仅以群晖本地 SQLite 与 ``data/raw/garmin/activities`` 为事实源，
先做分层聚合（近 12 周起步窗口 + 全历史峰值），再调用通用大模型推理模型
（默认 DeepSeek ``deepseek-reasoner``）生成能力评估档案；大模型不可用时自动
降级为确定性规则评估，保证链路不断档。
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import uuid
from pathlib import Path
from typing import Any

from sqlmodel import Session, select

from app.adapters.llm import LlmAdapter
from app.config import Settings
from app.db.models import AthleteProfileRow, ExerciseE1rmHistoryRow, FitnessBenchmarkRow
from app.domain.capability import build_fallback_capability_assessment, summarize_history
from app.domain.training_profile import GOAL_LABELS, hr_zones_for
from app.schemas.api import AthleteProfileResponse
from app.schemas.enums import AuditCategory
from app.storage.audit_store import record as audit
from app.storage.config_store import effective_llm_config, effective_training_profile
from app.storage.derived_store import load_range
from app.storage.standard_store import load_standard_range

logger = logging.getLogger("hs.services.capability")

_CAPABILITY_SYSTEM = (
    "你是一名资深运动生理学与体能教练。请基于用户提供的历史运动聚合统计，"
    "评估用户当前真实的有氧心肺、居家哑铃/自重力量与柔韧恢复水平，并给出"
    "未来 12 周训练计划的起步建议。只输出合法 JSON 对象，不给出医学诊断。"
)


def _load_activities_by_day(raw_dir: Path, as_of: dt.date) -> dict[dt.date, list[dict[str, Any]]]:
    act_dir = raw_dir / "garmin" / "activities"
    out: dict[dt.date, list[dict[str, Any]]] = {}
    if not act_dir.exists():
        return out
    for p in act_dir.glob("*.json"):
        try:
            d = dt.date.fromisoformat(p.stem)
        except ValueError:
            continue
        if d > as_of:
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, list) and data:
            out[d] = data
    return out


def _to_response(row: AthleteProfileRow) -> AthleteProfileResponse:
    return AthleteProfileResponse(
        id=row.id,
        assessed_at=row.assessed_at,
        window_recent_days=row.window_recent_days,
        history_days=row.history_days,
        metrics_summary=dict(row.metrics_summary or {}),
        ai_assessment=dict(row.ai_assessment or {}),
        model_used=row.model_used,
        version=row.version,
    )


def latest_athlete_profile(session: Session) -> AthleteProfileResponse | None:
    row = session.exec(
        select(AthleteProfileRow).order_by(  # type: ignore[attr-defined]
            AthleteProfileRow.version.desc(), AthleteProfileRow.assessed_at.desc()
        )
    ).first()
    return _to_response(row) if row is not None else None


def assess_athlete_capability(
    session: Session,
    settings: Settings,
    *,
    as_of: dt.date | None = None,
    recent_days: int = 84,
    use_llm: bool = True,
) -> AthleteProfileResponse:
    """回溯本地历史运动与健康数据，生成并落库个人运动能力基线档案。"""
    target = as_of or dt.date.today()
    dailies = load_standard_range(session, dt.date(1970, 1, 1), target)
    loads_rows = load_range(session, dt.date(1970, 1, 1), target)
    loads = {r.date: float(r.combined or 0.0) for r in loads_rows}
    activities_by_day = _load_activities_by_day(Path(settings.raw_data_dir), target)

    summary = summarize_history(
        dailies,
        activities_by_day,
        loads,
        as_of=target,
        recent_days=recent_days,
    )
    profile = effective_training_profile(session, settings)
    zones = [
        {"zone": z.name, "low_bpm": z.low_bpm, "high_bpm": z.high_bpm}
        for z in hr_zones_for(profile)
    ]
    recent_loads = [r for r in loads_rows if r.date >= target - dt.timedelta(days=recent_days - 1)]
    efs = [float(r.aerobic_efficiency) for r in recent_loads if r.aerobic_efficiency is not None]
    e1rm_rows = session.exec(
        select(ExerciseE1rmHistoryRow).order_by(  # type: ignore[attr-defined]
            ExerciseE1rmHistoryRow.date.desc()
        ).limit(50)
    ).all()
    e1rm_latest: dict[str, dict[str, Any]] = {}
    for er in e1rm_rows:
        if er.exercise_key not in e1rm_latest:
            e1rm_latest[er.exercise_key] = {
                "date": er.date.isoformat(),
                "e1rm_kg": er.e1rm_kg,
                "allometric_score": er.allometric_score,
            }
    bm_rows = session.exec(
        select(FitnessBenchmarkRow).order_by(  # type: ignore[attr-defined]
            FitnessBenchmarkRow.test_date.desc()
        ).limit(50)
    ).all()
    benchmarks_latest: dict[str, dict[str, Any]] = {}
    for bm in bm_rows:
        if bm.metric_key not in benchmarks_latest:
            benchmarks_latest[bm.metric_key] = {
                "test_date": bm.test_date.isoformat(),
                "value": bm.value,
                "unit": bm.unit,
            }
    summary["load_v3"] = {
        "recent_hrss_sum": round(sum(float(r.hrss_load or 0.0) for r in recent_loads), 1),
        "recent_iwvl_sum": round(sum(float(r.iwvl_load or 0.0) for r in recent_loads), 1),
        "running_ef_avg": round(sum(efs) / len(efs), 3) if efs else None,
        "e1rm_latest": e1rm_latest,
        "benchmarks_latest": benchmarks_latest,
    }

    llm_cfg = effective_llm_config(session, settings)
    adapter = LlmAdapter(settings, runtime=llm_cfg)
    assessment: dict[str, Any]
    model_used = "fallback_rule"

    if use_llm and adapter.ready:
        priorities_txt = " > ".join(GOAL_LABELS[g] for g in profile.goal_priorities)
        prompt = {
            "goal_priorities": priorities_txt,
            "equipment": (
                f"户外跑步 + 居家徒手 + 成对可调哑铃单只 {list(profile.dumbbell_weights_kg)} kg"
            ),
            "schedule_constraint": (
                "可持续每周 4–5 练（2–3 跑 + 2 力量，留足 2–3 天恢复；"
                "力量课后附带拉伸且建议 19:30 前完成、组间休 60–90s），"
                f"每次 {profile.session_min_minutes}-{profile.session_max_minutes} 分钟，"
                "夜班轮班自适应"
            ),
            "hr_zones_karvonen": zones,
            "history_summary": summary,
        }
        ask = (
            "请输出 JSON，字段："
            "aerobic_level(string)、strength_level(string)、flexibility_level(string)、"
            "starting_guidelines({weekly_sessions_target:int, easy_run_duration_min:int, "
            "interval_ready:bool, dumbbell_start_note:string})、"
            "strengths(string[])、weaknesses(string[])、summary(string)、recommendations(string[])。"
        )
        try:
            data = adapter.chat_json(
                [
                    {"role": "system", "content": _CAPABILITY_SYSTEM},
                    {
                        "role": "user",
                        "content": json.dumps(prompt, ensure_ascii=False) + "\n" + ask,
                    },
                ],
                model=llm_cfg.model_reasoning,
                max_tokens=8192,
                required_keys=("aerobic_level", "strength_level", "summary"),
            )
            assessment = {**data, "source": "llm"}
            model_used = llm_cfg.model_reasoning
        except Exception as exc:  # noqa: BLE001 — 大模型失败平滑退回规则评估
            logger.warning("AI 运动能力评估调用失败，降级本地规则评估: %s", exc)
            assessment = build_fallback_capability_assessment(summary)
    else:
        assessment = build_fallback_capability_assessment(summary)

    prev = latest_athlete_profile(session)
    next_ver = (prev.version + 1) if prev is not None else 1
    row = AthleteProfileRow(
        id=f"profile-{target.isoformat()}-{uuid.uuid4().hex[:8]}",
        assessed_at=dt.datetime.now(),
        window_recent_days=recent_days,
        history_days=int(summary.get("history_days") or 0),
        metrics_summary=summary,
        ai_assessment=assessment,
        model_used=model_used,
        version=next_ver,
        equipment_tier=profile.equipment_tier,
        has_pullup_bar=profile.has_pullup_bar,
        lthr_bpm=profile.lthr_bpm,
        lt_pace_sec_per_km=profile.lt_pace_sec_per_km,
        vo2max_field=profile.vo2max_field,
        profile_calibrated_at=dt.datetime.now(),
    )
    session.add(row)
    session.commit()
    session.refresh(row)

    audit(
        session,
        AuditCategory.MODEL_CHANGE,
        ref=row.id,
        detail={
            "purpose": "capability_assessment",
            "scope": "aggregated_history_summary",
            "model": model_used,
            "result": "ok",
            "version": next_ver,
        },
        audit_dir=settings.audit_dir,
    )
    return _to_response(row)
