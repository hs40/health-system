"""算法口径版本标记（负荷 / ACWR / 质量分级 / 周月聚合）。"""

from __future__ import annotations

# 负荷 2.0.0（有氧逐秒 TRIMP -> HRSS + 力量 IWVL v3），ACWR 2.0.0（42d/7d EWMA 单轨）
LOAD_VERSION = "2.0.0"
ACWR_VERSION = "2.0.0"
QUALITY_VERSION = "1.0.0"
AGGREGATION_VERSION = "1.0.0"


def algo_versions() -> dict[str, str]:
    return {
        "load": LOAD_VERSION,
        "acwr": ACWR_VERSION,
        "quality": QUALITY_VERSION,
        "aggregation": AGGREGATION_VERSION,
    }
