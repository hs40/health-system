"""算法口径版本（G-16，v4.0 全量口径演进标记）。"""

from __future__ import annotations

# 口径版本：负荷 / ACWR / 质量分级 / 周月聚合
# load v3（2026-12-06 v4.0）：
# 有氧切换为逐秒 TRIMP -> HRSS (60min @ LTHR=100)，力量切换为 IWVL v3 + 17肌群硬组数
# acwr 1.2.0（2026-12-06 v4.0）：ACWR 输入（combined = HRSS + 标准化 IWVL）全历史重算升级
LOAD_VERSION = "2.0.0"
ACWR_VERSION = "2.0.0"
QUALITY_VERSION = "1.0.0"
AGGREGATION_VERSION = "1.0.0"


def algo_versions() -> dict[str, str]:
    """当前生效的四项口径版本，供报告 payload / 接口 / 审计统一取用。"""
    return {
        "load": LOAD_VERSION,
        "acwr": ACWR_VERSION,
        "quality": QUALITY_VERSION,
        "aggregation": AGGREGATION_VERSION,
    }
