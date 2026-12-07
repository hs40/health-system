"""运动训练页面应用服务（三期 §7/§8）。

编排层：raw 读取（``storage.activity_source``）+ 纯计算（``domain``）→ API 响应字典。
raw 是唯一事实源，活动元数据不入库（AGENTS.md §7）。

契约（供 API / 前端）：
- ``calendar_month(raw_root, ym, type_filter)`` → 月历
- ``activity_detail(raw_root, date, seq)`` → 单次训练详情
"""

from __future__ import annotations

import calendar
import datetime as dt
from collections import defaultdict
from pathlib import Path

from app.domain.training import style_of, template_of
from app.storage.activity_source import ActivityRef, load_activities


def _month_dates(ym: str) -> list[dt.date]:
    year, month = (int(x) for x in ym.split("-"))
    return [
        dt.date(year, month, day)
        for day in range(1, calendar.monthrange(year, month)[1] + 1)
    ]


def _shift_ym(ym: str, delta: int) -> str:
    """月份 ±N（跨年正确），用于上月/下月按钮。"""
    year, month = (int(x) for x in ym.split("-"))
    idx = year * 12 + (month - 1) + delta
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


def _start_key(a: ActivityRef) -> tuple:
    """同日排序：按开始时间从早到晚；缺开始时间的排最后，id 兜底保稳定。"""
    return (a.start_local is None, a.start_local or dt.datetime.max, a.activity_id)


def _by_date(raw_root: Path) -> dict[dt.date, list[ActivityRef]]:
    grouped: dict[dt.date, list[ActivityRef]] = defaultdict(list)
    for a in load_activities(raw_root).values():
        if a.local_date is not None:
            grouped[a.local_date].append(a)
    return grouped


def calendar_month(raw_root: Path, ym: str, type_filter: str | None = None) -> dict:
    """完整自然月月历（§7.2）。

    同日多次训练分别显示；``seq`` 按**当天全部训练**的开始时间编号，
    不受运动类型筛选影响（§7.6 明确「切换日期后不沿用筛选」）。
    """
    grouped = _by_date(raw_root)
    days: list[dict] = []
    for d in _month_dates(ym):
        ordered = sorted(grouped.get(d, []), key=_start_key)
        seq_of = {a.activity_id: i + 1 for i, a in enumerate(ordered)}
        shown = (
            ordered
            if not type_filter
            else [a for a in ordered if a.activity_type == type_filter]
        )
        items_out: list[dict] = []
        for a in shown:
            style = style_of(a.activity_type)
            dist_m = float(a.payload.get("distance") or 0)
            items_out.append(
                {
                    **style,
                    "seq": seq_of[a.activity_id],
                    "activity_id": a.activity_id,
                    "type": a.activity_type,
                    "name": a.name or style["label"],
                    "duration_sec": int(a.duration_sec or 0),
                    "distance_km": round(dist_m / 1000.0, 2) if dist_m > 0 else None,
                    "avg_hr": round(a.avg_hr, 1) if a.avg_hr is not None else None,
                    "start_time": a.start_local.strftime("%H:%M") if a.start_local else "",
                }
            )
        days.append({"date": d.isoformat(), "items": items_out})
    seen = {a.activity_type for items in grouped.values() for a in items}
    return {
        "ym": ym,
        "filter": type_filter or "all",
        "prev_ym": _shift_ym(ym, -1),
        "next_ym": _shift_ym(ym, 1),
        "types": [{"key": k, **style_of(k)} for k in sorted(seen)],
        "days": days,
    }


