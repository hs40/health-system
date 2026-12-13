"""教练服务（TA.10）：LLM 编排 —— 日报叙述分析 + 当日计划生成。

**硬性边界（REQ-RISK-002 / REQ-RISK-003）**：
- 风险判定由 ``domain.risk`` 的程序逻辑给出，**模型不得覆盖**；
- 高风险或存在硬性拦截 → **不生成当天计划**（即便模型给出了方案）；
- LLM 仅负责「叙述 / 解释 / 建议」，且输出必须通过 JSON 结构校验。
"""

from __future__ import annotations

import datetime as dt
import json
import logging

from sqlmodel import Session, select

from app.adapters.llm import DEFAULT_SCOPE, LlmAdapter
from app.config import Settings
from app.db.models import DailyReportRow, RiskAssessmentRow
from app.domain import equipment
from app.domain.indoor_cardio import NO_EQUIPMENT_CARDIO_PROMPT_HINT
from app.domain.plan_rules import valid_zone as _valid_zone
from app.errors import AppError
from app.schemas.domain import DailyReport, RiskAssessment, StrengthSet, TrainingSession
from app.schemas.enums import (
    AuditCategory,
    DataState,
    ErrorCode,
    PriorityLevel,
    Sport,
)
from app.storage.audit_store import record as audit
from app.storage.config_store import effective_llm_config, effective_training_profile

logger = logging.getLogger("hs.services.coach")

_SPORTS = {s.value: s for s in Sport}


def _planned_zone(report: DailyReport, day: dt.date) -> str | None:
    """周计划当天安排的目标区间（调整日强度基准的继承来源）。"""
    for d in report.week_plan or []:
        if d.date == day:
            return _valid_zone(d.session.target_hr_zone) if d.session else None
    return None


def _equipment_line(session: Session, settings: Settings) -> str:
    """力量器材说明（REQ-PLAN-003），优先读取运行时配置的实测哑铃档位。"""
    prof = effective_training_profile(session, settings)
    return equipment.describe(
        prof.dumbbell_weights_kg, is_pair=prof.dumbbell_is_pair
    )


def _parse_strength(raw: object) -> list[StrengthSet] | None:
    """解析模型给出的力量处方（REQ-PLAN-002 负重）；单条不合法则跳过，不影响整体。"""
    if not isinstance(raw, list) or not raw:
        return None
    out: list[StrengthSet] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            out.append(StrengthSet(**item))
        except Exception:  # noqa: BLE001 - 单条不合法不拖垮整份计划
            logger.warning("忽略无法解析的力量组：%s", item)
    return out or None


ANALYSIS_SYSTEM = (
    "你是一名严谨的运动与恢复分析助手。你只依据给定的聚合指标与生活日志摘要做解释与建议，"
    "不诊断疾病、不给出用药建议。当出现饮酒 Day+1 恢复下降、"
    "夜班、夜间最低血氧 <80% 或周均体重显著变动预警时，"
    "必须给予温和且明确的风险/营养提醒并建议保守训练；"
    "若数据不足或存在风险标记，必须明确指出并建议保守处理。输出必须是 JSON 对象。"
)

PLAN_SYSTEM = (
    "你是一名训练处方助手。基于给定的恢复指标、基线、昨日运动与风险等级，生成**当天一次**训练处方。"
    "若风险为高风险或数据不足，请把 sport 设为 null 并在 rationale 说明原因。"
    "严禁连续两天安排力量训练，严禁高强度跑步次日安排力量训练；"
    "若生成力量训练，必须建议 19:30 前完成，并按目标分层控制组休"
    "（最大力量 120–240s / 增肌 60–90s / 肌耐力 30–60s）。"
    f"{NO_EQUIPMENT_CARDIO_PROMPT_HINT}"
    "不要给出医学诊断。输出必须是 JSON 对象。"
)


def _resolve_risk(session: Session, report: DailyReport) -> RiskAssessment | None:
    """取得日报对应的风险结论：优先 payload 快照，缺失时回落到 ``risk_assessment`` 表。

    2026-10-22 起历史 payload 不再携带 ``risk``（Q29/Q30），权威数据在独立表中。
    两者都没有 → ``None``（该日报生成于新规则上线之前且未回填），调用方按
    「无判定」处理：不拦截、不做强度调整。
    """
    if report.risk is not None:
        return report.risk
    row = session.exec(
        select(RiskAssessmentRow).where(RiskAssessmentRow.date == report.date)
    ).first()
    if row is None:
        return None
    return RiskAssessment(
        date=row.date,
        priority=PriorityLevel(row.priority),
        data_state=DataState(row.data_state),
        triggered_rules=list((row.triggered_rules or {}).get("rules", [])),
        evidence=row.evidence or {},
        missing_inputs=list((row.missing_inputs or {}).get("items", [])),
        volume_halved=row.volume_halved,
        intensity_reduced=row.intensity_reduced,
        floored_at_recovery_template=row.floored_at_recovery_template,
        rule_version=row.rule_version,
        decided_at=row.decided_at,
    )


