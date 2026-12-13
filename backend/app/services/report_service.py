"""报告服务门面（re-export ``app/services/reports/`` 下六模块的对外入口）。

子模块职责：``daily_load``（负荷/ACWR）、``daily_report``（日报/周计划卡片/冲突检测）、
``period_report``（周报/月报）、``goal_progress``（五项长期目标进展）、
``lifestyle_context``（生活日志 IO）、``report_store``（落库与审计）。
"""

from __future__ import annotations

from app.services.reports.daily_load import recompute_day_load, refresh_acwr
from app.services.reports.daily_report import build_week_cards, detect_day_conflicts, generate_daily
from app.services.reports.goal_progress import load_goal_progress
from app.services.reports.period_report import analyze_monthly, generate_monthly, generate_weekly

__all__ = [
    "analyze_monthly", "build_week_cards", "detect_day_conflicts",
    "generate_daily", "generate_monthly", "generate_weekly",
    "load_goal_progress", "recompute_day_load", "refresh_acwr",
]
