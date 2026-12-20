"""FastAPI 应用入口。"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app import __version__
from app.api import (
    activities,
    coach,
    data,
    environment,
    exercises,
    messages,
    ops,
    plans,
    reports,
    strategy,
    v1_specialized,
)
from app.config import get_settings
from app.db.session import init_db
from app.errors import AppError
from app.logging_conf import setup_logging
from app.middleware.request_id import RequestIdMiddleware
from sse_specialized.contracts import (
    CORE_ENGINE_COMPAT,
    SPECIALIZED_SPEC_VERSION,
    CoreArbitrationGateError,
    GuardrailViolationError,
)

logger = logging.getLogger("hs.api")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    setup_logging()
    settings.ensure_dirs()
    init_db()
    logger.info(
        "启动完成 env=%s risk_rule_version=%s db=%s",
        settings.app_env,
        settings.risk_rule_version,
        settings.db_path,
    )
    yield
    logger.info("关闭")


app = FastAPI(
    title="健康运动管理系统 API",
    version=__version__,
    description="本地优先 · AI 教练 · 风险拦截（Plan v3）",
    lifespan=lifespan,
)

# 中间件是「后加的先包在外层」。RequestId 必须最外层：这样 CORS 预检、404、
# 以及其它中间件抛出的异常，其日志与响应头都带得上 request_id。
# CORS 外露 X-Request-ID，跨源时前端也能在 ApiError 里读到它。
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # 本地单用户；生产可由 Nginx 同源代理
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=[
        "X-Request-ID",
        "X-Specialized-Engine-Version",
        "X-Core-Engine-Compat",
        "X-Engine-Version",
        "X-Data-Tier",
    ],
)
app.add_middleware(RequestIdMiddleware)


@app.exception_handler(AppError)
async def _app_error_handler(_request: Request, exc: AppError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.http_status,
        content={"error": {"code": str(exc.code), "message": exc.message, "detail": exc.detail}},
    )


_SPEC_HEADERS = {
    "X-Specialized-Engine-Version": SPECIALIZED_SPEC_VERSION,
    "X-Core-Engine-Compat": CORE_ENGINE_COMPAT,
    "X-Engine-Version": CORE_ENGINE_COMPAT,
}


@app.exception_handler(GuardrailViolationError)
async def _guardrail_error_handler(
    _request: Request, exc: GuardrailViolationError
) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        headers=_SPEC_HEADERS,
        content={
            "guardrail_code": exc.guardrail_code,
            "severity": exc.severity,
            "message": exc.message,
            "safe_fallback": exc.safe_fallback,
        },
    )


@app.exception_handler(CoreArbitrationGateError)
async def _core_gate_error_handler(
    _request: Request, exc: CoreArbitrationGateError
) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        headers=_SPEC_HEADERS,
        content={
            "guardrail_code": "CORE-ARBITRATION-GATE",
            "severity": "HARD_BLOCK",
            "message": str(exc),
            "safe_fallback": {},
        },
    )


@app.exception_handler(RequestValidationError)
async def _request_validation_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    if request.url.path.startswith("/api/v1/specialized"):
        for err in exc.errors():
            raw_err = (err.get("ctx") or {}).get("error")
            if isinstance(raw_err, GuardrailViolationError):
                return JSONResponse(
                    status_code=422,
                    headers=_SPEC_HEADERS,
                    content={
                        "guardrail_code": raw_err.guardrail_code,
                        "severity": raw_err.severity,
                        "message": raw_err.message,
                        "safe_fallback": raw_err.safe_fallback,
                    },
                )
    spec_hdrs = _SPEC_HEADERS if request.url.path.startswith("/api/v1/specialized") else None
    return JSONResponse(
        status_code=422, headers=spec_hdrs, content={"detail": jsonable_encoder(exc.errors())}
    )


app.include_router(reports.router, prefix="/api")
app.include_router(plans.router, prefix="/api")
app.include_router(data.router, prefix="/api")
app.include_router(ops.router, prefix="/api")
app.include_router(environment.router, prefix="/api")
app.include_router(strategy.router, prefix="/api")
app.include_router(messages.router, prefix="/api")
app.include_router(activities.router, prefix="/api")
app.include_router(coach.router, prefix="/api")
app.include_router(exercises.router, prefix="/api")
app.include_router(v1_specialized.router, prefix="/api")
