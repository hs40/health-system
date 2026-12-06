"""生活日志（Garmin lifestyle_logging）解析、睡眠/血氧/周均体重温和提示与周汇总（纯计算、无 IO）。

日期对齐口径（基于本地 raw 数据实测）：
- ``lifestyle_logging/{D-1}.json`` 记录前一日白天/睡前行为（饮酒、夜班、重餐等）；
- ``D`` 日早间日报对应前一夜睡眠/HRV/SpO2，因此前晚（``D-1``）的饮酒直接影响 ``D`` 日恢复；
- 周均体重变动四档预警（``info`` / ``warn``）仅作温和生理与营养提醒，绝不自动降级或锁死训练计划。
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Sequence
from typing import Any

from app.domain import rule_registry as rr
from app.domain.recovery_templates import RECOVERY_TEMPLATES_BY_LEVEL

_BEVERAGE_ZH = {
    "BEER": "啤酒",
    "WINE": "红酒",
    "SPIRIT": "烈酒",
    "COCKTAIL": "鸡尾酒",
}

_BEVERAGE_UNIT_ZH = {
    "BEER": "瓶",
    "WINE": "杯",
    "SPIRIT": "份",
    "COCKTAIL": "杯",
}


def _int_or_none(value: Any) -> int | None:
    try:
        return int(round(float(value))) if value is not None else None
    except (TypeError, ValueError):
        return None


def _float_or_none(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def extract_lowest_spo2(
    spo2_raw: dict[str, Any] | None,
    sleep_raw: dict[str, Any] | None,
) -> int | None:
    """提取夜间最低血氧（%）：优先 ``spo2.lowestSpO2``，缺失时回退睡眠 DTO。"""
    if isinstance(spo2_raw, dict):
        v = _int_or_none(spo2_raw.get("lowestSpO2"))
        if v is not None and 40 <= v <= 100:
            return v
    if isinstance(sleep_raw, dict):
        dto = sleep_raw.get("dailySleepDTO")
        if isinstance(dto, dict):
            v = _int_or_none(dto.get("lowestSpO2Value"))
            if v is not None and 40 <= v <= 100:
                return v
    return None


def _format_alcohol_label(details: list[dict[str, Any]]) -> tuple[int, str]:
    total_units = 0
    parts: list[str] = []
    for d in details:
        if not isinstance(d, dict):
            continue
        amt = _int_or_none(d.get("amount")) or 0
        sub = str(d.get("subTypeName") or "").upper()
        if amt > 0:
            total_units += amt
            kind = _BEVERAGE_ZH.get(sub, "饮酒")
            unit = _BEVERAGE_UNIT_ZH.get(sub, "份")
            parts.append(f"{kind} {amt} {unit}")
    if parts:
        return total_units, "、".join(parts)
    if total_units > 0:
        return total_units, f"饮酒 {total_units} 份"
    return 1, "饮酒"


def parse_lifestyle_raw(raw: dict[str, Any] | None, on_date: dt.date) -> dict[str, Any]:
    """解析单日 Garmin ``lifestyle_logging`` 原始 JSON。"""
    entries = (raw or {}).get("dailyLogsReport") if isinstance(raw, dict) else None
    if not isinstance(entries, list):
        entries = []

    has_log = False
    alcohol = False
    alcohol_units = 0
    alcohol_label: str | None = None
    night_shift = False
    heavy_meals = False
    late_meals = False

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        status = str(entry.get("logStatus") or "")
        if status in ("YES", "NO"):
            has_log = True
        if status != "YES":
            continue

        bid = entry.get("behaviourId")
        name = str(entry.get("name") or "")
        details = entry.get("details") if isinstance(entry.get("details"), list) else []

        if bid == 1 or name == "Alcohol":
            alcohol = True
            alcohol_units, alcohol_label = _format_alcohol_label(details)
        elif bid == 3721 or name == "夜班":
            night_shift = True
        elif bid == 5 or name == "Heavy Meals":
            heavy_meals = True
        elif bid == 6 or name == "Late Meals":
            late_meals = True

    return {
        "date": on_date.isoformat(),
        "has_log": has_log,
        "alcohol": alcohol,
        "alcohol_units": alcohol_units,
        "alcohol_label": alcohol_label,
        "night_shift": night_shift,
        "heavy_meals": heavy_meals,
        "late_meals": late_meals,
    }


def _clean_weights(values: Sequence[float | None]) -> list[float]:
    out: list[float] = []
    for v in values:
        if v is None or isinstance(v, bool):
            continue
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(f) and 25.0 <= f <= 250.0:
            out.append(f)
    return out


def evaluate_weekly_weight_alerts(
    cur_weights: Sequence[float | None],
    prev_weights: Sequence[float | None],
    *,
    window_label: str = "近7日",
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """周均体重变动四档温和预警（双窗均须 >= 3 天有效称重，互斥触发，绝不锁课）。"""
    cur = _clean_weights(cur_weights)
    prev = _clean_weights(prev_weights)
    min_days = rr.WEIGHT_WEEKLY_MIN_DAYS
    if len(cur) < min_days or len(prev) < min_days:
        return (
            {
                "comparable": False,
                "cur_days": len(cur),
                "prev_days": len(prev),
                "cur_avg_kg": round(sum(cur) / len(cur), 2) if cur else None,
                "prev_avg_kg": round(sum(prev) / len(prev), 2) if prev else None,
                "delta_kg": None,
                "alert_code": None,
                "alert_level": None,
            },
            [],
        )

    cur_avg = round(sum(cur) / len(cur), 2)
    prev_avg = round(sum(prev) / len(prev), 2)
    delta = round(cur_avg - prev_avg, 2)

    alerts: list[dict[str, str]] = []
    alert_code: str | None = None
    alert_level: str | None = None

    if delta < -rr.WEIGHT_WEEKLY_WARN_DELTA_KG:
        alert_code = "weight_weekly_drop_gt_1kg"
        alert_level = "warn"
        alerts.append(
            {
                "code": alert_code,
                "level": alert_level,
                "title": f"{window_label}周均体重快速下降（{delta:+.2f} kg）",
                "message": (
                    f"{window_label}均重 {cur_avg:.1f} kg"
                    f"（前7日 {prev_avg:.1f} kg，变化 {delta:+.2f} kg）。"
                    "下降超过 1.0 kg 提示可能超出安全减脂赤字并伴随瘦体重流失、"
                    "基础代谢下滑（可达基线 82%）或隐性脱水疲劳；温情建议："
                    "适度回调饮食缺口，守住 1.6–2.0 g/kg/d 优质蛋白并留意晨脉"
                    "（本提示不锁死课表）。"
                ),
            }
        )
    elif delta < -rr.WEIGHT_WEEKLY_INFO_DELTA_KG:
        alert_code = "weight_weekly_drop_gt_05kg"
        alert_level = "info"
        alerts.append(
            {
                "code": alert_code,
                "level": alert_level,
                "title": f"{window_label}周均体重温和下降（{delta:+.2f} kg）",
                "message": (
                    f"{window_label}均重 {cur_avg:.1f} kg"
                    f"（前7日 {prev_avg:.1f} kg，变化 {delta:+.2f} kg）。"
                    "减脂节奏理想，建议继续保持 1.6–2.0 g/kg/d 蛋白摄入与规律抗阻以保护肌肉量。"
                ),
            }
        )
    elif delta > rr.WEIGHT_WEEKLY_WARN_DELTA_KG:
        alert_code = "weight_weekly_gain_gt_1kg"
        alert_level = "warn"
        alerts.append(
            {
                "code": alert_code,
                "level": alert_level,
                "title": f"{window_label}周均体重上升超 1.0 kg（{delta:+.2f} kg）",
                "message": (
                    f"{window_label}均重 {cur_avg:.1f} kg"
                    f"（前7日 {prev_avg:.1f} kg，变化 {delta:+.2f} kg）。"
                    "建议温和回溯近期总热量、高钠/宵夜聚餐水钠滞留、酒精效应"
                    "或作息波动，配合大肌群抗阻与 Z2 有氧平稳调节。"
                ),
            }
        )
    elif delta > rr.WEIGHT_WEEKLY_INFO_DELTA_KG:
        alert_code = "weight_weekly_gain_gt_05kg"
        alert_level = "info"
        alerts.append(
            {
                "code": alert_code,
                "level": alert_level,
                "title": f"{window_label}周均体重轻微上浮（{delta:+.2f} kg）",
                "message": (
                    f"{window_label}均重 {cur_avg:.1f} kg"
                    f"（前7日 {prev_avg:.1f} kg，变化 {delta:+.2f} kg）。"
                    "优先排查高碳水/高钠日水钠滞留、重力量后微修复充水或睡眠不足"
                    "皮质醇涨浮，均衡正餐并观察下周走势。"
                ),
            }
        )

    summary = {
        "comparable": True,
        "cur_days": len(cur),
        "prev_days": len(prev),
        "cur_avg_kg": cur_avg,
        "prev_avg_kg": prev_avg,
        "delta_kg": delta,
        "alert_code": alert_code,
        "alert_level": alert_level,
    }
    return summary, alerts


def build_daily_lifestyle_summary(
    *,
    day: dt.date,
    prev_log: dict[str, Any],
    today_log: dict[str, Any],
    week_night_shift_prev: bool = False,
    week_night_shift_today: bool = False,
    spo2_lowest: int | None = None,
    sleep_score: int | None = None,
    hrv_last_night_avg: float | None = None,
    body_battery_morning: int | None = None,
    cur_week_weights: Sequence[float | None] = (),
    prev_week_weights: Sequence[float | None] = (),
) -> dict[str, Any]:
    """组装日报消费的生活日志摘要与温和风险提示（``day`` 为日报日期，前晚为 ``day-1``）。"""
    alcohol_prev = bool(prev_log.get("alcohol"))
    alcohol_label = prev_log.get("alcohol_label") if alcohol_prev else None
    night_prev = bool(prev_log.get("night_shift")) or bool(week_night_shift_prev)
    night_today = bool(today_log.get("night_shift")) or bool(week_night_shift_today)
    spo2_low = spo2_lowest is not None and spo2_lowest < rr.SPO2_LOW_THRESHOLD

    alcohol_note: str | None = None
    if alcohol_prev:
        metrics_parts: list[str] = []
        if sleep_score is not None:
            metrics_parts.append(f"睡眠分 {sleep_score}")
        if hrv_last_night_avg is not None:
            metrics_parts.append(f"HRV {hrv_last_night_avg:.0f} ms")
        if body_battery_morning is not None:
            metrics_parts.append(f"晨起电量 {body_battery_morning}")
        tail = f"（今日 {' · '.join(metrics_parts)}）" if metrics_parts else ""
        alcohol_note = (
            f"饮酒 Day+1 恢复窗口：昨夜记录{alcohol_label or '饮酒'}，"
            f"饮酒会破坏深睡/REM 与糖原再合成{tail}，今日禁止进阶加量，宜保守减量或休息。"
        )

    alerts: list[dict[str, str]] = []
    if alcohol_prev:
        alerts.append(
            {
                "code": "alcohol_day_plus_1",
                "level": "info",
                "title": "饮酒次日恢复观察",
                "message": alcohol_note or "昨夜有饮酒记录，今日暂停进阶加量并优先补水恢复。",
            }
        )
    if spo2_low:
        alerts.append(
            {
                "code": "spo2_below_80",
                "level": "warn",
                "title": "夜间最低血氧偏低提示",
                "message": (
                    f"昨夜最低血氧 {spo2_lowest}%（<{rr.SPO2_LOW_THRESHOLD}%），"
                    "今日已触发保守护栏（封顶 Z2 / 35 min）；建议侧卧睡姿并保持鼻腔"
                    "气道通畅，如持续偏低建议睡眠呼吸筛查。"
                ),
            }
        )

    weight_summary, weight_alerts = evaluate_weekly_weight_alerts(
        cur_week_weights, prev_week_weights, window_label="近7日"
    )
    alerts.extend(weight_alerts)

    tags: list[str] = []
    if alcohol_prev:
        tags.append(f"昨夜{alcohol_label or '饮酒'}（Day+1）")
    if night_prev:
        tags.append("下夜班次日")
    if night_today:
        tags.append("今日夜班")
    if spo2_lowest is not None:
        tags.append(f"最低血氧 {spo2_lowest}%")
    if weight_summary.get("comparable") and weight_summary.get("delta_kg") is not None:
        tags.append(f"周均体重 {weight_summary['delta_kg']:+.2f}kg")

    non_pharm_pack: list[str] = []
    if (sleep_score is not None and sleep_score < rr.SLEEP_SCORE_LOW) or spo2_low or alcohol_prev:
        non_pharm_pack = list(RECOVERY_TEMPLATES_BY_LEVEL["SLEEP_NON_PHARM"]["steps"])

    return {
        "date": day.isoformat(),
        "prev_date": prev_log.get("date") or (day - dt.timedelta(days=1)).isoformat(),
        "has_prev_log": bool(prev_log.get("has_log")),
        "alcohol_prev": alcohol_prev,
        "alcohol_prev_label": alcohol_label,
        "alcohol_prev_units": int(prev_log.get("alcohol_units") or 0),
        "alcohol_day_plus_1_crash": alcohol_prev,
        "alcohol_day_plus_1_note": alcohol_note,
        "night_shift_prev": night_prev,
        "night_shift_today": night_today,
        "heavy_meals_prev": bool(prev_log.get("heavy_meals")),
        "late_meals_prev": bool(prev_log.get("late_meals")),
        "spo2_lowest": spo2_lowest,
        "spo2_below_80": spo2_low,
        "weight_weekly": weight_summary,
        "non_pharm_sleep_tips": non_pharm_pack,
        "gentle_alerts": alerts,
        "tags": tags,
        "sleep_score": sleep_score,
        "hrv_last_night_avg": _float_or_none(hrv_last_night_avg),
        "body_battery_morning": body_battery_morning,
    }


def aggregate_weekly_lifestyle(
    daily_summaries: list[dict[str, Any]],
    *,
    cur_week_weights: Sequence[float | None] = (),
    prev_week_weights: Sequence[float | None] = (),
) -> dict[str, Any]:
    """汇总一周 7 天的生活日志、饮酒 Day+1 均值、血氧低值与周均体重四档预警。"""
    alcohol_dates = [d["date"] for d in daily_summaries if d.get("alcohol_prev")]
    alc_scores = [
        float(d["sleep_score"])
        for d in daily_summaries
        if d.get("alcohol_prev") and d.get("sleep_score") is not None
    ]
    alc_hrvs = [
        float(d["hrv_last_night_avg"])
        for d in daily_summaries
        if d.get("alcohol_prev") and d.get("hrv_last_night_avg") is not None
    ]

    night_dates = sorted(
        {
            *(d["date"] for d in daily_summaries if d.get("night_shift_today")),
            *(
                d["prev_date"]
                for d in daily_summaries
                if d.get("night_shift_prev") and d.get("prev_date")
            ),
        }
    )

    spo2_vals = [
        int(d["spo2_lowest"])
        for d in daily_summaries
        if d.get("spo2_lowest") is not None
    ]
    spo2_lt80_dates = [d["date"] for d in daily_summaries if d.get("spo2_below_80")]

    gentle_alerts: list[dict[str, str]] = []
    if spo2_lt80_dates:
        joined = ", ".join(spo2_lt80_dates)
        gentle_alerts.append(
            {
                "code": "weekly_spo2_below_80",
                "level": "warn",
                "title": "本周出现夜间最低血氧 < 80%",
                "message": (
                    f"本周共有 {len(spo2_lt80_dates)} 晚（{joined}）夜间最低血氧跌破 80%。"
                    "建议优先侧卧睡姿并保持气道通畅，持续异常建议进一步睡眠呼吸筛查。"
                ),
            }
        )

    weight_summary, weight_alerts = evaluate_weekly_weight_alerts(
        cur_week_weights, prev_week_weights, window_label="本周"
    )
    gentle_alerts.extend(weight_alerts)

    compact_days = [
        {
            "date": d["date"],
            "alcohol_prev": bool(d.get("alcohol_prev")),
            "alcohol_prev_label": d.get("alcohol_prev_label"),
            "night_shift_prev": bool(d.get("night_shift_prev")),
            "night_shift_today": bool(d.get("night_shift_today")),
            "spo2_lowest": d.get("spo2_lowest"),
            "spo2_below_80": bool(d.get("spo2_below_80")),
        }
        for d in daily_summaries
    ]

    return {
        "alcohol_days": len(alcohol_dates),
        "alcohol_day_plus_1_dates": alcohol_dates,
        "alcohol_day_plus_1_avg_sleep_score": (
            round(sum(alc_scores) / len(alc_scores), 1) if alc_scores else None
        ),
        "alcohol_day_plus_1_avg_hrv": (
            round(sum(alc_hrvs) / len(alc_hrvs), 1) if alc_hrvs else None
        ),
        "night_shift_days_count": len(night_dates),
        "night_shift_dates": night_dates,
        "spo2_below_80_days": len(spo2_lt80_dates),
        "spo2_below_80_dates": spo2_lt80_dates,
        "min_spo2": min(spo2_vals) if spo2_vals else None,
        "weight_weekly": weight_summary,
        "gentle_alerts": gentle_alerts,
        "days": compact_days,
    }
