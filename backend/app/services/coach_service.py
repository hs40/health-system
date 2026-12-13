"""教练服务：日报 LLM 叙述分析 + 当日计划兼容包装（风险判定不可被模型覆盖）。"""

from __future__ import annotations

import datetime as dt
import json
import logging

from sqlmodel import Session, select

from app.adapters.llm import DEFAULT_SCOPE, LlmAdapter
from app.config import Settings
from app.db.models import DailyReportRow
from app.errors import AppError
from app.schemas.domain import DailyReport, TrainingSession
from app.schemas.enums import AuditCategory, ErrorCode
from app.services.daily_plan_gate import resolve_daily_risk
from app.services.plan_context import save_daily_report_mutation
from app.storage.audit_store import record as audit
from app.storage.config_store import effective_llm_config

logger = logging.getLogger("hs.services.coach")
ANALYSIS_SYSTEM = (
    "你是一名严谨的运动与恢复分析助手。你只依据给定的聚合指标与生活日志摘要做解释与建议，"
    "不诊断疾病、不给出用药建议。当出现饮酒 Day+1 恢复下降、"
    "夜班、夜间最低血氧 <80% 或周均体重显著变动预警时，"
    "必须给予温和且明确的风险/营养提醒并建议保守训练；"
    "若数据不足或存在风险标记，必须明确指出并建议保守处理。输出必须是 JSON 对象。"
)


def _report_payload(report: DailyReport) -> dict:
    """只发送聚合/派生指标（不含原始逐秒数据；仅发晨起电量，不发残值）。"""
    risk, rec, ls = report.risk, report.recovery or {}, report.lifestyle or {}
    ls_compact = (
        {
            "alcohol_prev": bool(ls.get("alcohol_prev")),
            "alcohol_prev_label": ls.get("alcohol_prev_label"),
            "night_shift_prev": bool(ls.get("night_shift_prev")),
            "night_shift_today": bool(ls.get("night_shift_today")),
            "spo2_lowest": ls.get("spo2_lowest"),
            "spo2_below_80": bool(ls.get("spo2_below_80")),
            "weight_weekly": ls.get("weight_weekly"),
            "gentle_alert_titles": [
                a.get("title") for a in (ls.get("gentle_alerts") or []) if isinstance(a, dict)
            ],
        }
        if ls else None
    )
    return {
        "date": report.date.isoformat(),
        "priority": risk.priority.value if risk else None,
        "data_state": risk.data_state.value if risk else None,
        "risk_rules": risk.triggered_rules if risk else [],
        "missing_inputs": risk.missing_inputs if risk else [],
        "data_quality": report.quality.grade.value,
        "quality_missing": report.quality.missing,
        "resting_heart_rate": rec.get("resting_heart_rate"),
        "hrv_last_night_avg": rec.get("hrv_last_night_avg"),
        "body_battery_morning": rec.get("body_battery_morning"),
        "sleep_score": rec.get("sleep_score"),
        "sleep_duration_sec": (report.sleep or {}).get("duration_sec"),
        "acwr": report.acwr.model_dump(mode="json") if report.acwr else None,
        "load_combined": report.load.combined if report.load else None,
        "limitations": report.limitations,
        "lifestyle": ls_compact,
    }


def analyze_daily(
    session: Session, day: dt.date, settings: Settings, *, model: str | None = None
) -> dict:
    """对已生成的日报做 LLM 叙述分析，并写回 over_under_analysis。"""
    row = session.exec(select(DailyReportRow).where(DailyReportRow.date == day)).first()
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, f"日报不存在，无法分析: {day}")
    report = DailyReport(**row.payload)
    report.risk = report.risk or resolve_daily_risk(session, report)

    llm = LlmAdapter(settings, runtime=effective_llm_config(session, settings))
    ask = (
        "以下是当日聚合指标（JSON）：\n"
        + json.dumps(_report_payload(report), ensure_ascii=False)
        + "\n请输出 JSON，字段：summary(string)、over_under(string，过量/不足分析)、"
        "suggestions(string[]，可执行建议)、cautions(string[]，注意事项)。"
    )
    data = llm.chat_json(
        [{"role": "system", "content": ANALYSIS_SYSTEM}, {"role": "user", "content": ask}],
        model=model, required_keys=("summary", "over_under", "suggestions"),
    )
    report.over_under_analysis = data.get("over_under")
    save_daily_report_mutation(session, row, report)
    audit(
        session, AuditCategory.MODEL_CHANGE, ref=day.isoformat(),
        detail={
            "purpose": "daily_analysis", "scope": DEFAULT_SCOPE,
            "model": model or settings.llm_model_daily, "result": "ok", "output": data,
        },
        audit_dir=settings.audit_dir,
    )
    return data


def build_today_plan(
    session: Session, day: dt.date, settings: Settings, *, model: str | None = None
) -> TrainingSession | None:
    """兼容包装：委托 daily_coach_service 唯一每日计划生成引擎（纯规则不调 LLM）。"""
    del model
    from app.services.daily_coach_service import _generate_daily_proposal_core

    prop = _generate_daily_proposal_core(
        session, day, settings, use_llm=False,
        require_report=True, require_confirmed_week=True, allow_blocked_none=True,
    )
    return prop.proposed_session if prop is not None else None
