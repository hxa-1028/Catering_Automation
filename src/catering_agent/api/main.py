"""Minimal FastAPI application entry point for the Phase 1 scaffold."""

from fastapi import FastAPI, status
from fastapi.responses import JSONResponse
from starlette.middleware.sessions import SessionMiddleware

from catering_agent.api.auth import create_auth_router
from catering_agent.api.portal import create_portal_router
from catering_agent.config import Settings, get_settings
from catering_agent.constants import APP_NAME
from catering_agent.integrations.identity import (
    IdentityConfigurationError,
    IdentityProvider,
    create_identity_provider,
)
from catering_agent.logging import configure_logging
from catering_agent.runtime import RuntimeReadiness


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

    app = FastAPI(title=APP_NAME, version="0.1.0", docs_url=None, redoc_url=None)
    app.state.settings = active_settings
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
