"""自动客观基准推导与缺失项测试训练课排课服务（v4.2+）。"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlmodel import Session, select

from app.config import Settings
from app.db.models import FitnessBenchmarkRow
from app.domain.dates import local_today
from app.domain.strength.assessment import build_recommended_test_workouts
from app.errors import AppError
from app.schemas.api import WeeklyPlan
from app.schemas.domain import TrainingSession, WeekPlanDay
from app.schemas.enums import ErrorCode, SessionStatus, Sport
from app.storage.config_store import effective_training_profile

_FLEX_TOKENS = ("yoga", "mobility", "flexibility", "stretch", "pilates", "柔韧", "拉伸")
_SPORT_MAP = {"running": Sport.RUNNING, "strength": Sport.STRENGTH, "mobility": Sport.MOBILITY}
_THRESH_TOKENS = ("lthr", "阈值", "threshold", "tempo", "测试")
_COOPER_TOKENS = ("cooper", "12min", "测试")


def activity_date_of(
    act: dict[str, Any], fallback: dt.date, *, tz_name: str = "Asia/Shanghai"
) -> dt.date:
    start_local = act.get("startTimeLocal")
    if isinstance(start_local, str) and len(start_local) >= 10:
        try:
            return dt.date.fromisoformat(start_local[:10])
        except ValueError:
            pass
    start_gmt = act.get("startTimeGMT")
    if isinstance(start_gmt, str) and len(start_gmt) >= 10:
        try:
            parsed = dt.datetime.fromisoformat(start_gmt.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.UTC)
            return parsed.astimezone(ZoneInfo(tz_name)).date()
        except ValueError:
            pass
    return fallback


def iter_raw_activity_files(
    raw_root: Path, *, start: dt.date | None = None, end: dt.date | None = None, pad_days: int = 0
) -> Iterator[tuple[dt.date, list[dict[str, Any]] | None]]:
    """按日期顺序扫描 garmin/activities/*.json，解析失败或非列表返回 None。"""
    act_dir = Path(raw_root) / "garmin" / "activities"
    if not act_dir.exists():
        return
    pad = dt.timedelta(days=pad_days)
    for p in sorted(act_dir.glob("*.json")):
        try:
            file_day = dt.date.fromisoformat(p.stem)
        except ValueError:
            continue
        if (start and file_day < start - pad) or (end and file_day > end + pad):
            continue
        try:
            acts = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            acts = None
        yield file_day, (acts if isinstance(acts, list) else None)


def _load_recent_activities(
    raw_root: Path, start: dt.date, end: dt.date, *, tz_name: str = "Asia/Shanghai"
) -> list[tuple[dt.date, dict[str, Any]]]:
    return [
        (d, act)
        for file_day, acts in iter_raw_activity_files(raw_root, start=start, end=end, pad_days=1)
        for act in (acts or ())
        if isinstance(act, dict)
        and start <= (d := activity_date_of(act, file_day, tz_name=tz_name)) <= end
    ]


def _bm_entry(
    value: float | None, unit: str, test_date: str | None,
    source: str, derived_from: str, stale: bool,
) -> dict[str, Any]:
    return {
        "value": value, "unit": unit, "test_date": test_date,
        "source": source, "derived_from": derived_from, "stale": stale,
    }


def _better(cur: tuple | None, cand: tuple) -> tuple:
    return cand if (cur is None or cand[0] > cur[0]) else cur


def auto_derive_benchmarks(
    session: Session, raw_root: Path, *,
    settings: Settings | None = None, as_of: dt.date | None = None,
) -> dict[str, Any]:
    """从近 84 天（柔韧 28 天）Garmin 活动与历史基准自动推导客观基准。"""
    target = as_of or local_today(settings)
    start_84, start_28 = target - dt.timedelta(days=83), target - dt.timedelta(days=27)

    max_hr, prof_lthr, prof_lt_pace, prof_pullup_stage = 180, None, None, 1
    if settings is not None:
        prof = effective_training_profile(session, settings)
        max_hr, prof_lthr = prof.max_hr, prof.lthr_bpm
        prof_lt_pace, prof_pullup_stage = prof.lt_pace_sec_per_km, prof.pullup_stage

    bm_latest: dict[str, FitnessBenchmarkRow] = {}
    for r in session.exec(
        select(FitnessBenchmarkRow).order_by(  # type: ignore[attr-defined]
            FitnessBenchmarkRow.test_date.desc(), FitnessBenchmarkRow.created_at.desc()
        )
    ).all():
        bm_latest.setdefault(r.metric_key, r)

    best_thresh: tuple[float, dt.date, str, float | None] | None = None
    best_vo2: tuple[float, dt.date, str] | None = None
    best_cooper: tuple[float, dt.date, str] | None = None
    best_pushups: tuple[int, dt.date, str] | None = None
    best_plank: tuple[int, dt.date, str] | None = None
    best_hang: tuple[int, dt.date, str] | None = None
    has_strict_pullup = False
    flex_sessions_28d, flex_minutes_28d, last_flex_date = 0, 0.0, None

    tz_name = str(getattr(settings, "sched_tz", None) or "Asia/Shanghai")
    for act_day, act in _load_recent_activities(raw_root, start_84, target, tz_name=tz_name):
        type_key = str((act.get("activityType") or {}).get("typeKey") or "").lower()
        act_name = str(act.get("activityName") or type_key).strip()
        name_low = act_name.lower()
        dur_s, dist_m = float(act.get("duration") or 0.0), float(act.get("distance") or 0.0)
        avg_hr = act.get("averageHR")

        if "running" in type_key:
            is_thresh = any(k in name_low for k in _THRESH_TOKENS)
            hi_hr = avg_hr is not None and (float(avg_hr) >= max_hr * 0.82 or is_thresh)
            if dur_s >= 1080 and hi_hr:
                pace_v = (dur_s / (dist_m / 1000.0)) if dist_m >= 1000 else None
                best_thresh = _better(best_thresh, (float(avg_hr), act_day, act_name, pace_v))

            vo2 = act.get("vO2MaxValue")
            if (
                isinstance(vo2, (int, float)) and 20.0 <= float(vo2) <= 85.0
                and (best_vo2 is None or act_day >= best_vo2[1])
            ):
                best_vo2 = (round(float(vo2), 1), act_day, act_name)

            if dur_s >= 720 and dist_m >= 1500 and (
                (avg_hr is not None and float(avg_hr) >= max_hr * 0.85)
                or any(k in name_low for k in _COOPER_TOKENS)
            ):
                best_cooper = _better(
                    best_cooper, (round((dist_m / dur_s) * 720.0, 0), act_day, act_name)
                )

        if "strength" in type_key:
            for item in act.get("summarizedExerciseSets") or ():
                if not isinstance(item, dict):
                    continue
                cat = str(item.get("category") or "").upper()
                sub = str(item.get("subCategory") or "").upper()
                sets_n = max(1, int(item.get("sets") or 1))
                reps_tot, dur_ms = int(item.get("reps") or 0), float(item.get("duration") or 0.0)
                if cat == "PUSH_UP" and reps_tot > 0 and "KNEELING" not in sub:
                    best_pushups = _better(
                        best_pushups, (max(1, round(reps_tot / sets_n)), act_day, act_name)
                    )
                elif cat == "PLANK" and dur_ms > 0 and "SIDE" not in sub:
                    best_plank = _better(
                        best_plank, (max(1, round((dur_ms / 1000.0) / sets_n)), act_day, act_name)
                    )
                elif ("HANG" in cat or "HANG" in sub) and dur_ms > 0:
                    best_hang = _better(
                        best_hang, (max(1, round((dur_ms / 1000.0) / sets_n)), act_day, act_name)
                    )
                elif cat in ("PULL_UP", "CHIN_UP") and reps_tot > 0:
                    has_strict_pullup = True

        if act_day >= start_28 and any(tok in type_key or tok in name_low for tok in _FLEX_TOKENS):
            flex_sessions_28d += 1
            flex_minutes_28d += dur_s / 60.0
            if last_flex_date is None or act_day > last_flex_date:
                last_flex_date = act_day

    def _pack(
        key: str, val: float | int | None, unit: str, d_date: dt.date | None,
        d_from: str, profile_val: float | int | None = None,
    ) -> dict[str, Any]:
        if val is not None and d_date is not None:
            return _bm_entry(
                round(float(val), 2), unit, d_date.isoformat(), "auto_derived", d_from,
                (target - d_date).days > 84,
            )
        if (rec := bm_latest.get(key)) is not None:
            stale = (target - rec.test_date).days > 84
            return _bm_entry(
                round(float(rec.value), 2), rec.unit or unit, rec.test_date.isoformat(),
                "historical_record", rec.notes or "历史测试记录", stale,
            )
        if profile_val is not None:
            return _bm_entry(
                round(float(profile_val), 2), unit, None, "profile_config", "运维档案基线配置", True
            )
        return _bm_entry(None, unit, None, "missing", "近 84 天无足够实测数据", True)

    t_msg = f"近 84 天高强度跑：{best_thresh[2]}" if best_thresh else ""
    lt_p = round(best_thresh[3]) if (best_thresh and best_thresh[3]) else None
    lt_d = best_thresh[1] if (best_thresh and best_thresh[3]) else None
    specs = (
        ("lthr_bpm", round(best_thresh[0]) if best_thresh else None, "bpm",
         best_thresh[1] if best_thresh else None, t_msg, prof_lthr),
        ("lt_pace_sec_per_km", lt_p, "sec/km", lt_d, t_msg, prof_lt_pace),
        ("cooper_12min_m", best_cooper[0] if best_cooper else None, "m",
         best_cooper[1] if best_cooper else None,
         f"近 84 天高强度跑：{best_cooper[2]}" if best_cooper else "", None),
        ("vo2max_field", best_vo2[0] if best_vo2 else None, "ml/kg/min",
         best_vo2[1] if best_vo2 else None,
         f"Garmin 跑步跑力：{best_vo2[2]}" if best_vo2 else "", None),
        ("pushups_reps", best_pushups[0] if best_pushups else None, "reps",
         best_pushups[1] if best_pushups else None,
         f"力量明细提取：{best_pushups[2]}" if best_pushups else "", None),
        ("plank_sec", best_plank[0] if best_plank else None, "sec",
         best_plank[1] if best_plank else None,
         f"力量明细提取：{best_plank[2]}" if best_plank else "", None),
        ("dead_hang_sec", best_hang[0] if best_hang else None, "sec",
         best_hang[1] if best_hang else None,
         f"力量明细提取：{best_hang[2]}" if best_hang else "", None),
    )
    derived: dict[str, dict[str, Any]] = {s[0]: _pack(*s) for s in specs}

    inferred_stage = prof_pullup_stage
    if has_strict_pullup and inferred_stage < 3:
        inferred_stage = 3
    elif best_hang and best_hang[0] >= 40 and inferred_stage < 2:
        inferred_stage = 2
    derived["pullup_stage"] = _bm_entry(
        float(inferred_stage), "stage", target.isoformat(),
        "auto_derived" if (has_strict_pullup or best_hang) else "profile_config",
        "基于近期悬吊/引体实测与器材档案推算", False,
    )
    flex_src = "auto_derived" if flex_sessions_28d > 0 else "missing"
    flex_dt = last_flex_date.isoformat() if last_flex_date else None
    derived["flexibility_sessions_4w"] = _bm_entry(
        float(flex_sessions_28d), "次/4周", flex_dt, flex_src,
        f"近 28 天柔韧拉伸累计 {flex_sessions_28d} 次（周均 {flex_minutes_28d / 4.0:.1f} min）",
        flex_sessions_28d == 0,
    )
    derived["flexibility_min_weekly"] = _bm_entry(
        round(flex_minutes_28d / 4.0, 1), "min/周", flex_dt, flex_src,
        "近 28 天柔韧/瑜伽/拉伸活动折算周均时长", flex_sessions_28d == 0,
    )
    return derived


def _empty_week(week_start: dt.date) -> WeeklyPlan:
    days = [WeekPlanDay(date=week_start + dt.timedelta(days=i), weekday=i) for i in range(7)]
    return WeeklyPlan(week_start=week_start, days=days, status="draft", version=1)


def _pick_safe_slot(
    plan: WeeklyPlan, night_dates: set[dt.date],
    *, min_date: dt.date | None = None, prefer_last_any: bool = False,
) -> int | None:
    safe_rest: list[int] = []
    safe_any: list[int] = []
    for idx, d in enumerate(plan.days):
        if min_date is not None and d.date < min_date:
            continue
        if d.is_night_shift or (d.date - dt.timedelta(days=1)) in night_dates:
            continue
        safe_any.append(idx)
        if d.session is None:
            safe_rest.append(idx)
    if safe_rest:
        return safe_rest[0]
    return (safe_any[-1] if prefer_last_any else safe_any[0]) if safe_any else None


def schedule_benchmark_test_workout(
    session: Session, settings: Settings, *, test_key: str,
    target_date: dt.date | None = None, today: dt.date | None = None,
) -> dict[str, Any]:
    """将缺失基准的标准测试课安排进本周草稿（避开夜班次日；本周无安全日则顺延下周）。"""
    from app.services.benchmark_service import list_benchmarks
    from app.services.plan_service import latest_weekly_plan, save_weekly_plan

    bm_data = list_benchmarks(session, settings=settings)
    candidates = {t["test_key"]: t for t in bm_data.get("recommended_tests") or []}
    if (spec := candidates.get(test_key)) is None:
        all_specs = {t["test_key"]: t for t in build_recommended_test_workouts({})}
        if test_key not in all_specs:
            raise AppError(ErrorCode.VALIDATION, f"未知的基准测试课类型: {test_key}")
        spec = all_specs[test_key]

    today_ref = today or local_today(settings)
    anchor = target_date or today_ref
    week_start = anchor - dt.timedelta(days=anchor.weekday())
    plan = latest_weekly_plan(session, week_start) or _empty_week(week_start)
    night_dates = {d.date for d in plan.days if d.is_night_shift}

    if target_date is not None:
        chosen_idx = next((i for i, d in enumerate(plan.days) if d.date == target_date), None)
        if chosen_idx is None:
            raise AppError(ErrorCode.VALIDATION, f"目标日期 {target_date} 不在当周内")
    else:
        chosen_idx = _pick_safe_slot(plan, night_dates, min_date=today_ref, prefer_last_any=True)
        if chosen_idx is None:
            week_start += dt.timedelta(days=7)
            plan = latest_weekly_plan(session, week_start) or _empty_week(week_start)
            all_nights = night_dates | {d.date for d in plan.days if d.is_night_shift}
            chosen_idx = _pick_safe_slot(plan, all_nights)
            if chosen_idx is None:
                chosen_idx = len(plan.days) - 1

    day_obj = plan.days[chosen_idx]
    sport_enum = _SPORT_MAP.get(str(spec.get("sport")), Sport.RUNNING)
    protocol_steps = spec.get("protocol_steps") or []
    step_sec = max(180, int(spec["duration_min"] * 60 / max(1, len(protocol_steps))))
    steps = [{"name": s, "duration_sec": step_sec} for s in protocol_steps]
    day_obj.session = TrainingSession(
        id=f"bench-{test_key}-{day_obj.date.isoformat()}", date=day_obj.date, sport=sport_enum,
        name=f"【基准测定】{spec['name']}", warmup=steps[:1],
        main=steps[1:-1] if len(steps) > 2 else steps,
        cooldown=steps[-1:] if len(steps) > 2 else [],
        target_type="open", target_hr_zone="Z4" if sport_enum == Sport.RUNNING else "Z2",
        duration_min=int(spec.get("duration_min") or 35), status=SessionStatus.DRAFT,
        rationale=f"自动基准引擎：{spec.get('reason', '补测缺失客观基准')}", upload_allowed=True,
    )
    day_obj.note = "客观基准测定测试课（完赛同步后自动更新基准）"
    save_weekly_plan(session, plan, status="draft")
    return {
        "week_start": week_start.isoformat(), "scheduled_date": day_obj.date.isoformat(),
        "test_key": test_key, "session_name": day_obj.session.name,
        "message": f"已将「{day_obj.session.name}」安排到 {day_obj.date.isoformat()}（周计划草稿）",
    }
