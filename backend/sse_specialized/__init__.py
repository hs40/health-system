"""Health System 专项运动训练纯算法包 (Specialized Sports Engine v1.1.0)。

零 IO、零 ``app.*`` 依赖，通过 ``sse_specialized.contracts.SpecializedContext``
与四大专项子模块（running / strength / hiit / mobility）对外提供确定性处方能力。
"""

from sse_specialized.contracts import (
    CORE_ENGINE_COMPAT,
    SPECIALIZED_SPEC_VERSION,
    CoreArbitrationGateError,
    GuardrailViolationError,
    SpecializedContext,
    SpecializedEngineError,
    SpecializedPluginProtocol,
)

__version__ = SPECIALIZED_SPEC_VERSION

__all__ = [
    "CORE_ENGINE_COMPAT",
    "SPECIALIZED_SPEC_VERSION",
    "CoreArbitrationGateError",
    "GuardrailViolationError",
    "SpecializedContext",
    "SpecializedEngineError",
    "SpecializedPluginProtocol",
]
