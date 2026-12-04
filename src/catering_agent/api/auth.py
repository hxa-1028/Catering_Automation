"""Authenticated-session routes and dependencies for the internal portal."""

from __future__ import annotations

import secrets
from collections.abc import Mapping, MutableMapping
from time import monotonic
from typing import Annotated, Any
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import RedirectResponse, Response

from catering_agent.config import Settings
from catering_agent.integrations.identity import (
    AuthenticatedIdentity,
    IdentityAuthenticationError,
    IdentityProvider,
)

_CSRF_SESSION_KEY = "csrf_token"
_IDENTITY_SESSION_KEY = "identity"
_AUTH_FLOW_TTL_SECONDS = 600
_MAX_PENDING_AUTH_FLOWS = 100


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


def csrf_token(request: Request) -> str:
    """Return the current session token for a same-origin HTML form."""

    return _csrf_token(request)


def validate_csrf_token(request: Request, token: str | None) -> None:
    """Reject a state-changing request without its session-bound CSRF token."""

    if token is None or not secrets.compare_digest(token, _csrf_token(request)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="CSRF token is invalid",
        )


def create_auth_router(identity_provider: IdentityProvider | None) -> APIRouter:
    """Create login/session routes with no proposal or business-data access."""

    router = APIRouter(prefix="/auth", tags=["authentication"])
    # shortcut: process-local flow storage is for the single-container prototype;
    # replace it with a shared TTL store before running multiple app instances.
    pending_flows: dict[str, tuple[float, dict[str, object]]] = {}

    @router.get("/login")
    def login(request: Request) -> RedirectResponse:
        provider = _provider_or_unavailable(identity_provider)
        sign_in = provider.start_sign_in()
        _store_pending_flow(pending_flows, sign_in.flow)
        return RedirectResponse(
            sign_in.authorization_url, status_code=status.HTTP_302_FOUND
        )

    @router.post("/callback")
    async def callback(request: Request) -> RedirectResponse:
        provider = _provider_or_unavailable(identity_provider)
        try:
            if request.headers.get("content-type", "").split(";", 1)[0] != (
                "application/x-www-form-urlencoded"
            ):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="identity response is invalid",
                )
            response = _authorization_response(await request.body())
            flow = _take_pending_flow(pending_flows, response.get("state"))
            if flow is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="login session is missing or expired",
                )
            identity = provider.complete_sign_in(flow, response)
        except IdentityAuthenticationError as error:
            _session(request).clear()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="sign-in could not be completed",
            ) from error
        session = _session(request)
        session[_IDENTITY_SESSION_KEY] = identity.to_session()
        session[_CSRF_SESSION_KEY] = secrets.token_urlsafe(32)
        return RedirectResponse("/portal", status_code=status.HTTP_303_SEE_OTHER)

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
        validate_csrf_token(request, x_csrf_token)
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


def _store_pending_flow(
    pending_flows: dict[str, tuple[float, dict[str, object]]],
    flow: Mapping[str, object],
) -> None:
    state = flow.get("state")
    if not isinstance(state, str) or not state:
        raise IdentityAuthenticationError(
            "identity provider did not create login state"
        )
    now = monotonic()
    _prune_pending_flows(pending_flows, now)
    while len(pending_flows) >= _MAX_PENDING_AUTH_FLOWS:
        pending_flows.pop(next(iter(pending_flows)))
    pending_flows[state] = (now, dict(flow))


def _take_pending_flow(
    pending_flows: dict[str, tuple[float, dict[str, object]]], state: object
) -> dict[str, object] | None:
    if not isinstance(state, str) or not state:
        return None
    _prune_pending_flows(pending_flows, monotonic())
    entry = pending_flows.pop(state, None)
    return entry[1] if entry is not None else None


def _prune_pending_flows(
    pending_flows: dict[str, tuple[float, dict[str, object]]], now: float
) -> None:
    for state, (created_at, _) in tuple(pending_flows.items()):
        if now - created_at >= _AUTH_FLOW_TTL_SECONDS:
            pending_flows.pop(state)
