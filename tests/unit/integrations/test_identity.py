from __future__ import annotations

import pytest

from catering_agent.integrations.identity import (
    EntraIdentityProvider,
    IdentityAuthenticationError,
)


class FakeMsalApplication:
    def __init__(self) -> None:
        self.scopes: list[str] | None = None
        self.redirect_uri: str | None = None
        self.response_mode: str | None = None

    def initiate_auth_code_flow(self, **kwargs: object) -> dict[str, object]:
        self.scopes = kwargs["scopes"]
        self.redirect_uri = kwargs["redirect_uri"]
        self.response_mode = kwargs["response_mode"]
        return {"auth_uri": "https://identity.example.test/authorize", "state": "s"}

    def acquire_token_by_auth_code_flow(
        self, _: dict[str, object], __: dict[str, str]
    ) -> dict[str, object]:
        return {
            "id_token_claims": {
                "oid": "subject-1",
                "preferred_username": "Reviewer@Example.Test",
                "name": "Test Reviewer",
            }
        }


def test_entra_provider_uses_form_post_and_normalizes_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = EntraIdentityProvider(
        tenant_id="tenant",
        client_id="client",
        client_secret="sanitized-secret",
        redirect_uri="http://127.0.0.1:8080/auth/callback",
    )
    application = FakeMsalApplication()
    monkeypatch.setattr(provider, "_application", lambda: application)

    sign_in = provider.start_sign_in()
    identity = provider.complete_sign_in(sign_in.flow, {"code": "ok", "state": "s"})

    assert application.response_mode == "form_post"
    assert application.redirect_uri == "http://127.0.0.1:8080/auth/callback"
    assert application.scopes == ["openid", "profile", "email", "User.Read"]
    assert identity.username == "reviewer@example.test"


def test_entra_provider_rejects_missing_identity_claims(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = EntraIdentityProvider("tenant", "client", "sanitized-secret", "callback")
    application = FakeMsalApplication()
    monkeypatch.setattr(provider, "_application", lambda: application)

    def no_claims(_: dict[str, object], __: dict[str, str]) -> dict[str, object]:
        return {}

    monkeypatch.setattr(application, "acquire_token_by_auth_code_flow", no_claims)
    with pytest.raises(IdentityAuthenticationError, match="ID token"):
        provider.complete_sign_in({}, {"code": "ok"})
