"""核心引擎静态词库只读加载器（``importlib.resources`` 内存缓存，受 TestSsePurity 白名单保护）。"""

from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from importlib.resources import files
from typing import Any


@lru_cache(maxsize=8)
def load_catalog(name: str) -> dict[str, Any]:
    """按文件名读取 ``sse/catalogs/`` 静态只读 JSON 词库。"""
    fname = name if name.endswith(".json") else f"{name}.json"
    text = files("sse").joinpath("catalogs", fname).read_text(encoding="utf-8")
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError(f"词库 {name} 根节点必须是 JSON 对象")
    return data


def verify_catalog_sha256(name: str) -> bool:
    """校验静态词库内置 sha256 与规范内容摘要一致。"""
    data = load_catalog(name)
    expected = data.get("sha256")
    payload_key = "exercises" if "exercises" in data else "rows"
    body = json.dumps(
        data[payload_key], ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    actual = hashlib.sha256(body.encode("utf-8")).hexdigest()
    return bool(expected and expected == actual)


__all__ = ["load_catalog", "verify_catalog_sha256"]
