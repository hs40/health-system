"""实时客观体能与肌群状态快照服务（v4.2：彻底移除历史能力大模型评估）。

仅以本地 SQLite（``standard_daily``、``training_load``、``acwr``、``exercise_e1rm_history``、
``fitness_benchmark``）与 ``data/raw/garmin/activities`` 为唯一事实源，纯确定性实时聚合，
直接供前端展示与新确定性排课引擎消费，不调用大模型。
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from collections import Counter
from pathlib import Path
from typing import Any

from sqlmodel import Session, select

from app.config import Settings
from app.db.models import AthleteProfileRow, ExerciseE1rmHistoryRow, FitnessBenchmarkRow
from app.domain.capability import summarize_history
from app.domain.season_policy import build_season_policy
from app.domain.training_profile import GOAL_LABELS, hr_zones_for
from app.schemas.api import AthleteProfileResponse
from app.services.reports.goal_progress import load_goal_progress
from app.storage.config_store import effective_training_profile
from app.storage.derived_store import load_range
from app.storage.standard_store import load_standard_range

logger = logging.getLogger("hs.services.capability")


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


def get_objective_fitness_snapshot(
    session: Session,
    settings: Settings,
    *,
    as_of: dt.date | None = None,
    recent_days: int = 84,
) -> AthleteProfileResponse:
    """纯确定性实时聚合当前体能状态、肌群组数分布、修正 e1RM 与当季策略权重（不调 LLM）。"""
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
    policy = build_season_policy(target)
    zones = [
        {"zone": z.name, "low_bpm": z.low_bpm, "high_bpm": z.high_bpm}
        for z in hr_zones_for(profile)
    ]

    recent_loads = [r for r in loads_rows if r.date >= target - dt.timedelta(days=recent_days - 1)]
    loads_56d = [r for r in loads_rows if r.date >= target - dt.timedelta(days=55)]
    efs = [float(r.aerobic_efficiency) for r in recent_loads if r.aerobic_efficiency is not None]

    # 近 8 周（56 天）17 肌群周均有效硬组数
    muscle_sets_8w: Counter[str] = Counter()
    for lr in loads_56d:
        for m_code, sets_val in (lr.effective_hard_sets or {}).items():
            muscle_sets_8w[str(m_code)] += float(sets_val or 0.0)
    muscle_weekly_sets = {
        m: round(total / 8.0, 2)
        for m, total in sorted(muscle_sets_8w.items(), key=lambda kv: -kv[1])
    }

    e1rm_rows = session.exec(
        select(ExerciseE1rmHistoryRow).order_by(  # type: ignore[attr-defined]
            ExerciseE1rmHistoryRow.date.desc()
        ).limit(80)
    ).all()
    e1rm_latest: dict[str, dict[str, Any]] = {}
    for er in e1rm_rows:
        if er.exercise_key not in e1rm_latest:
            e1rm_latest[er.exercise_key] = {
                "date": er.date.isoformat(),
                "e1rm_kg": er.e1rm_kg,
                "allometric_score": er.allometric_score,
                "source_weight_kg": er.source_weight_kg,
                "source_reps": er.source_reps,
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
        "muscle_weekly_sets_8w": muscle_weekly_sets,
        "season": policy.season,
        "season_weights": dict(policy.goal_weights),
        "season_priorities": [GOAL_LABELS.get(k, k) for k in policy.long_term_priority],
        "hr_zones": zones,
    }
    summary["goal_progress_28d"] = load_goal_progress(
        session, target - dt.timedelta(days=27), target
    )

    rec = summary.get("recent") or {}
    load_state = rec.get("load_state") or {}
    ctl_val = float(load_state.get("ctl") or 0.0)
    atl_val = float(load_state.get("atl") or 0.0)
    tsb_val = float(load_state.get("tsb") or 0.0)
    mono_val = float(load_state.get("monotony_7d") or 0.0)
    chest_wk = muscle_weekly_sets.get("CHEST", 0.0)
    triceps_wk = muscle_weekly_sets.get("TRICEPS", 0.0)

    objective_summary = {
        "source": "deterministic_v42",
        "aerobic_level": (
            f"近期平均有氧效率 EF {summary['load_v3']['running_ef_avg']:.3f}，"
            f"42 天体能 CTL={ctl_val:.1f}"
            if summary["load_v3"]["running_ef_avg"] is not None
            else f"42 天体能基线 CTL={ctl_val:.1f}"
        ),
        "strength_level": (
            f"近 8 周胸部 {chest_wk:.1f} 组/周 · 肱三头 {triceps_wk:.1f} 组/周"
            "（新课表已通过 A/B/C 三分化拉升至 10–12 / 6–8 组/周）"
        ),
        "flexibility_level": "每节力量与有氧冷身固定嵌入 8–10min 静态拉伸",
        "starting_guidelines": {
            "weekly_sessions_target": profile.weekly_days_min,
            "easy_run_duration_min": 42,
            "interval_ready": ctl_val >= 12.0,
            "dumbbell_start_note": (
                f"当前器材梯队 {profile.equipment_tier}"
                f"（单只哑铃 {list(profile.dumbbell_weights_kg)} kg），"
                "增肌组休 90–120s 控均心率 <110 bpm"
            ),
        },
        "strengths": [
            (
                f"实时体能状态：CTL={ctl_val:.1f} / ATL={atl_val:.1f} / "
                f"TSB={tsb_val:+.1f} / 单一性={mono_val:.2f}"
            ),
            f"当季策略（{policy.season}）：{policy.focus}",
        ],
        "weaknesses": [
            w
            for w in [
                (
                    f"近 8 周胸部周均 {chest_wk:.1f} 组（低于 10 组增肌阈值）"
                    if chest_wk < 10.0
                    else ""
                ),
                (
                    f"近 8 周肱三头周均 {triceps_wk:.1f} 组（低于 6 组阈值）"
                    if triceps_wk < 6.0
                    else ""
                ),
            ]
            if w
        ],
        "summary": (
            f"截至 {target.isoformat()} 实时客观快照（不调用大模型）："
            f"CTL={ctl_val:.1f}、TSB={tsb_val:+.1f}、单一性={mono_val:.2f}；"
            f"排课严格遵循当季（{policy.season}）权重约束。"
        ),
        "recommendations": list(policy.limitations),
    }

    return AthleteProfileResponse(
        id=f"snapshot-{target.isoformat()}",
        assessed_at=dt.datetime.now(),
        window_recent_days=recent_days,
        history_days=int(summary.get("history_days") or 0),
        metrics_summary=summary,
        ai_assessment=objective_summary,
        model_used="deterministic_v42",
        version=1,
    )


def assess_athlete_capability(
    session: Session,
    settings: Settings,
    *,
    as_of: dt.date | None = None,
    recent_days: int = 84,
    use_llm: bool = False,
) -> AthleteProfileResponse:
    """兼容入口：历史能力 AI 评估已退役，直接返回实时确定性客观体能快照。"""
    _ = use_llm
    return get_objective_fitness_snapshot(
        session, settings, as_of=as_of, recent_days=recent_days
    )
