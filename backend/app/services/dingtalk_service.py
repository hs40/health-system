"""钉钉日报推送服务（纯函数 markdown 组装 + 容错推送与审计）。"""

from __future__ import annotations

import datetime as dt

from sqlmodel import Session, select

from app.adapters.dingtalk import DingTalkClient
from app.config import Settings
from app.db.models import DailyPlanProposalRow, DailyReportRow, TrainingSessionRow
from app.errors import AppError
from app.schemas.domain import DailyReport
from app.schemas.enums import AuditCategory, ErrorCode
from app.services.plan_context import latest_active_proposal
from app.storage.audit_store import record as audit

_DECISION_CN = {
    "REST": "强制休息", "DOWNGRADE": "自动降级", "UPGRADE_MAKEUP": "状态优良·升级/补课",
    "WEATHER_SWAP": "天气转室内", "MAINTAIN": "维持原计划",
}


def _fmt(value: object, unit: str = "") -> str:
    return f"{value}{unit}" if value is not None else "—"


def build_daily_markdown(
    report: DailyReport,
    *,
    plan_name: str | None,
    base_url: str,
    proposal: DailyPlanProposalRow | None = None,
) -> tuple[str, str]:
    """组装钉钉 markdown，返回 (title, text)。"""
    priority = report.risk.priority.value if report.risk else "—"
    quality = report.quality.grade.value if report.quality else "—"
    acwr = report.acwr
    if acwr is not None and acwr.ratio is not None:
        note = "（仅供参考）" if (not acwr.sufficient and acwr.note) else ""
        acwr_txt = f"{acwr.ratio:.2f}{note}"
    else:
        acwr_txt = "不可计算"

    rec, sleep = report.recovery or {}, report.sleep or {}
    s_sec = sleep.get("duration_sec")
    sleep_txt = f"{s_sec / 3600:.1f}h" if isinstance(s_sec, (int, float)) and s_sec else "—"
    ds = report.date.isoformat()
    lines = [
        f"📊 **每日训练报告 · {ds}**",
        f"- 优先级：{priority} · 数据质量：{quality}",
        f"- ACWR：{acwr_txt}",
        (
            f"- 恢复：静息 {_fmt(rec.get('resting_heart_rate'), ' bpm')}"
            f" · HRV {_fmt(rec.get('hrv_last_night_avg'), ' ms')}"
            f" · 睡眠 {sleep_txt} · 晨起电量 {_fmt(rec.get('body_battery_morning'))}"
        ),
    ]
    if proposal is not None:
        dec = _DECISION_CN.get(proposal.decision, proposal.decision)
        orig_name = (proposal.original_session or {}).get("name")
        prop_name = (proposal.proposed_session or {}).get("name") or plan_name or "休息/拉伸"
        rd = (
            f"Readiness {proposal.readiness_score} · "
            if proposal.readiness_score is not None else ""
        )
        if orig_name and orig_name != prop_name:
            lines.append(f"- 教练调课（{rd}{dec}）：{orig_name} → **{prop_name}**")
        else:
            lines.append(f"- 今日安排（{rd}{dec}）：**{prop_name}**")
        if reasons := list((proposal.evidence or {}).get("reasons") or []):
            lines.append(f"- 依据：{'；'.join(str(r) for r in reasons[:2])}")
        lines.append("- 待你确认：打开网页一键确认后写入佳明课程库")
    else:
        lines.append(f"- 今日安排：{plan_name or '无计划 / 休息'}")

    if ls := report.lifestyle:
        ww = ls.get("weight_weekly") or {}
        parts = [
            p for cond, p in (
                (ls.get("alcohol_prev"),
                 f"昨夜{ls.get('alcohol_prev_label') or '饮酒'}（Day+1恢复观察）"),
                (ls.get("night_shift_prev"), "下夜班次日"),
                (ls.get("night_shift_today"), "今日夜班"),
                (ls.get("spo2_lowest") is not None, f"最低血氧 {ls.get('spo2_lowest')}%"),
                (ww.get("comparable") and ww.get("delta_kg") is not None,
                 f"周均体重 {ww.get('delta_kg') or 0:+.2f}kg"),
            ) if cond
        ]
        if parts:
            lines.append(f"- 生活记录：{' · '.join(parts)}")
        for alert in ls.get("gentle_alerts") or []:
            code = str(alert.get("code") or "")
            if code == "spo2_below_80" or code.startswith("weight_weekly_"):
                lines.append(f"- ⚠️ 温和警示：{alert.get('title')}（{alert.get('message')}）")

    if report.limitations:
        lines.append(f"- 提示：{report.limitations[0]}")
    if base_url:
        lines.append(f"[查看完整报告]({base_url.rstrip('/')}/reports/daily?date={ds})")
    return f"每日训练报告 · {ds}", "\n".join(lines)


def push_daily_report(session: Session, day: dt.date, settings: Settings) -> dict:
    """推送指定日期日报到钉钉；失败不抛（返回 ok=False），并落审计。"""
    client = DingTalkClient(settings)
    if not client.enabled:
        return {"ok": False, "skipped": True, "error": "未配置 DINGTALK_WEBHOOK"}

    row = session.exec(select(DailyReportRow).where(DailyReportRow.date == day)).first()
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, f"日报不存在，无法推送: {day}")
    ts = session.exec(
        select(TrainingSessionRow).where(TrainingSessionRow.id == f"session-{day.isoformat()}")
    ).first()
    plan_name = ts.name if ts is not None else None
    title, text = build_daily_markdown(
        DailyReport(**row.payload),
        plan_name=plan_name,
        base_url=settings.app_base_url,
        proposal=latest_active_proposal(session, day),
    )
    error: str | None = None
    response: dict | None = None
    try:
        response = client.send_markdown(title, text)
    except Exception as exc:  # noqa: BLE001
        error = f"{type(exc).__name__}: {exc}"

    audit(
        session, AuditCategory.TASK, ref=f"dingtalk:{day.isoformat()}",
        detail={"ok": error is None, "error": error, "plan": plan_name},
        audit_dir=settings.audit_dir,
    )
    return {"ok": error is None, "error": error, "response": response}
