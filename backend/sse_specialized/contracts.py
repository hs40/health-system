"""核心引擎 (`sse`) → 专项插件 (`sse_specialized`) 单向挂载契约与异常定义。"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any, Protocol

SPECIALIZED_SPEC_VERSION = "1.1.0"


class SpecializedEngineError(ValueError):
    """专项引擎基础校验错误。"""


class CoreArbitrationGateError(SpecializedEngineError):
    """核心引擎 P0–P3 门禁阻断异常（禁止绕过核心仲裁直接下发高强专项课表）。"""


@dataclass(frozen=True, slots=True)
class SpecializedContext:
    """核心引擎向专项引擎注入的只读裁决上下文（零隐式状态、显式传参）。"""

    as_of_date: dt.date
    volume_multiplier: float = 1.0
    pace_power_multiplier: float = 1.0
    intensity_cap: str | None = None
    force_indoor_cardio: bool = False
    allow_stretching: bool = True
    blocked_modalities: tuple[str, ...] = ()
    arbitration_notes: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)


class SpecializedPluginProtocol(Protocol):
    """专项模块（running / strength / hiit_cardio / mobility）统一只读协议。"""

    module_name: str

    def generate(self, ctx: SpecializedContext, payload: dict[str, Any]) -> dict[str, Any]:
        """基于核心仲裁上下文生成确定性专项处方。"""
        ...


__all__ = [
    "SPECIALIZED_SPEC_VERSION",
    "CoreArbitrationGateError",
    "SpecializedContext",
    "SpecializedEngineError",
    "SpecializedPluginProtocol",
]
