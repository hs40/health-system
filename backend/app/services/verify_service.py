"""校验相关应用服务（代码指纹，原 ``domain/verify/fingerprint.py``）。

从 ``domain/`` 移至 ``services/``，消除 ``domain`` 反向依赖 ``adapters`` 与 ``parsers``。
"""

from __future__ import annotations

import hashlib
import inspect


def code_fingerprint() -> dict[str, str]:
    """参与校验的三段逻辑的源码指纹（C=A）。"""
    from app.domain.garmin_standardize import standardize_day
    from app.domain.matching import match_activities
    from app.parsers.fit import _build_records

    targets = {
        "standardize": standardize_day,
        "build_records": _build_records,
        "match_activities": match_activities,
    }
    return {
        name: hashlib.sha256(inspect.getsource(fn).encode("utf-8")).hexdigest()[:16]
        for name, fn in targets.items()
    }
