"""Garmin 原始快照本地读取仓储（REQ-DATA-001）。

从 ``adapters/garmin.py`` 拆出纯本地文件读取，避免 ``services/`` 为了读本地
raw JSON 而实例化网络适配器 ``GarminAdapter``。
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger("hs.storage.raw_store")


def read_raw_json(raw_root: Path, dataset: str, day: dt.date) -> Any | None:
    """读取 ``<raw_root>/<dataset>/<YYYY-MM-DD>.json``；不存在则返回 ``None``。"""
    p = raw_root / dataset / f"{day.isoformat()}.json"
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def load_raw_dataset(raw_root: Path, dataset: str) -> dict[str, Any]:
    """读 ``raw/<dataset>/<date>.json`` 全部 → ``{YYYY-MM-DD: payload}``。"""
    root = raw_root / dataset
    out: dict[str, Any] = {}
    if not root.exists():
        return out
    for p in sorted(root.glob("*.json")):
        try:
            out[p.stem] = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            logger.warning("跳过损坏文件 %s: %s", p, e)
    return out


def load_raw_weight_list(raw_root: Path) -> list[dict]:
    """``weight`` 数据集 → ``[{weight, timestampGMT}]``。"""
    root = raw_root / "weight"
    out: list[dict] = []
    if not root.exists():
        return out
    for p in sorted(root.glob("*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if d.get("weight") is not None and d.get("timestampGMT") is not None:
            out.append({"weight": d["weight"], "timestampGMT": d["timestampGMT"]})
    return out
