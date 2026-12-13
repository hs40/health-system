"""运动训练页面应用服务：基于 raw 活动与 FIT 明细组装月历与单次训练详情。"""

from __future__ import annotations

import calendar
import datetime as dt
from collections import defaultdict
from pathlib import Path

from app.domain import training as tr
from app.domain.load import hr_zones
from app.domain.load.running_metrics import analyze_running_dynamics
from app.domain.strength import catalog, notes
from app.domain.training import style_of, template_of
from app.storage import activity_source
from app.storage.activity_source import ActivityRef


def _month_dates(ym: str) -> list[dt.date]:
    y, m = (int(x) for x in ym.split("-"))
    return [dt.date(y, m, d) for d in range(1, calendar.monthrange(y, m)[1] + 1)]


def _shift_ym(ym: str, delta: int) -> str:
    y, m = (int(x) for x in ym.split("-"))
    idx = y * 12 + (m - 1) + delta
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


def _start_key(a: ActivityRef) -> tuple:
    return (a.start_local is None, a.start_local or dt.datetime.max, a.activity_id)


def _by_date(raw_root: Path) -> dict[dt.date, list[ActivityRef]]:
    grouped: dict[dt.date, list[ActivityRef]] = defaultdict(list)
    for a in activity_source.load_activities(raw_root).values():
        if a.local_date is not None:
            grouped[a.local_date].append(a)
    return grouped


def calendar_month(raw_root: Path, ym: str, type_filter: str | None = None) -> dict:
    """完整自然月月历（seq 按当天全部训练编号，不受类型筛选影响）。"""
    grouped = _by_date(raw_root)
    days: list[dict] = []
    for d in _month_dates(ym):
        ordered = sorted(grouped.get(d, []), key=_start_key)
        seq_of = {a.activity_id: i + 1 for i, a in enumerate(ordered)}
        shown = [a for a in ordered if not type_filter or a.activity_type == type_filter]
        items_out = []
        for a in shown:
            style = style_of(a.activity_type)
            dist_m = float(a.payload.get("distance") or 0)
            items_out.append({
                **style, "seq": seq_of[a.activity_id], "activity_id": a.activity_id,
                "type": a.activity_type, "name": a.name or style["label"],
                "duration_sec": int(a.duration_sec or 0),
                "distance_km": round(dist_m / 1000.0, 2) if dist_m > 0 else None,
                "avg_hr": round(a.avg_hr, 1) if a.avg_hr is not None else None,
                "start_time": a.start_local.strftime("%H:%M") if a.start_local else "",
            })
        days.append({"date": d.isoformat(), "items": items_out})

    seen = {a.activity_type for items in grouped.values() for a in items}
    return {
        "ym": ym, "filter": type_filter or "all",
        "prev_ym": _shift_ym(ym, -1), "next_ym": _shift_ym(ym, 1),
        "types": [{"key": k, **style_of(k)} for k in sorted(seen)], "days": days,
    }


def _collect_exercise_details(segments: list[dict], payload: dict) -> dict[str, dict]:
    """按本次涉及的去重动作键收集动作解析、肌群、器械与示意图。"""
    keys: list[str] = []
    seen: set[str] = set()

    def _add(k: str) -> None:
        if k and k not in seen:
            seen.add(k)
            keys.append(k)

    for seg in segments:
        if seg.get("kind") == "exercise":
            _add(str(seg.get("key") or "").strip())
    for item in payload.get("summarizedExerciseSets") or []:
        if isinstance(item, dict) and (cat := str(item.get("category") or "").strip()):
            _add(f"{cat}/{str(item.get('subCategory') or '').strip()}")

    moves = notes.load_moves()
    return {
        k: info for k in keys
        if (info := catalog.lookup_detail(k, user_moves=moves)) is not None
    }


def _build_activity(raw_root: Path, a: ActivityRef) -> dict:
    """按模板组装单次活动详情（缺失指标不虚构）。"""
    template, style = template_of(a.activity_type), style_of(a.activity_type)
    fit = activity_source.load_fit_messages(
        raw_root, a.activity_id, {"record", "session", "lap", "length", "set", "split"}
    )
    msgs = fit.by_type
    records = msgs.get("record", [])
    hrs = [
        int(v) if isinstance(v := r.get("heart_rate"), (int, float)) and not isinstance(v, bool)
        else None
        for r in records
    ]
    hr_series = tr.build_hr_series(records)
    hr_state = (
        "fit_missing" if fit.source == "missing"
        else ("ok" if any(p["hr"] is not None for p in hr_series) else "no_hr_samples")
    )
    out: dict = {
        "activity_id": a.activity_id, "type": a.activity_type, "label": style["label"],
        "template": template, "name": a.name, "duration_sec": a.duration_sec,
        "metrics": [
            {"label": "训练类型", "value": style["label"]},
            {"label": "训练名称", "value": a.name},
        ] + tr.build_metrics(a.payload, template),
        "hr_zones": hr_zones.summarize(hrs).to_dict(), "hr_series": hr_series,
        "hr_data_state": hr_state, "training_effect": tr.training_effect(a.payload),
        "segments": [],
        "running_dynamics": analyze_running_dynamics(records, sport=a.activity_type),
    }
    if template in ("running", "indoor_cardio"):
        out["segments"] = tr.build_segments(msgs.get("lap", []))
    elif template == "hiit":
        out["segments"] = tr.build_strength_timeline(msgs.get("set", []))["segments"]
        out["exercise_details"] = _collect_exercise_details(out["segments"], a.payload)
    elif template == "strength":
        out["timeline"] = tr.build_strength_timeline(msgs.get("set", []))
        out.update(tr.build_muscle_views(out["timeline"]["segments"]))
        out["exercise_details"] = _collect_exercise_details(out["timeline"]["segments"], a.payload)
    elif template == "swimming":
        out["swimming"] = tr.build_swimming(a.payload, msgs.get("length", []))
    return out


def activity_detail(raw_root: Path, date: str, seq: int = 1) -> dict:
    """单次训练详情（seq 1 基，按开始时间排序；跨日导航按自然日 ±1）。"""
    d = dt.date.fromisoformat(date)
    ordered = sorted(_by_date(raw_root).get(d, []), key=_start_key)
    total = len(ordered)
    return {
        "date": date, "seq": seq, "total": total, "has_training": total > 0,
        "prev_date": (d - dt.timedelta(days=1)).isoformat(),
        "next_date": (d + dt.timedelta(days=1)).isoformat(),
        "activity": _build_activity(raw_root, ordered[seq - 1]) if 1 <= seq <= total else None,
    }