def _build_activity(raw_root: Path, a: ActivityRef) -> dict:
    """单次活动详情（§7.4/§8）：按六类模板组装，缺失指标不虚构。"""
    from app.domain import training as tr
    from app.domain.load import hr_zones
    from app.domain.load.running_metrics import analyze_running_dynamics
    from app.storage.activity_source import load_fit_messages

    template = template_of(a.activity_type)
    style = style_of(a.activity_type)
    fit = load_fit_messages(
        raw_root, a.activity_id, {"record", "session", "lap", "length", "set", "split"}
    )
    msgs = fit.by_type
    records = msgs.get("record", [])

    hrs: list[int | None] = []
    for r in records:
        v = r.get("heart_rate")
        hrs.append(int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None)

    hr_series = tr.build_hr_series(records)
    # 三态供前端区分「FIT 明细未同步」与「本次确实无逐秒心率」。NAS 单容器
    # 只挂了 data/raw 却没搬 fit_jsonl 时，这里必须是 fit_missing，不能静默空数组。
    if fit.source == "missing":
        hr_data_state = "fit_missing"
    elif any(p["hr"] is not None for p in hr_series):
        hr_data_state = "ok"
    else:
        hr_data_state = "no_hr_samples"

    out: dict = {
        "activity_id": a.activity_id,
        "type": a.activity_type,
        "label": style["label"],
        "template": template,
        "name": a.name,
        "duration_sec": a.duration_sec,
        "metrics": [
            {"label": "训练类型", "value": style["label"]},
            {"label": "训练名称", "value": a.name},
        ]
        + tr.build_metrics(a.payload, template),
        # Q8：逐秒 record + 项目 Karvonen 五区重算，不展示 Garmin hrTimeInZone_*
        "hr_zones": hr_zones.summarize(hrs).to_dict(),
        "hr_series": hr_series,
        "hr_data_state": hr_data_state,
        "training_effect": tr.training_effect(a.payload),
        "segments": [],
        "running_dynamics": analyze_running_dynamics(records, sport=a.activity_type),
    }
    if template in ("running", "indoor_cardio"):
        # §8.1/§8.2 分段基于实际 Garmin Lap 数据
        out["segments"] = tr.build_segments(msgs.get("lap", []))
    elif template == "hiit":
        # §8.3 分段注明动作中文名（Q7 动作库），不复用只有时长的 lap 图
        out["segments"] = tr.build_strength_timeline(msgs.get("set", []))["segments"]
        out["exercise_details"] = _collect_exercise_details(out["segments"], a.payload)
    elif template == "strength":
        # §8.4 / Q12 力量专属：结构化时间轴 + 肌群表格 + 肌肉图
        out["timeline"] = tr.build_strength_timeline(msgs.get("set", []))
        out.update(tr.build_muscle_views(out["timeline"]["segments"]))
        out["exercise_details"] = _collect_exercise_details(out["timeline"]["segments"], a.payload)
    elif template == "swimming":
        # §8.5 只展示真实存在的游泳专属指标
        out["swimming"] = tr.build_swimming(a.payload, msgs.get("length", []))
    return out


def _collect_exercise_details(segments: list[dict], payload: dict) -> dict[str, dict]:
    """按本次涉及的去重动作键收集官方动作解析、肌群、器械与示意图。"""
    from app.domain.strength import catalog, notes

    keys: list[str] = []
    seen: set[str] = set()

    for seg in segments:
        if seg.get("kind") != "exercise":
            continue
        k = str(seg.get("key") or "").strip()
        if k and k not in seen:
            seen.add(k)
            keys.append(k)

    for item in payload.get("summarizedExerciseSets") or []:
        if not isinstance(item, dict):
            continue
        cat = str(item.get("category") or "").strip()
        if not cat:
            continue
        sub = str(item.get("subCategory") or "").strip()
        k = f"{cat}/{sub}"
        if k not in seen:
            seen.add(k)
            keys.append(k)

    moves = notes.load_moves()
    details: dict[str, dict] = {}
    for k in keys:
        info = catalog.lookup_detail(k, user_moves=moves)
        if info is not None:
            details[k] = info
    return details


def activity_detail(raw_root: Path, date: str, seq: int = 1) -> dict:
    """单次训练详情（§7.4/§7.5/§7.6）。

    ``seq`` 1 基，按当天全部训练的开始时间排序；跨日导航按**自然日** ±1，
    不跳过无训练日期、不沿用日历筛选。
    """
    d = dt.date.fromisoformat(date)
    ordered = sorted(_by_date(raw_root).get(d, []), key=_start_key)
    total = len(ordered)
    result: dict = {
        "date": date,
        "seq": seq,
        "total": total,
        "has_training": total > 0,
        "prev_date": (d - dt.timedelta(days=1)).isoformat(),
        "next_date": (d + dt.timedelta(days=1)).isoformat(),
        "activity": None,
    }
    if 1 <= seq <= total:
        result["activity"] = _build_activity(raw_root, ordered[seq - 1])
    return result
