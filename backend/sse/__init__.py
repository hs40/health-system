"""Sports Science Engine (SSE) v3.1.0 — 独立纯计算运动科学内核（零 IO / 零宿主依赖）。"""

from __future__ import annotations

from sse import (
    acwr,
    arbitration,
    baseline,
    environment,
    load,
    metabolic,
    nutrition,
    periodization,
    readiness,
    schemas,
)
from sse.version import CORE_SPEC_VERSION, SPECIALIZED_PLUGIN_COMPAT, __version__

__all__ = [
    "CORE_SPEC_VERSION",
    "SPECIALIZED_PLUGIN_COMPAT",
    "__version__",
    "acwr",
    "arbitration",
    "baseline",
    "environment",
    "load",
    "metabolic",
    "nutrition",
    "periodization",
    "readiness",
    "schemas",
]
