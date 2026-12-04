"""生活日志（Garmin lifestyle_logging）解析、睡眠/血氧风险提示与周汇总（纯计算、无 IO）。

日期对齐口径（基于 481 天本地 raw 数据实测）：
- ``lifestyle_logging/{D-1}.json`` 记录的是前一日白天/睡前行为（饮酒、睡前艾司唑仑剂量、夜班）；
- ``D`` 日早间日报对应前一夜睡眠/HRV/SpO2，因此前晚（``D-1``）的饮酒与艾司唑仑直接影响 ``D`` 日
  （即饮酒 Day+1 恢复暴跌、酒+0.5mg 艾司唑仑夜间最低 SpO2 < 80% 风险）；
- 本模块只负责确定性提取与温和风险提示，不作医学诊断或自行调药建议。
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from app.domain import rule_registry as rr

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
    estazolam_units = 0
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
        elif bid in (3776, 9916) or "艾司唑仑" in name or "安眠药" in name:
            amt = sum(
                max(0, _int_or_none(d.get("amount")) or 0)
                for d in details
                if isinstance(d, dict)
            )
            estazolam_units += amt if amt > 0 else 1
        elif bid == 3721 or name == "夜班":
            night_shift = True
        elif bid == 5 or name == "Heavy Meals":
            heavy_meals = True
        elif bid == 6 or name == "Late Meals":
            late_meals = True

    estazolam_mg = round(estazolam_units * rr.ESTAZOLAM_UNIT_MG, 2)
    if estazolam_mg <= 0:
        estazolam_tier = "none"
    elif abs(estazolam_mg - 0.25) < 1e-6:
        estazolam_tier = "0.25mg"
    elif abs(estazolam_mg - 0.5) < 1e-6:
        estazolam_tier = "0.5mg"
    else:
        estazolam_tier = f"{estazolam_mg:g}mg"

    return {
        "date": on_date.isoformat(),
        "has_log": has_log,
        "alcohol": alcohol,
        "alcohol_units": alcohol_units,
        "alcohol_label": alcohol_label,
        "estazolam_units": estazolam_units,
        "estazolam_mg": estazolam_mg,
        "estazolam_tier": estazolam_tier,
        "night_shift": night_shift,
        "heavy_meals": heavy_meals,
        "late_meals": late_meals,
    }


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
) -> dict[str, Any]:
    """组装日报消费的生活日志摘要与温和风险提示（``day`` 为日报日期，前晚为 ``day-1``）。"""
    alcohol_prev = bool(prev_log.get("alcohol"))
    alcohol_label = prev_log.get("alcohol_label") if alcohol_prev else None
    est_mg = float(prev_log.get("estazolam_mg") or 0.0)
    est_tier = str(prev_log.get("estazolam_tier") or "none")
    night_prev = bool(prev_log.get("night_shift")) or bool(week_night_shift_prev)
    night_today = bool(today_log.get("night_shift")) or bool(week_night_shift_today)
    spo2_low = spo2_lowest is not None and spo2_lowest < rr.SPO2_LOW_THRESHOLD
    combo_05 = alcohol_prev and est_mg >= rr.ESTAZOLAM_HIGH_DOSE_MG - 1e-6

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
            f"饮酒后次日易出现睡眠评分、HRV 与晨起电量急性暴跌{tail}，今日宜保守减量或休息。"
        )

    alerts: list[dict[str, str]] = []
    if combo_05 and spo2_low:
        alerts.append(
            {
                "code": "alcohol_estazolam_05_spo2_below_80",
                "level": "warn",
                "title": "夜间低血氧温和警示（饮酒 + 0.5mg 艾司唑仑）",
                "message": (
                    f"昨夜同时记录了{alcohol_label or '饮酒'}与 {est_tier} 艾司唑仑，"
                    f"且昨夜最低血氧跌至 {spo2_lowest}%（低于 {rr.SPO2_LOW_THRESHOLD}%）。"
                    "历史数据提示「饮酒 + 0.5mg 艾司唑仑」叠加夜"
                    "最低血氧 <80% 风险明显升高（约 31.2%）。"
                    "温和建议：饮酒当晚尽量避免叠加艾司唑仑，注意睡姿与气道通畅；"
                    "用药剂量调整或减停请遵循专科医生指导，切勿自行骤停。"
                ),
            }
        )
    elif combo_05:
        spo2_txt = f"（昨夜最低血氧 {spo2_lowest}%）" if spo2_lowest is not None else ""
        alerts.append(
            {
                "code": "alcohol_estazolam_05_hypoxia_risk",
                "level": "warn",
                "title": "饮酒 + 0.5mg 艾司唑仑叠加温和提示",
                "message": (
                    f"昨夜同时记录了{alcohol_label or '饮酒'}与 {est_tier} 艾司唑仑{spo2_txt}。"
                    "该组合在历史记录中有较高概率引发夜间最低血氧跌破 80%"
                    "（气道抑制/打鼾低通气叠加）。"
                    "温和建议：应酬饮酒当晚尽量错开艾司唑仑；用药调整请先咨询专科医生，勿自行骤停。"
                ),
            }
        )
    elif spo2_low:
        alerts.append(
            {
                "code": "spo2_below_80",
                "level": "info",
                "title": "夜间最低血氧偏低提示",
                "message": (
                    f"昨夜最低血氧 {spo2_lowest}%（<{rr.SPO2_LOW_THRESHOLD}%），"
                    "建议关注鼻腔通畅与睡姿（侧卧优先），如持续偏低建议睡眠呼吸筛查。"
                ),
            }
        )

    tags: list[str] = []
    if alcohol_prev:
        tags.append(f"昨夜{alcohol_label or '饮酒'}（Day+1）")
    if est_mg > 0:
        tags.append(f"艾司唑仑 {est_tier}")
    if night_prev:
        tags.append("下夜班次日")
    if night_today:
        tags.append("今日夜班")
    if spo2_lowest is not None:
        tags.append(f"最低血氧 {spo2_lowest}%")

    return {
        "date": day.isoformat(),
        "prev_date": prev_log.get("date") or (day - dt.timedelta(days=1)).isoformat(),
        "has_prev_log": bool(prev_log.get("has_log")),
        "alcohol_prev": alcohol_prev,
        "alcohol_prev_label": alcohol_label,
        "alcohol_prev_units": int(prev_log.get("alcohol_units") or 0),
        "alcohol_day_plus_1_crash": alcohol_prev,
        "alcohol_day_plus_1_note": alcohol_note,
        "estazolam_prev_mg": est_mg,
        "estazolam_prev_tier": est_tier,
        "night_shift_prev": night_prev,
        "night_shift_today": night_today,
        "heavy_meals_prev": bool(prev_log.get("heavy_meals")),
        "late_meals_prev": bool(prev_log.get("late_meals")),
        "spo2_lowest": spo2_lowest,
        "spo2_below_80": spo2_low,
        "alcohol_estazolam_05_combo": combo_05,
        "gentle_alerts": alerts,
        "tags": tags,
        "sleep_score": sleep_score,
        "hrv_last_night_avg": _float_or_none(hrv_last_night_avg),
        "body_battery_morning": body_battery_morning,
    }


def aggregate_weekly_lifestyle(daily_summaries: list[dict[str, Any]]) -> dict[str, Any]:
    """汇总一周 7 天的生活日志、饮酒 Day+1 暴跌均值、艾司唑仑剂量分布与血氧风险。"""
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

    est_025_days = sum(1 for d in daily_summaries if d.get("estazolam_prev_tier") == "0.25mg")
    est_050_days = sum(
        1
        for d in daily_summaries
        if float(d.get("estazolam_prev_mg") or 0.0) >= rr.ESTAZOLAM_HIGH_DOSE_MG - 1e-6
    )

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
    combo_dates = [d["date"] for d in daily_summaries if d.get("alcohol_estazolam_05_combo")]
    combo_lt80_dates = [
        d["date"]
        for d in daily_summaries
        if d.get("alcohol_estazolam_05_combo") and d.get("spo2_below_80")
    ]

    gentle_alerts: list[dict[str, str]] = []
    if combo_lt80_dates:
        joined = ", ".join(combo_lt80_dates)
        gentle_alerts.append(
            {
                "code": "weekly_alcohol_estazolam_05_spo2_below_80",
                "level": "warn",
                "title": "本周出现「饮酒 + 0.5mg 艾司唑仑」伴夜间最低血氧 < 80%",
                "message": (
                    f"本周共有 {len(combo_lt80_dates)} 晚（{joined}）在饮酒并服用 "
                    "0.5mg 艾司唑仑后出现夜间最低血氧跌破 80%。"
                    "建议饮酒当晚尽量避免叠加 0.5mg 艾司唑仑，用药减停请在专科医生指导下进行。"
                ),
            }
        )
    elif combo_dates:
        joined = ", ".join(combo_dates)
        gentle_alerts.append(
            {
                "code": "weekly_alcohol_estazolam_05_combo",
                "level": "warn",
                "title": "本周出现「饮酒 + 0.5mg 艾司唑仑」叠加夜",
                "message": (
                    f"本周共有 {len(combo_dates)} 晚（{joined}）存在饮酒叠加 0.5mg 艾司唑仑。"
                    "该组合显著升高夜间最低血氧跌破 80% 风险，建议后续尽量错开；药物调整请遵医嘱。"
                ),
            }
        )

    compact_days = [
        {
            "date": d["date"],
            "alcohol_prev": bool(d.get("alcohol_prev")),
            "alcohol_prev_label": d.get("alcohol_prev_label"),
            "estazolam_prev_tier": d.get("estazolam_prev_tier") or "none",
            "night_shift_prev": bool(d.get("night_shift_prev")),
            "night_shift_today": bool(d.get("night_shift_today")),
            "spo2_lowest": d.get("spo2_lowest"),
            "spo2_below_80": bool(d.get("spo2_below_80")),
            "alcohol_estazolam_05_combo": bool(d.get("alcohol_estazolam_05_combo")),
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
        "estazolam_025_days": est_025_days,
        "estazolam_050_days": est_050_days,
        "night_shift_days_count": len(night_dates),
        "night_shift_dates": night_dates,
        "spo2_below_80_days": len(spo2_lt80_dates),
        "spo2_below_80_dates": spo2_lt80_dates,
        "min_spo2": min(spo2_vals) if spo2_vals else None,
        "combo_alcohol_estazolam_050_days": len(combo_dates),
        "combo_with_spo2_below_80_days": len(combo_lt80_dates),
        "gentle_alerts": gentle_alerts,
        "days": compact_days,
    }
