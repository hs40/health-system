"""生活日志解析、睡眠/血氧/周均体重温和提示与周汇总（纯计算、无 IO）。"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Sequence
from typing import Any

from app.domain import rule_registry as rr
from app.domain.recovery_templates import RECOVERY_TEMPLATES_BY_LEVEL

_BEVERAGE_MAP = {
    "BEER": ("啤酒", "瓶"), "WINE": ("红酒", "杯"),
    "SPIRIT": ("烈酒", "份"), "COCKTAIL": ("鸡尾酒", "杯"),
}
_FLAG_MAP = (
    (3721, "夜班", "night_shift"),
    (5, "Heavy Meals", "heavy_meals"),
    (6, "Late Meals", "late_meals"),
)
_WEIGHT_TIERS = (
    (
        "weight_weekly_drop_gt_1kg", "warn", "{win}周均体重快速下降（{delta:+.2f} kg）",
        "下降超过 1.0 kg 提示可能超出安全减脂赤字并伴随瘦体重流失、基础代谢下滑（可达基线 82%）"
        "或隐性脱水疲劳；温情建议：适度回调饮食缺口，守住 1.6–2.0 g/kg/d 优质蛋白并留意晨脉"
        "（本提示不锁死课表）。",
    ),
    (
        "weight_weekly_drop_gt_05kg", "info", "{win}周均体重温和下降（{delta:+.2f} kg）",
        "减脂节奏理想，建议继续保持 1.6–2.0 g/kg/d 蛋白摄入与规律抗阻以保护肌肉量。",
    ),
    (
        "weight_weekly_gain_gt_1kg", "warn", "{win}周均体重上升超 1.0 kg（{delta:+.2f} kg）",
        "建议温和回溯近期总热量、高钠/宵夜聚餐水钠滞留、酒精效应或作息波动，"
        "配合大肌群抗阻与 Z2 有氧平稳调节。",
    ),
    (
        "weight_weekly_gain_gt_05kg", "info", "{win}周均体重轻微上浮（{delta:+.2f} kg）",
        "优先排查高碳水/高钠日水钠滞留、重力量后微修复充水或睡眠不足皮质醇涨浮，"
        "均衡正餐并观察下周走势。",
    ),
)


def _num(v: Any, *, as_int: bool = False) -> Any:
    try:
        return None if v is None else (int(round(float(v))) if as_int else float(v))
    except (TypeError, ValueError):
        return None


def _avg(vals: Sequence[float], ndigits: int = 2) -> float | None:
    return round(sum(vals) / len(vals), ndigits) if vals else None


def _alert(code: str, level: str, title: str, msg: str) -> dict[str, str]:
    return {"code": code, "level": level, "title": title, "message": msg}


def extract_lowest_spo2(
    spo2_raw: dict[str, Any] | None, sleep_raw: dict[str, Any] | None,
) -> int | None:
    """提取夜间最低血氧（%）：优先 ``spo2.lowestSpO2``，缺失时回退睡眠 DTO。"""
    dto = sleep_raw.get("dailySleepDTO") if isinstance(sleep_raw, dict) else None
    for raw_v in (
        spo2_raw.get("lowestSpO2") if isinstance(spo2_raw, dict) else None,
        dto.get("lowestSpO2Value") if isinstance(dto, dict) else None,
    ):
        v = _num(raw_v, as_int=True)
        if v is not None and 40 <= v <= 100:
            return v
    return None


def _format_alcohol_label(details: list[dict[str, Any]]) -> tuple[int, str]:
    total, parts = 0, []
    for d in details:
        if isinstance(d, dict) and (amt := _num(d.get("amount"), as_int=True) or 0) > 0:
            total += amt
            kind, unit = _BEVERAGE_MAP.get(str(d.get("subTypeName") or "").upper(), ("饮酒", "份"))
            parts.append(f"{kind} {amt} {unit}")
    return (total, "、".join(parts)) if parts else (
        (total, f"饮酒 {total} 份") if total > 0 else (1, "饮酒")
    )


def parse_lifestyle_raw(raw: dict[str, Any] | None, on_date: dt.date) -> dict[str, Any]:
    """解析单日 Garmin ``lifestyle_logging`` 原始 JSON。"""
    entries = (raw or {}).get("dailyLogsReport") if isinstance(raw, dict) else None
    out: dict[str, Any] = {
        "date": on_date.isoformat(), "has_log": False, "alcohol": False, "alcohol_units": 0,
        "alcohol_label": None, "night_shift": False, "heavy_meals": False, "late_meals": False,
    }
    for e in (x for x in (entries if isinstance(entries, list) else ()) if isinstance(x, dict)):
        st = str(e.get("logStatus") or "")
        if st in ("YES", "NO"):
            out["has_log"] = True
        if st != "YES":
            continue
        bid, name = e.get("behaviourId"), str(e.get("name") or "")
        if bid == 1 or name == "Alcohol":
            dets = e.get("details") if isinstance(e.get("details"), list) else []
            out["alcohol"] = True
            out["alcohol_units"], out["alcohol_label"] = _format_alcohol_label(dets)
        elif hit := next((f for ki, kn, f in _FLAG_MAP if bid == ki or name == kn), None):
            out[hit] = True
    return out


def _clean_weights(values: Sequence[float | None]) -> list[float]:
    return [
        f for v in values
        if v is not None and not isinstance(v, bool)
        and (f := _num(v)) is not None and math.isfinite(f) and 25.0 <= f <= 250.0
    ]


def evaluate_weekly_weight_alerts(
    cur_weights: Sequence[float | None], prev_weights: Sequence[float | None],
    *, window_label: str = "近7日",
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """周均体重变动四档温和预警（双窗均须 >= 3 天有效称重，互斥触发，绝不锁课）。"""
    cur, prev = _clean_weights(cur_weights), _clean_weights(prev_weights)
    cur_avg, prev_avg = _avg(cur), _avg(prev)
    comp = len(cur) >= rr.WEIGHT_WEEKLY_MIN_DAYS and len(prev) >= rr.WEIGHT_WEEKLY_MIN_DAYS
    delta = round(cur_avg - prev_avg, 2) if comp and cur_avg and prev_avg else None
    alerts: list[dict[str, str]] = []
    code = level = None
    if delta is not None:
        ww, wi = rr.WEIGHT_WEEKLY_WARN_DELTA_KG, rr.WEIGHT_WEEKLY_INFO_DELTA_KG
        idx = (
            0 if delta < -ww else (
                1 if delta < -wi else (2 if delta > ww else (3 if delta > wi else None))
            )
        )
        if idx is not None:
            code, level, t_tpl, body = _WEIGHT_TIERS[idx]
            pre = (
                f"{window_label}均重 {cur_avg:.1f} kg"
                f"（前7日 {prev_avg:.1f} kg，变化 {delta:+.2f} kg）。"
            )
            alerts.append(_alert(
                code, level, t_tpl.format(win=window_label, delta=delta), pre + body
            ))
    return {
        "comparable": comp, "cur_days": len(cur), "prev_days": len(prev), "cur_avg_kg": cur_avg,
        "prev_avg_kg": prev_avg, "delta_kg": delta, "alert_code": code, "alert_level": level,
    }, alerts


def build_daily_lifestyle_summary(
    *, day: dt.date, prev_log: dict[str, Any], today_log: dict[str, Any],
    week_night_shift_prev: bool = False, week_night_shift_today: bool = False,
    spo2_lowest: int | None = None, sleep_score: int | None = None,
    hrv_last_night_avg: float | None = None, body_battery_morning: int | None = None,
    cur_week_weights: Sequence[float | None] = (), prev_week_weights: Sequence[float | None] = (),
) -> dict[str, Any]:
    """组装日报消费的生活日志摘要与温和风险提示。"""
    alc = bool(prev_log.get("alcohol"))
    alc_lbl = prev_log.get("alcohol_label") if alc else None
    n_prev = bool(prev_log.get("night_shift")) or bool(week_night_shift_prev)
    n_today = bool(today_log.get("night_shift")) or bool(week_night_shift_today)
    spo2_low = spo2_lowest is not None and spo2_lowest < rr.SPO2_LOW_THRESHOLD

    alc_note: str | None = None
    alerts: list[dict[str, str]] = []
    if alc:
        parts = [
            *([f"睡眠分 {sleep_score}"] if sleep_score is not None else []),
            *([f"HRV {hrv_last_night_avg:.0f} ms"] if hrv_last_night_avg is not None else []),
            *([f"晨起电量 {body_battery_morning}"] if body_battery_morning is not None else []),
        ]
        tail = f"（今日 {' · '.join(parts)}）" if parts else ""
        alc_note = (
            f"饮酒 Day+1 恢复窗口：昨夜记录{alc_lbl or '饮酒'}，"
            f"饮酒会破坏深睡/REM 与糖原再合成{tail}，今日禁止进阶加量，宜保守减量或休息。"
        )
        alerts.append(_alert("alcohol_day_plus_1", "info", "饮酒次日恢复观察", alc_note))
    if spo2_low:
        alerts.append(_alert(
            "spo2_below_80", "warn", "夜间最低血氧偏低提示",
            f"昨夜最低血氧 {spo2_lowest}%（<{rr.SPO2_LOW_THRESHOLD}%），"
            "今日已触发保守护栏（封顶 Z2 / 35 min）；建议侧卧睡姿并保持鼻腔"
            "气道通畅，如持续偏低建议睡眠呼吸筛查。",
        ))
    w_sum, w_alerts = evaluate_weekly_weight_alerts(cur_week_weights, prev_week_weights)
    alerts.extend(w_alerts)
    w_delta = w_sum.get("delta_kg") if w_sum.get("comparable") else None
    tags = [
        *([f"昨夜{alc_lbl or '饮酒'}（Day+1）"] if alc else []),
        *(["下夜班次日"] if n_prev else []),
        *(["今日夜班"] if n_today else []),
        *([f"最低血氧 {spo2_lowest}%"] if spo2_lowest is not None else []),
        *([f"周均体重 {w_delta:+.2f}kg"] if w_delta is not None else []),
    ]
    tips = (
        list(RECOVERY_TEMPLATES_BY_LEVEL["SLEEP_NON_PHARM"]["steps"])
        if ((sleep_score is not None and sleep_score < rr.SLEEP_SCORE_LOW) or spo2_low or alc)
        else []
    )
    return {
        "date": day.isoformat(),
        "prev_date": prev_log.get("date") or (day - dt.timedelta(days=1)).isoformat(),
        "has_prev_log": bool(prev_log.get("has_log")), "alcohol_prev": alc,
        "alcohol_prev_label": alc_lbl,
        "alcohol_prev_units": int(prev_log.get("alcohol_units") or 0),
        "alcohol_day_plus_1_crash": alc, "alcohol_day_plus_1_note": alc_note,
        "night_shift_prev": n_prev, "night_shift_today": n_today,
        "heavy_meals_prev": bool(prev_log.get("heavy_meals")),
        "late_meals_prev": bool(prev_log.get("late_meals")),
        "spo2_lowest": spo2_lowest, "spo2_below_80": spo2_low, "weight_weekly": w_sum,
        "non_pharm_sleep_tips": tips, "gentle_alerts": alerts, "tags": tags,
        "sleep_score": sleep_score, "hrv_last_night_avg": _num(hrv_last_night_avg),
        "body_battery_morning": body_battery_morning,
    }


def aggregate_weekly_lifestyle(
    daily_summaries: list[dict[str, Any]], *,
    cur_week_weights: Sequence[float | None] = (), prev_week_weights: Sequence[float | None] = (),
) -> dict[str, Any]:
    """汇总一周 7 天的生活日志、饮酒 Day+1 均值、血氧低值与周均体重四档预警。"""
    alc = [d for d in daily_summaries if d.get("alcohol_prev")]
    alc_dates = [d["date"] for d in alc]
    night_dates = sorted({
        *(d["date"] for d in daily_summaries if d.get("night_shift_today")),
        *(
            d["prev_date"] for d in daily_summaries
            if d.get("night_shift_prev") and d.get("prev_date")
        ),
    })
    spo2_vals = [int(d["spo2_lowest"]) for d in daily_summaries if d.get("spo2_lowest") is not None]
    spo2_dates = [d["date"] for d in daily_summaries if d.get("spo2_below_80")]

    alerts: list[dict[str, str]] = []
    if spo2_dates:
        joined = ", ".join(spo2_dates)
        alerts.append(_alert(
            "weekly_spo2_below_80", "warn", "本周出现夜间最低血氧 < 80%",
            f"本周共有 {len(spo2_dates)} 晚（{joined}）夜间最低血氧跌破 80%。"
            "建议优先侧卧睡姿并保持气道通畅，持续异常建议进一步睡眠呼吸筛查。",
        ))
    w_sum, w_alerts = evaluate_weekly_weight_alerts(
        cur_week_weights, prev_week_weights, window_label="本周"
    )
    alerts.extend(w_alerts)
    return {
        "alcohol_days": len(alc_dates), "alcohol_day_plus_1_dates": alc_dates,
        "alcohol_day_plus_1_avg_sleep_score": _avg(
            [float(d["sleep_score"]) for d in alc if d.get("sleep_score") is not None], 1
        ),
        "alcohol_day_plus_1_avg_hrv": _avg(
            [
                float(d["hrv_last_night_avg"])
                for d in alc if d.get("hrv_last_night_avg") is not None
            ], 1,
        ),
        "night_shift_days_count": len(night_dates), "night_shift_dates": night_dates,
        "spo2_below_80_days": len(spo2_dates), "spo2_below_80_dates": spo2_dates,
        "min_spo2": min(spo2_vals) if spo2_vals else None,
        "weight_weekly": w_sum, "gentle_alerts": alerts,
        "days": [
            {
                "date": d["date"], "alcohol_prev": bool(d.get("alcohol_prev")),
                "alcohol_prev_label": d.get("alcohol_prev_label"),
                "night_shift_prev": bool(d.get("night_shift_prev")),
                "night_shift_today": bool(d.get("night_shift_today")),
                "spo2_lowest": d.get("spo2_lowest"), "spo2_below_80": bool(d.get("spo2_below_80")),
            }
            for d in daily_summaries
        ],
    }
