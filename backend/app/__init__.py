"""健康运动管理系统 · 后端应用包。"""

import os

_FALLBACK_VERSION = "5.0.10"


def resolve_version(raw: str | None = None) -> str:
    """优先读取 APP_VERSION 环境变量（去掉前导 v），未注入时回退默认版本。"""
    val = os.getenv("APP_VERSION") if raw is None else raw
    return (val or _FALLBACK_VERSION).strip().lstrip("v") or _FALLBACK_VERSION


__version__ = resolve_version()
