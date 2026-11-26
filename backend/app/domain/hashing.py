"""统一规范化 JSON SHA-256 哈希工具（纯计算，无 IO）。

跨模块共享同一套序列化口径（键排序、紧凑分隔符、保留非 ASCII 中文、兼容 date/datetime），
避免 adapters / storage / domain.verify 各自维护副本导致漂移。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from typing import Any


def _jsonable(value: Any) -> Any:
    """把 datetime / date 转成可 JSON 序列化的稳定字符串。"""
    if isinstance(value, dt.datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def canonical_sha256(payload: Any) -> str:
    """对象规范化 JSON（键排序、紧凑分隔符、不转义中文）→ SHA-256 hex。"""
    blob = json.dumps(
        _jsonable(payload), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()
