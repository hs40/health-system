"""接入层：外部系统适配器（garmin / llm / weather / dingtalk）。"""

from app.adapters.garmin import GarminAdapter, GarminSyncResult

__all__ = ["GarminAdapter", "GarminSyncResult"]
