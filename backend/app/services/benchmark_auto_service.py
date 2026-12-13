"""自动客观基准推导与缺失项测试训练课排课服务（v4.2+）。"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlmodel import Session, select

from app.config import Settings
from app.db.models import FitnessBenchmarkRow
from app.domain.strength.assessment import build_recommended_test_workouts
from app.errors import AppError
from app.schemas.api import WeeklyPlan
from app.schemas.domain import TrainingSession, WeekPlanDay
from app.schemas.enums import ErrorCode, SessionStatus, Sport


def activity_date_of(act: dict[str, Any], fallback: dt.date) -> dt.date:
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
            return parsed.astimezone(ZoneInfo("Asia/Shanghai")).date()
        except ValueError:
            pass
    return fallback


def _load_recent_activities(
    raw_root: Path, start: dt.date, end: dt.date
) -> list[tuple[dt.date, dict[str, Any]]]:
    act_dir = Path(raw_root) / "garmin" / "activities"
    if not act_dir.exists():
        return []
    out: list[tuple[dt.date, dict[str, Any]]] = []
    for p in sorted(act_dir.glob("*.json")):
        try:
            file_day = dt.date.fromisoformat(p.stem)
        except ValueError:
            continue
        if file_day < start - dt.timedelta(days=1) or file_day > end + dt.timedelta(days=1):
            continue
        try:
            acts = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(acts, list):
            continue
        for act in acts:
            if not isinstance(act, dict):
                continue
            d = activity_date_of(act, file_day)
            if start <= d <= end:
                out.append((d, act))
    return out


def auto_derive_benchmarks(
    session: Session,
    raw_root: Path,
    *,
    settings: Settings | None = None,
    as_of: dt.date | None = None,
) -> dict[str, Any]:
    """从近 84 天（柔韧 28 天）Garmin 活动与历史基准自动推导客观基准，无需手动录入。"""
    target = as_of or dt.date.today()
    start_84 = target - dt.timedelta(days=83)
    start_28 = target - dt.timedelta(days=27)

    max_hr = 180
    prof_lthr: int | None = None
    prof_lt_pace: float | None = None
    prof_pullup_stage: int = 1
    if settings is not None:
        from app.storage.config_store import effective_training_profile

        prof = effective_training_profile(session, settings)
        max_hr = prof.max_hr
        prof_lthr = prof.lthr_bpm
        prof_lt_pace = prof.lt_pace_sec_per_km
        prof_pullup_stage = prof.pullup_stage

    recent_acts = _load_recent_activities(raw_root, start_84, target)

    bm_rows = list(
        session.exec(
            select(FitnessBenchmarkRow).order_by(  # type: ignore[attr-defined]
                FitnessBenchmarkRow.test_date.desc(),
                FitnessBenchmarkRow.created_at.desc(),
            )
        ).all()
    )
    bm_latest: dict[str, FitnessBenchmarkRow] = {}
    for r in bm_rows:
        if r.metric_key not in bm_latest:
            bm_latest[r.metric_key] = r

    derived: dict[str, dict[str, Any]] = {}
    best_thresh: tuple[float, dt.date, str, float | None] | None = None
    best_vo2: tuple[float, dt.date, str] | None = None
    best_cooper: tuple[float, dt.date, str] | None = None
    best_pushups: tuple[int, dt.date, str] | None = None
    best_plank: tuple[int, dt.date, str] | None = None
    best_hang: tuple[int, dt.date, str] | None = None
    has_strict_pullup = False
    flex_sessions_28d = 0
    flex_minutes_28d = 0.0
    last_flex_date: dt.date | None = None

    for act_day, act in recent_acts:
        type_key = str((act.get("activityType") or {}).get("typeKey") or "").lower()
        act_name = str(act.get("activityName") or type_key).strip()
        dur_s = float(act.get("duration") or 0.0)
        dist_m = float(act.get("distance") or 0.0)
        avg_hr = act.get("averageHR")

        if "running" in type_key:
            name_low = act_name.lower()
            is_thresh_hint = any(
                k in name_low for k in ("lthr", "阈值", "threshold", "tempo", "测试")
            )
            if (
                avg_hr is not None
                and dur_s >= 1080
                and (float(avg_hr) >= max_hr * 0.82 or is_thresh_hint)
            ):
                hr_v = float(avg_hr)
                pace_v = (dur_s / (dist_m / 1000.0)) if dist_m >= 1000 else None
                if best_thresh is None or hr_v > best_thresh[0]:
                    best_thresh = (hr_v, act_day, act_name, pace_v)

            vo2_raw = act.get("vO2MaxValue")
            if (
                isinstance(vo2_raw, (int, float))
                and 20.0 <= float(vo2_raw) <= 85.0
                and (best_vo2 is None or act_day >= best_vo2[1])
            ):
                best_vo2 = (round(float(vo2_raw), 1), act_day, act_name)

            if dur_s >= 720 and dist_m >= 1500 and (
                (avg_hr is not None and float(avg_hr) >= max_hr * 0.85)
                or any(k in name_low for k in ("cooper", "12min", "测试"))
            ):
                d12 = round((dist_m / dur_s) * 720.0, 0)
                if best_cooper is None or d12 > best_cooper[0]:
                    best_cooper = (d12, act_day, act_name)

        if "strength" in type_key:
            for item in act.get("summarizedExerciseSets") or []:
                if not isinstance(item, dict):
                    continue
                cat = str(item.get("category") or "").upper()
                sub = str(item.get("subCategory") or "").upper()
                sets_n = max(1, int(item.get("sets") or 1))
                reps_tot = int(item.get("reps") or 0)
                dur_ms = float(item.get("duration") or 0.0)
                if cat == "PUSH_UP" and reps_tot > 0 and "KNEELING" not in sub:
                    per_set = max(1, round(reps_tot / sets_n))
                    if best_pushups is None or per_set > best_pushups[0]:
                        best_pushups = (per_set, act_day, act_name)
                elif cat == "PLANK" and dur_ms > 0 and "SIDE" not in sub:
                    per_sec = max(1, round((dur_ms / 1000.0) / sets_n))
                    if best_plank is None or per_sec > best_plank[0]:
                        best_plank = (per_sec, act_day, act_name)
                elif "HANG" in cat or "HANG" in sub:
                    if dur_ms > 0:
                        per_sec = max(1, round((dur_ms / 1000.0) / sets_n))
                        if best_hang is None or per_sec > best_hang[0]:
                            best_hang = (per_sec, act_day, act_name)
                elif cat in ("PULL_UP", "CHIN_UP") and reps_tot > 0:
                    has_strict_pullup = True

        if act_day >= start_28 and any(
            tok in type_key or tok in act_name.lower()
            for tok in ("yoga", "mobility", "flexibility", "stretch", "pilates", "柔韧", "拉伸")
        ):
            flex_sessions_28d += 1
            flex_minutes_28d += dur_s / 60.0
            if last_flex_date is None or act_day > last_flex_date:
                last_flex_date = act_day

    def _pack_or_fallback(
        key: str,
        derived_val: float | int | None,
        unit: str,
        d_date: dt.date | None,
        d_from: str,
        *,
        profile_val: float | int | None = None,
    ) -> dict[str, Any]:
        if derived_val is not None and d_date is not None:
            return {
                "value": round(float(derived_val), 2),
                "unit": unit,
                "test_date": d_date.isoformat(),
                "source": "auto_derived",
                "derived_from": d_from,
                "stale": (target - d_date).days > 84,
            }
        rec = bm_latest.get(key)
        if rec is not None:
            return {
                "value": round(float(rec.value), 2),
                "unit": rec.unit or unit,
                "test_date": rec.test_date.isoformat(),
                "source": "historical_record",
                "derived_from": rec.notes or "历史测试记录",
                "stale": (target - rec.test_date).days > 84,
            }
        if profile_val is not None:
            return {
                "value": round(float(profile_val), 2),
                "unit": unit,
                "test_date": None,
                "source": "profile_config",
                "derived_from": "运维档案基线配置",
                "stale": True,
            }
        return {
            "value": None,
            "unit": unit,
            "test_date": None,
            "source": "missing",
            "derived_from": "近 84 天无足够实测数据",
            "stale": True,
        }

    derived["lthr_bpm"] = _pack_or_fallback(
        "lthr_bpm",
        round(best_thresh[0]) if best_thresh else None,
        "bpm",
        best_thresh[1] if best_thresh else None,
        f"近 84 天高强度跑：{best_thresh[2]}" if best_thresh else "",
        profile_val=prof_lthr,
    )
    derived["lt_pace_sec_per_km"] = _pack_or_fallback(
        "lt_pace_sec_per_km",
        round(best_thresh[3]) if (best_thresh and best_thresh[3]) else None,
        "sec/km",
        best_thresh[1] if (best_thresh and best_thresh[3]) else None,
        f"近 84 天高强度跑：{best_thresh[2]}" if best_thresh else "",
        profile_val=prof_lt_pace,
    )
    derived["cooper_12min_m"] = _pack_or_fallback(
        "cooper_12min_m",
        best_cooper[0] if best_cooper else None,
        "m",
        best_cooper[1] if best_cooper else None,
        f"近 84 天高强度跑：{best_cooper[2]}" if best_cooper else "",
    )
    derived["vo2max_field"] = _pack_or_fallback(
        "vo2max_field",
        best_vo2[0] if best_vo2 else None,
        "ml/kg/min",
        best_vo2[1] if best_vo2 else None,
        f"Garmin 跑步跑力：{best_vo2[2]}" if best_vo2 else "",
    )
    derived["pushups_reps"] = _pack_or_fallback(
        "pushups_reps",
        best_pushups[0] if best_pushups else None,
        "reps",
        best_pushups[1] if best_pushups else None,
        f"力量明细提取：{best_pushups[2]}" if best_pushups else "",
    )
    derived["plank_sec"] = _pack_or_fallback(
        "plank_sec",
        best_plank[0] if best_plank else None,
        "sec",
        best_plank[1] if best_plank else None,
        f"力量明细提取：{best_plank[2]}" if best_plank else "",
    )
    derived["dead_hang_sec"] = _pack_or_fallback(
        "dead_hang_sec",
        best_hang[0] if best_hang else None,
        "sec",
        best_hang[1] if best_hang else None,
        f"力量明细提取：{best_hang[2]}" if best_hang else "",
    )

    inferred_stage = prof_pullup_stage
    if has_strict_pullup and inferred_stage < 3:
        inferred_stage = 3
    elif best_hang and best_hang[0] >= 40 and inferred_stage < 2:
        inferred_stage = 2
    derived["pullup_stage"] = {
        "value": float(inferred_stage),
        "unit": "stage",
        "test_date": target.isoformat(),
        "source": "auto_derived" if (has_strict_pullup or best_hang) else "profile_config",
        "derived_from": "基于近期悬吊/引体实测与器材档案推算",
        "stale": False,
    }
    derived["flexibility_sessions_4w"] = {
        "value": float(flex_sessions_28d),
        "unit": "次/4周",
        "test_date": last_flex_date.isoformat() if last_flex_date else None,
        "source": "auto_derived" if flex_sessions_28d > 0 else "missing",
        "derived_from": (
            f"近 28 天柔韧拉伸累计 {flex_sessions_28d} 次"
            f"（周均 {flex_minutes_28d / 4.0:.1f} min）"
        ),
        "stale": flex_sessions_28d == 0,
    }
    derived["flexibility_min_weekly"] = {
        "value": round(flex_minutes_28d / 4.0, 1),
        "unit": "min/周",
        "test_date": last_flex_date.isoformat() if last_flex_date else None,
        "source": "auto_derived" if flex_sessions_28d > 0 else "missing",
        "derived_from": "近 28 天柔韧/瑜伽/拉伸活动折算周均时长",
        "stale": flex_sessions_28d == 0,
    }
    return derived


def schedule_benchmark_test_workout(
    session: Session,
    settings: Settings,
    *,
    test_key: str,
    target_date: dt.date | None = None,
    today: dt.date | None = None,
) -> dict[str, Any]:
    """将缺失基准对应的标准测试训练课安排进本周计划草稿（避开夜班次日；本周无安全日则顺延下周）。"""
    from app.services.benchmark_service import list_benchmarks
    from app.services.plan_service import latest_weekly_plan, save_weekly_plan

    bm_data = list_benchmarks(session, settings=settings)
    candidates = {t["test_key"]: t for t in bm_data.get("recommended_tests") or []}
    if test_key not in candidates:
        all_specs = {t["test_key"]: t for t in build_recommended_test_workouts({})}
        if test_key not in all_specs:
            raise AppError(ErrorCode.VALIDATION, f"未知的基准测试课类型: {test_key}")
        spec = all_specs[test_key]
    else:
        spec = candidates[test_key]

    today_ref = today or dt.date.today()
    anchor = target_date or today_ref
    week_start = anchor - dt.timedelta(days=anchor.weekday())
    plan = latest_weekly_plan(session, week_start)
    if plan is None:
        days = [
            WeekPlanDay(date=week_start + dt.timedelta(days=i), weekday=i)
            for i in range(7)
        ]
        plan = WeeklyPlan(week_start=week_start, days=days, status="draft", version=1)

    night_dates = {d.date for d in plan.days if d.is_night_shift}
    chosen_idx: int | None = None
    if target_date is not None:
        for idx, d in enumerate(plan.days):
            if d.date == target_date:
                chosen_idx = idx
                break
        if chosen_idx is None:
            raise AppError(ErrorCode.VALIDATION, f"目标日期 {target_date} 不在当周内")
    else:
        safe_rest: list[int] = []
        safe_any: list[int] = []
        for idx, d in enumerate(plan.days):
            if d.date < today_ref:
                continue
            prev_day = d.date - dt.timedelta(days=1)
            if d.is_night_shift or prev_day in night_dates:
                continue
            safe_any.append(idx)
            if d.session is None:
                safe_rest.append(idx)
        if safe_rest:
            chosen_idx = safe_rest[0]
        elif safe_any:
            chosen_idx = safe_any[-1]
        else:
            # 本周剩余日期均不安全（如周日夜班）：自动顺延至下周首个避开夜班及夜班次日的空档
            next_week_start = week_start + dt.timedelta(days=7)
            next_plan = latest_weekly_plan(session, next_week_start)
            if next_plan is None:
                next_plan = WeeklyPlan(
                    week_start=next_week_start,
                    days=[
                        WeekPlanDay(date=next_week_start + dt.timedelta(days=i), weekday=i)
                        for i in range(7)
                    ],
                    status="draft",
                    version=1,
                )
            all_nights = night_dates | {d.date for d in next_plan.days if d.is_night_shift}
            next_safe_rest: list[int] = []
            next_safe_any: list[int] = []
            for idx, d in enumerate(next_plan.days):
                prev_day = d.date - dt.timedelta(days=1)
                if d.is_night_shift or prev_day in all_nights:
                    continue
                next_safe_any.append(idx)
                if d.session is None:
                    next_safe_rest.append(idx)
            if next_safe_rest:
                chosen_idx = next_safe_rest[0]
            elif next_safe_any:
                chosen_idx = next_safe_any[0]
            else:
                chosen_idx = len(next_plan.days) - 1
            week_start = next_week_start
            plan = next_plan

    day_obj = plan.days[chosen_idx]
    sport_map = {
        "running": Sport.RUNNING,
        "strength": Sport.STRENGTH,
        "mobility": Sport.MOBILITY,
    }
    sport_enum = sport_map.get(str(spec.get("sport")), Sport.RUNNING)
    protocol_steps = spec.get("protocol_steps") or []
    step_sec = max(180, int(spec["duration_min"] * 60 / max(1, len(protocol_steps))))
    steps = [{"name": step_txt, "duration_sec": step_sec} for step_txt in protocol_steps]
    day_obj.session = TrainingSession(
        id=f"bench-{test_key}-{day_obj.date.isoformat()}",
        date=day_obj.date,
        sport=sport_enum,
        name=f"【基准测定】{spec['name']}",
        warmup=steps[:1],
        main=steps[1:-1] if len(steps) > 2 else steps,
        cooldown=steps[-1:] if len(steps) > 2 else [],
        target_type="open",
        target_hr_zone="Z4" if sport_enum == Sport.RUNNING else "Z2",
        duration_min=int(spec.get("duration_min") or 35),
        status=SessionStatus.DRAFT,
        rationale=f"自动基准引擎：{spec.get('reason', '补测缺失客观基准')}",
        upload_allowed=True,
    )
    day_obj.note = "客观基准测定测试课（完赛同步后自动更新基准）"
    save_weekly_plan(session, plan, status="draft")
    return {
        "week_start": week_start.isoformat(),
        "scheduled_date": day_obj.date.isoformat(),
        "test_key": test_key,
        "session_name": day_obj.session.name,
        "message": f"已将「{day_obj.session.name}」安排到 {day_obj.date.isoformat()}（周计划草稿）",
    }
