from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from catering_agent.api.auth import require_reviewer
from catering_agent.api.main import create_app
from catering_agent.config import Settings
from catering_agent.integrations.identity import (
    AuthenticatedIdentity,
    IdentityAuthenticationError,
    SignInRequest,
)


class FakeIdentityProvider:
    def start_sign_in(self) -> SignInRequest:
        return SignInRequest(
            authorization_url="https://identity.example.test/authorize",
            flow={"state": "expected-state"},
        )

    def complete_sign_in(
        self, flow: Mapping[str, object], response: Mapping[str, str]
    ) -> AuthenticatedIdentity:
        if flow.get("state") != response.get("state") or response.get("code") != "ok":
            raise IdentityAuthenticationError("invalid fake identity response")
        return AuthenticatedIdentity(
            subject="test-subject",
            username="reviewer@example.test",
            display_name="Test Reviewer",
        )


def test_login_callback_and_authenticated_identity(tmp_path: Path) -> None:
    client = TestClient(_app(tmp_path), follow_redirects=False)

    login = client.get("/auth/login")
    callback = client.post(
        "/auth/callback", data={"code": "ok", "state": "expected-state"}
    )
    identity = client.get("/auth/me")

    assert login.status_code == 302
    assert login.headers["location"] == "https://identity.example.test/authorize"
    assert callback.status_code == 303
    assert callback.headers["location"] == "/portal"
    assert "httponly" in callback.headers["set-cookie"]
    assert "samesite=lax" in callback.headers["set-cookie"]
    assert identity.status_code == 200
    assert identity.json()["username"] == "reviewer@example.test"
    assert identity.json()["is_reviewer"] is True
    assert identity.json()["csrf_token"]


def test_callback_uses_server_side_flow_when_entra_post_omits_session_cookie(
    tmp_path: Path,
) -> None:
    client = TestClient(_app(tmp_path), follow_redirects=False)

    client.get("/auth/login")
    client.cookies.clear()
    callback = client.post(
        "/auth/callback", data={"code": "ok", "state": "expected-state"}
    )

    assert callback.status_code == 303
    assert client.get("/auth/me").status_code == 200


def test_missing_or_invalid_session_cannot_access_identity(tmp_path: Path) -> None:
    client = TestClient(_app(tmp_path))

    assert client.get("/auth/me").status_code == 401
    client.cookies.set("catering_session", "not-a-signed-session")
    assert client.get("/auth/me").status_code == 401


def test_callback_rejects_missing_or_invalid_flow(tmp_path: Path) -> None:
    client = TestClient(_app(tmp_path), follow_redirects=False)

    assert (
        client.post(
            "/auth/callback", data={"code": "ok", "state": "expected-state"}
        ).status_code
        == 400
    )
    client.get("/auth/login")
    invalid_callback = client.post(
        "/auth/callback", data={"code": "wrong", "state": "expected-state"}
    )
    assert invalid_callback.status_code == 401
    assert client.get("/auth/me").status_code == 401


def test_callback_rejects_non_form_or_duplicated_values(tmp_path: Path) -> None:
    client = TestClient(_app(tmp_path), follow_redirects=False)

    client.get("/auth/login")
    assert client.post("/auth/callback", json={"code": "ok"}).status_code == 400
    client.get("/auth/login")
    response = client.post(
        "/auth/callback",
        content="code=ok&code=replayed&state=expected-state",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert response.status_code == 400


def test_reviewer_dependency_rejects_authenticated_non_reviewer(tmp_path: Path) -> None:
    app = _app(tmp_path, reviewer_allowlist=())
    _add_reviewer_check(app)
    client = TestClient(app, follow_redirects=False)

    client.get("/auth/login")
    client.post("/auth/callback", data={"code": "ok", "state": "expected-state"})

    assert client.get("/reviewer-check").status_code == 403


def test_logout_requires_csrf_and_clears_a_valid_session(tmp_path: Path) -> None:
    client = TestClient(_app(tmp_path), follow_redirects=False)
    client.get("/auth/login")
    client.post("/auth/callback", data={"code": "ok", "state": "expected-state"})
    csrf_token = client.get("/auth/me").json()["csrf_token"]

    assert client.post("/auth/logout").status_code == 403
    logout = client.post("/auth/logout", headers={"X-CSRF-Token": csrf_token})
    assert logout.status_code == 204
    assert client.get("/auth/me").status_code == 401


def test_unconfigured_authentication_fails_closed_but_health_is_available() -> None:
    client = TestClient(create_app(Settings(_env_file=None)))

    assert client.get("/healthz").status_code == 200
    assert client.get("/auth/login").status_code == 503


def _app(
    tmp_path: Path, reviewer_allowlist: tuple[str, ...] = ("reviewer@example.test",)
) -> FastAPI:
    session_secret = tmp_path / "auth_session_secret"
    session_secret.write_text("sanitized-session-signing-secret", encoding="utf-8")
    return create_app(
        Settings(
            _env_file=None,
            auth_session_secret_file=session_secret,
            reviewer_allowlist=reviewer_allowlist,
        ),
        identity_provider=FakeIdentityProvider(),
    )


def _add_reviewer_check(app: FastAPI) -> None:
    @app.get("/reviewer-check")
    def reviewer_check(
        _: Annotated[AuthenticatedIdentity, Depends(require_reviewer)],
    ) -> dict[str, str]:
        return {"status": "reviewer"}
