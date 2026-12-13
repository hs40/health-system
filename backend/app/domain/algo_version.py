"""算法口径版本标记（负荷 / ACWR / 质量分级 / 周月聚合）。"""

from __future__ import annotations

from app.domain.rule_registry import RISK_RULE_VERSION

# 负荷 3.0.0（双轨：有氧 TRIMP/HRSS/rTSS + 力量 Volume Load/8模式），ACWR 3.0.0（7:28 + 42:7）
LOAD_VERSION = "3.0.0"
ACWR_VERSION = "3.0.0"
QUALITY_VERSION = "1.0.0"
AGGREGATION_VERSION = "1.0.0"


def algo_versions() -> dict[str, str]:
    return {
        "load": LOAD_VERSION,
        "acwr": ACWR_VERSION,
        "risk": RISK_RULE_VERSION,
        "quality": QUALITY_VERSION,
        "aggregation": AGGREGATION_VERSION,
    }