def _report_payload(report: DailyReport) -> dict:
    """只发送聚合/派生指标（REQ-PRIV-001），不含原始逐秒数据。

    2026-10-22：``risk_level`` / ``risk_rules``（三级体系）已随 Q1/Q8 退役，
    改为发送 ``priority`` / ``data_state`` / ``missing_inputs``。
    """
    risk = report.risk
    ls = report.lifestyle or {}
    lifestyle_compact = (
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
        if ls
        else None
    )
    return {
        "date": report.date.isoformat(),
        "priority": risk.priority.value if risk else None,
        "data_state": risk.data_state.value if risk else None,
        "risk_rules": risk.triggered_rules if risk else [],
        "missing_inputs": risk.missing_inputs if risk else [],
        "data_quality": report.quality.grade.value,
        "quality_missing": report.quality.missing,
        "resting_heart_rate": (report.recovery or {}).get("resting_heart_rate"),
        "hrv_last_night_avg": (report.recovery or {}).get("hrv_last_night_avg"),
        # 晨起电量（醒时值）是风险判据；残值 body_battery_wake 不发给模型，
        # 否则模型会把傍晚残值当成「晨起电量」写进早间建议。
        "body_battery_morning": (report.recovery or {}).get("body_battery_morning"),
        "sleep_score": (report.recovery or {}).get("sleep_score"),
        "sleep_duration_sec": (report.sleep or {}).get("duration_sec"),
        "acwr": report.acwr.model_dump(mode="json") if report.acwr else None,
        "load_combined": report.load.combined if report.load else None,
        "limitations": report.limitations,
        "lifestyle": lifestyle_compact,
    }


def analyze_daily(
    session: Session, day: dt.date, settings: Settings, *, model: str | None = None
) -> dict:
    """对已生成的日报做 LLM 叙述分析，并写回 ``over_under_analysis``。"""
    row = session.exec(
        select(DailyReportRow).where(DailyReportRow.date == day)
    ).first()
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, f"日报不存在，无法分析: {day}")
    report = DailyReport(**row.payload)
    # 历史 payload 可能不含 risk（Q29/Q30 已清理）→ 从 risk_assessment 表取回
    report.risk = _resolve_risk(session, report)

    llm = LlmAdapter(settings, runtime=effective_llm_config(session, settings))
    messages = [
        {"role": "system", "content": ANALYSIS_SYSTEM},
        {
            "role": "user",
            "content": (
                "以下是当日聚合指标（JSON）：\n"
                + json.dumps(_report_payload(report), ensure_ascii=False)
                + "\n请输出 JSON，字段：summary(string)、over_under(string，过量/不足分析)、"
                "suggestions(string[]，可执行建议)、cautions(string[]，注意事项)。"
            ),
        },
    ]
    data = llm.chat_json(
        messages,
        model=model,
        required_keys=("summary", "over_under", "suggestions"),
    )

    report.over_under_analysis = data.get("over_under")
    report.version += 1
    row.payload = report.model_dump(mode="json")
    row.version = report.version
    session.add(row)
    session.commit()

    audit(
        session,
        AuditCategory.MODEL_CHANGE,
        ref=day.isoformat(),
        detail={
            "purpose": "daily_analysis",
            "scope": DEFAULT_SCOPE,
            "model": model or settings.llm_model_daily,
            "result": "ok",
            "output": data,
        },
        audit_dir=settings.audit_dir,
    )
    return data


def build_today_plan(
    session: Session,
    day: dt.date,
    settings: Settings,
    *,
    model: str | None = None,
) -> TrainingSession | None:
    """薄兼容包装：统一委托 ``daily_coach_service`` 唯一每日计划生成引擎。"""
    _ = model
    from app.services.daily_coach_service import _generate_daily_proposal_core

    prop = _generate_daily_proposal_core(
        session,
        day,
        settings,
        use_llm=False,
        require_report=True,
        require_confirmed_week=True,
        allow_blocked_none=True,
    )
    return prop.proposed_session if prop is not None else None
