"""Authenticated-session routes and dependencies for the internal portal."""

from __future__ import annotations

import secrets
from collections.abc import Mapping, MutableMapping
from typing import Annotated, Any
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse, RedirectResponse, Response

from catering_agent.config import Settings
from catering_agent.integrations.identity import (
    AuthenticatedIdentity,
    IdentityAuthenticationError,
    IdentityProvider,
)

_AUTH_FLOW_SESSION_KEY = "entra_auth_flow"
_CSRF_SESSION_KEY = "csrf_token"
_IDENTITY_SESSION_KEY = "identity"


def require_authenticated_identity(request: Request) -> AuthenticatedIdentity:
    """Return the signed-in user identity or reject anonymous portal access."""

    identity = AuthenticatedIdentity.from_session(
        _session(request).get(_IDENTITY_SESSION_KEY)
    )
    if identity is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="authentication is required",
        )
    return identity


def require_reviewer(request: Request) -> AuthenticatedIdentity:
    """Authorize only configured reviewers for future approval actions."""

    identity = require_authenticated_identity(request)
    settings = _settings(request)
    if not settings.is_reviewer(identity.username):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="reviewer authorization is required",
        )
    return identity


def create_auth_router(identity_provider: IdentityProvider | None) -> APIRouter:
    """Create login/session routes with no proposal or business-data access."""

    router = APIRouter(prefix="/auth", tags=["authentication"])

    @router.get("/login")
    def login(request: Request) -> RedirectResponse:
        provider = _provider_or_unavailable(identity_provider)
        sign_in = provider.start_sign_in()
        _session(request)[_AUTH_FLOW_SESSION_KEY] = sign_in.flow
        return RedirectResponse(
            sign_in.authorization_url, status_code=status.HTTP_302_FOUND
        )

    @router.post("/callback")
    async def callback(request: Request) -> JSONResponse:
        provider = _provider_or_unavailable(identity_provider)
        session = _session(request)
        flow = session.pop(_AUTH_FLOW_SESSION_KEY, None)
        if not isinstance(flow, Mapping):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="login session is missing or expired",
            )
        try:
            if request.headers.get("content-type", "").split(";", 1)[0] != (
                "application/x-www-form-urlencoded"
            ):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="identity response is invalid",
                )
            identity = provider.complete_sign_in(
                flow, _authorization_response(await request.body())
            )
        except IdentityAuthenticationError as error:
            session.clear()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="sign-in could not be completed",
            ) from error
        session[_IDENTITY_SESSION_KEY] = identity.to_session()
        session[_CSRF_SESSION_KEY] = secrets.token_urlsafe(32)
        return JSONResponse({"status": "authenticated"})

    @router.get("/me")
    def current_identity(
        request: Request,
        identity: Annotated[
            AuthenticatedIdentity, Depends(require_authenticated_identity)
        ],
    ) -> dict[str, object]:
        return {
            "subject": identity.subject,
            "username": identity.username,
            "display_name": identity.display_name,
            "is_reviewer": _settings(request).is_reviewer(identity.username),
            "csrf_token": _csrf_token(request),
        }

    @router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
    def logout(
        request: Request,
        _: Annotated[AuthenticatedIdentity, Depends(require_authenticated_identity)],
        x_csrf_token: Annotated[str | None, Header()] = None,
    ) -> Response:
        if x_csrf_token is None or not secrets.compare_digest(
            x_csrf_token, _csrf_token(request)
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="CSRF token is invalid",
            )
        _session(request).clear()
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    return router


def _provider_or_unavailable(
    identity_provider: IdentityProvider | None,
) -> IdentityProvider:
    if identity_provider is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="authentication is not configured",
        )
    return identity_provider


def _settings(request: Request) -> Settings:
    settings = getattr(request.app.state, "settings", None)
    if not isinstance(settings, Settings):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="authentication is not configured",
        )
    return settings


def _session(request: Request) -> MutableMapping[str, Any]:
    session = request.scope.get("session")
    if not isinstance(session, MutableMapping):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="authentication is not configured",
        )
    return session


def _csrf_token(request: Request) -> str:
    token = _session(request).get(_CSRF_SESSION_KEY)
    if not isinstance(token, str) or not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="authentication is required",
        )
    return token


def _authorization_response(body: bytes) -> dict[str, str]:
    """Parse Entra's form POST without putting an authorization code in a URL."""

    try:
        values = parse_qs(body.decode("utf-8"), strict_parsing=True)
    except (UnicodeDecodeError, ValueError) as error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="identity response is invalid",
        ) from error
    if any(len(value) != 1 for value in values.values()):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="identity response is invalid",
        )
    return {key: value[0] for key, value in values.items()}
