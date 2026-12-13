"""Sports Science Specialized Engines (v1.1.0) — Phase 0 契约骨架（Phase 3 填充）。"""

from __future__ import annotations

from sse_specialized.contracts import (
    SPECIALIZED_SPEC_VERSION,
    CoreArbitrationGateError,
    SpecializedContext,
    SpecializedPluginProtocol,
)

__version__ = SPECIALIZED_SPEC_VERSION

__all__ = [
    "SPECIALIZED_SPEC_VERSION",
    "CoreArbitrationGateError",
    "SpecializedContext",
    "SpecializedPluginProtocol",
    "__version__",
]
