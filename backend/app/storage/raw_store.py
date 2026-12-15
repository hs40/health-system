"""Garmin 原始快照本地只读读取仓储。"""

from __future__ import annotations

import datetime as dt
import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger("hs.storage.raw_store")


def read_raw_json(raw_root: Path, dataset: str, day: dt.date) -> Any | None:
    """读取 ``<raw_root>/<dataset>/<YYYY-MM-DD>.json``；不存在或损坏返回 ``None``。"""
    p = raw_root / dataset / f"{day.isoformat()}.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as e:
        logger.warning("读取损坏或不可读原文件 %s 失败（返回 None）: %s", p, e)
        return None


def load_raw_dataset(raw_root: Path, dataset: str) -> dict[str, Any]:
    """读 ``raw/<dataset>/<date>.json`` 全部 → ``{YYYY-MM-DD: payload}``。"""
    root = raw_root / dataset
    if not root.exists():
        return {}
    out: dict[str, Any] = {}
    for p in sorted(root.glob("*.json")):
        try:
            out[p.stem] = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            logger.warning("跳过损坏文件 %s: %s", p, e)
    return out


def load_raw_weight_list(raw_root: Path) -> list[dict]:
    """``weight`` 数据集 → ``[{weight, timestampGMT}]``。"""
    return [
        {"weight": d["weight"], "timestampGMT": d["timestampGMT"]}
        for d in load_raw_dataset(raw_root, "weight").values()
        if isinstance(d, dict) and d.get("weight") is not None and d.get("timestampGMT") is not None
    ]
