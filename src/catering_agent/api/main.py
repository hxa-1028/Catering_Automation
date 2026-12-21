"""FastAPI application entry point: health, readiness, auth, and the portal."""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from time import perf_counter
from uuid import uuid4

import structlog
from fastapi import FastAPI, Request, Response, status
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

from catering_agent.api.auth import create_auth_router
from catering_agent.api.portal import create_portal_router
from catering_agent.config import Settings, get_settings
from catering_agent.constants import APP_NAME
from catering_agent.db.engine import dispose_engines
from catering_agent.db.runtime import wait_for_database
from catering_agent.integrations.identity import (
    IdentityConfigurationError,
    IdentityProvider,
    create_identity_provider,
)
from catering_agent.logging import configure_logging, get_logger
from catering_agent.runtime import RuntimeReadiness

_log = get_logger("api")
_QUIET_PATHS = frozenset({"/healthz", "/readyz"})


def create_app(
    settings: Settings | None = None,
    runtime_readiness: RuntimeReadiness | None = None,
    identity_provider: IdentityProvider | None = None,
) -> FastAPI:
    """Create the application with liveness and dependency readiness endpoints."""

    active_settings = settings or get_settings()
    configure_logging(active_settings.log_level)
    active_runtime_readiness = runtime_readiness or RuntimeReadiness(active_settings)
    active_identity_provider = identity_provider
    if active_identity_provider is None:
        try:
            active_identity_provider = create_identity_provider(active_settings)
        except IdentityConfigurationError:
            active_identity_provider = None

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if active_settings.resolved_database_url() is not None:
            connected = await run_in_threadpool(wait_for_database, active_settings)
            _log.info("startup_database_check", connected=connected)
        yield
        dispose_engines()

    app = FastAPI(
        title=APP_NAME,
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.settings = active_settings

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        # Every log line written while handling this request (including in
        # worker threads) carries the same request_id.
        request_id = uuid4().hex
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        started = perf_counter()
        try:
            response = await call_next(request)
        except Exception as error:
            _log.error(
                "request_failed",
                method=request.method,
                path=request.url.path,
                error_type=type(error).__name__,
                duration_ms=round((perf_counter() - started) * 1000),
            )
            raise
        response.headers["X-Request-ID"] = request_id
        log = _log.debug if request.url.path in _QUIET_PATHS else _log.info
        log(
            "request_completed",
            method=request.method,
            path=request.url.path,
            status_code=response.status_code,
            duration_ms=round((perf_counter() - started) * 1000),
        )
        return response

    session_secret = active_settings.resolved_auth_session_secret()
    if session_secret is not None and len(session_secret) >= 32:
        app.add_middleware(
            SessionMiddleware,
            secret_key=session_secret,
            session_cookie="catering_session",
            same_site="lax",
            https_only=False,
            max_age=None,
        )

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        """Report that the application process is alive."""

        return {"status": "ok"}

    @app.get("/readyz")
    def readyz() -> JSONResponse:
        """Report whether every runtime dependency required for proposals is ready."""

        readiness = active_runtime_readiness.check()
        if readiness.ready:
            return JSONResponse(
                status_code=status.HTTP_200_OK, content={"status": "ready"}
            )

        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "not_ready",
                "failed_checks": list(readiness.failed_checks),
            },
        )

    app.include_router(create_auth_router(active_identity_provider))
    app.include_router(create_portal_router())

    return app


app = create_app()
