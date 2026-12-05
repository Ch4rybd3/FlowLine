"""FastAPI application skeleton.

Phase 0 only exposes the liveness endpoint, so that the deployment can be
validated. Authentication, readiness (database/queue checks) and all business
endpoints arrive in Phase 1 (see docs/api/index.md).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response

from flowline import __version__

API_PREFIX = "/api/v1"

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    "Cache-Control": "no-store",
}


def create_app() -> FastAPI:
    app = FastAPI(
        title="FlowLine API",
        version=__version__,
        openapi_url=f"{API_PREFIX}/openapi.json",
        docs_url=None,
        redoc_url=None,
    )

    @app.middleware("http")
    async def security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    @app.get(f"{API_PREFIX}/health", tags=["system"], summary="Liveness probe")
    def health() -> dict[str, str]:
        """Process is alive. Does not check dependencies (that is readiness, Phase 1)."""
        return {"status": "ok", "version": __version__}

    return app


app = create_app()
