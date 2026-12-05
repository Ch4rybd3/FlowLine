"""FastAPI application factory."""

from __future__ import annotations

import hashlib
import logging
import os
from collections.abc import Awaitable, Callable
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from flowline import __version__
from flowline.api.context import ApiContext
from flowline.api.ratelimit import RateLimiter
from flowline.api.routes import router
from flowline.core.errors import (
    ConflictError,
    ErrorCategory,
    FlowLineError,
    InvalidInputError,
    NotFoundError,
    StorageError,
)
from flowline.transport.base import TransportError

log = logging.getLogger("flowline.api")

API_PREFIX = "/api/v1"
UI_PREFIX = "/ui"

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}
API_CSP = "default-src 'none'; frame-ancestors 'none'"
UI_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'self'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'"
)


def _error(status: int, category: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status, content={"error": {"category": category, "message": message}}
    )


def create_app(ctx: ApiContext | None = None) -> FastAPI:
    if ctx is None:
        ctx = build_context()
    app = FastAPI(
        title="FlowLine API",
        version=__version__,
        openapi_url=f"{API_PREFIX}/openapi.json",
        docs_url=None,
        redoc_url=None,
    )
    app.state.ctx = ctx
    limiter = RateLimiter(ctx.config.security.api.rate_limit_per_minute)

    @app.middleware("http")
    async def rate_limit_and_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path.startswith(API_PREFIX):
            auth = request.headers.get("authorization")
            client = request.client.host if request.client else "unknown"
            key = "t:" + hashlib.sha256(auth.encode()).hexdigest()[:24] if auth else f"ip:{client}"
            if not limiter.allow(key):
                response: Response = _error(429, "rate_limited", "too many requests")
            else:
                response = await call_next(request)
        else:
            response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        csp = UI_CSP if request.url.path.startswith(UI_PREFIX) else API_CSP
        response.headers.setdefault("Content-Security-Policy", csp)
        return response

    @app.exception_handler(FlowLineError)
    async def flowline_error(_: Request, exc: FlowLineError) -> JSONResponse:
        if isinstance(exc, NotFoundError):
            return _error(404, "not_found", str(exc))
        if isinstance(exc, ConflictError):
            return _error(409, "conflict", str(exc))
        if isinstance(exc, InvalidInputError):
            return _error(422, exc.category.value, str(exc))
        if isinstance(exc, TransportError):
            log.error("queue error: %s", exc)
            return _error(503, "queue_unavailable", "queue unavailable, retry later")
        if isinstance(exc, StorageError):
            log.error("storage error: %s", exc)
            return _error(500, ErrorCategory.STORAGE_ERROR.value, "storage error")
        log.error("internal error: %s", exc)
        return _error(500, exc.category.value, "internal error")

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, exc: HTTPException) -> JSONResponse:
        response = _error(exc.status_code, "http", str(exc.detail))
        for name, value in (exc.headers or {}).items():
            response.headers[name] = value
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Never echo submitted values back (they could contain sensitive data).
        problems = [
            ".".join(str(p) for p in err.get("loc", ())) + ": " + str(err.get("msg", ""))
            for err in exc.errors()
        ]
        return _error(422, ErrorCategory.INVALID_INPUT.value, "; ".join(problems)[:2000])

    if ctx.config.security.api.cors_allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=ctx.config.security.api.cors_allowed_origins,
            allow_methods=["GET", "POST"],
            allow_headers=["Authorization", "Content-Type"],
        )

    app.include_router(router)
    if ctx.frontend_dir is not None and ctx.frontend_dir.is_dir():
        app.mount(UI_PREFIX, StaticFiles(directory=ctx.frontend_dir, html=True), name="ui")
    return app


def build_context() -> ApiContext:
    """Production context from the environment."""
    from flowline.core.config import load_config
    from flowline.core.logging import configure_logging
    from flowline.core.settings import load_settings
    from flowline.database.session import make_engine, make_session_factory
    from flowline.storage.local import LocalStorage
    from flowline.transport.valkey import ValkeyTransport

    settings = load_settings()
    config = load_config(settings.config_dir)
    settings = settings.with_config(config)
    configure_logging(config.pipeline.log_level, config.pipeline.log_format.value)
    engine = make_engine(settings.database.url())
    frontend = Path(os.environ.get("FLOWLINE_FRONTEND_DIR", "frontend"))
    return ApiContext(
        config=config,
        engine=engine,
        sessions=make_session_factory(engine),
        storage=LocalStorage(settings.store_root),
        incoming_dir=settings.incoming_dir,
        transport=ValkeyTransport.from_settings(settings.queue),
        frontend_dir=frontend,
    )


def app_factory() -> FastAPI:
    """Entry point for uvicorn (``--factory``)."""
    return create_app()


def openapi_schema() -> dict[str, object]:
    """OpenAPI document of the API (no database, queue or storage needed).

    Uses the configuration of the repository checkout (development tool).
    """
    import tempfile

    from flowline.core.config import load_config
    from flowline.database.session import make_engine, make_session_factory
    from flowline.storage.local import LocalStorage

    config_dir = Path(__file__).resolve().parents[3] / "config"
    with tempfile.TemporaryDirectory() as tmp:
        engine = make_engine("sqlite://")
        ctx = ApiContext(
            config=load_config(config_dir),
            engine=engine,
            sessions=make_session_factory(engine),
            storage=LocalStorage(Path(tmp)),
            incoming_dir=Path(tmp),
            transport=None,
        )
        return create_app(ctx).openapi()
