"""核心引擎 (`sse`) → 专项插件 (`sse_specialized`) 单向挂载契约与异常定义。"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any, Protocol

SPECIALIZED_SPEC_VERSION = "1.1.0"
CORE_ENGINE_COMPAT = "3.1.0"


class SpecializedEngineError(ValueError):
    """专项引擎基础校验错误。"""


class CoreArbitrationGateError(SpecializedEngineError):
    """核心引擎 P0–P3 门禁阻断异常（禁止绕过核心仲裁直接下发高强专项课表）。"""


class GuardrailViolationError(SpecializedEngineError):
    """专项安全硬护栏阻断异常（可结构化映射至 HTTP 409/422）。"""

    def __init__(
        self,
        guardrail_code: str,
        message: str,
        *,
        severity: str = "HARD_BLOCK",
        safe_fallback: dict[str, Any] | str | None = None,
    ) -> None:
        super().__init__(f"{guardrail_code}: {message}")
        self.guardrail_code = guardrail_code
        self.severity = severity
        self.message = message
        if isinstance(safe_fallback, str):
            self.safe_fallback: dict[str, Any] = {"recommendation": safe_fallback}
        else:
            self.safe_fallback = safe_fallback or {}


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

    def is_p1_rest(self) -> bool:
        """统一判定当前核心仲裁是否处于 P1/REST 熔断态。"""
        host_prio = str(self.metadata.get("host_priority") or "").strip().upper()
        sse_prio = str(self.metadata.get("sse_priority") or "").strip().upper()
        return (
            self.volume_multiplier <= 0.0
            or (self.intensity_cap or "").strip().upper() == "REST"
            or host_prio in ("P1", "REST")
            or sse_prio in ("P1", "REST")
        )


class SpecializedPluginProtocol(Protocol):
    """专项模块（running / strength / hiit / mobility）统一只读协议。"""

    module_name: str

    def generate(self, ctx: SpecializedContext, payload: dict[str, Any]) -> dict[str, Any]:
        """基于核心仲裁上下文生成确定性专项处方。"""
        ...


__all__ = [
    "CORE_ENGINE_COMPAT",
    "SPECIALIZED_SPEC_VERSION",
    "CoreArbitrationGateError",
    "GuardrailViolationError",
    "SpecializedContext",
    "SpecializedEngineError",
    "SpecializedPluginProtocol",
]
