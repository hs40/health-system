"""策略版本号递增与状态流转纯逻辑（``<prefix>-<major>.<minor>.<patch>``）。"""

from __future__ import annotations

import re

from app.schemas.enums import StrategyStatus

_VERSION_RE = re.compile(r"^(?P<prefix>[a-z]+)-(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)$")


def parse_version(version_number: str) -> tuple[str, int, int, int] | None:
    """解析版本号；格式非法返回 ``None``。"""
    m = _VERSION_RE.match(version_number.strip())
    if not m:
        return None
    return (
        m.group("prefix"),
        int(m.group("major")),
        int(m.group("minor")),
        int(m.group("patch")),
    )


def next_version_number(prefix: str, existing: list[str]) -> str:
    """在既有版本号集合上递增 patch 位；空集返回 ``<prefix>-1.0.0``。"""
    parsed = [p[1:] for v in existing if (p := parse_version(v)) is not None]
    if not parsed:
        return f"{prefix}-1.0.0"
    major, minor, patch = max(parsed)
    return f"{prefix}-{major}.{minor}.{patch + 1}"


def is_active(status: StrategyStatus) -> bool:
    return status == StrategyStatus.ACTIVE


def can_participate_in_decision(status: StrategyStatus) -> bool:
    """仅 ``active`` 版本允许参与训练决策。"""
    return status == StrategyStatus.ACTIVE


def is_immutable_status(status: StrategyStatus) -> bool:
    """正式版本（非 candidate）不可改不可删。"""
    return status != StrategyStatus.CANDIDATE
