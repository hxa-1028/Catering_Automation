"""Configured identity boundary for the authenticated internal portal."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from catering_agent.config import Settings

_ENTRA_SCOPES = ("openid", "profile", "email", "User.Read")


class IdentityConfigurationError(RuntimeError):
    """The configured identity provider cannot safely be used."""


class IdentityAuthenticationError(RuntimeError):
    """An identity-provider response could not establish a session."""


@dataclass(frozen=True)
class AuthenticatedIdentity:
    """Minimum identity data needed for authorization and future audit events."""

    subject: str
    username: str
    display_name: str

    def to_session(self) -> dict[str, str]:
        return {
            "subject": self.subject,
            "username": self.username,
            "display_name": self.display_name,
        }

    @classmethod
    def from_session(cls, value: object) -> AuthenticatedIdentity | None:
        if not isinstance(value, Mapping):
            return None
        subject = value.get("subject")
        username = value.get("username")
        display_name = value.get("display_name")
        if not isinstance(subject, str) or not subject.strip():
            return None
        if not isinstance(username, str) or not username.strip():
            return None
        if not isinstance(display_name, str) or not display_name.strip():
            return None
        return cls(
            subject=subject,
            username=username.casefold(),
            display_name=display_name,
        )


@dataclass(frozen=True)
class SignInRequest:
    """Provider authorization URL and opaque state retained in the session."""

    authorization_url: str
    flow: dict[str, object]


class IdentityProvider(Protocol):
    """Identity-provider operations required by the internal web application."""

    def start_sign_in(self) -> SignInRequest: ...

    def complete_sign_in(
        self, flow: Mapping[str, object], response: Mapping[str, str]
    ) -> AuthenticatedIdentity: ...


class EntraIdentityProvider:
    """Microsoft Entra authorization-code flow implemented through MSAL."""

    def __init__(
        self,
        tenant_id: str,
        client_id: str,
        client_secret: str,
        redirect_uri: str,
    ) -> None:
        self._tenant_id = tenant_id
        self._client_id = client_id
        self._client_secret = client_secret
        self._redirect_uri = redirect_uri

    def start_sign_in(self) -> SignInRequest:
        application = self._application()
        flow = application.initiate_auth_code_flow(
            scopes=list(_ENTRA_SCOPES),
            redirect_uri=self._redirect_uri,
            response_mode="form_post",
        )
        authorization_url = flow.get("auth_uri")
        if not isinstance(authorization_url, str) or not authorization_url:
            raise IdentityAuthenticationError(
                "identity provider did not create a login URL"
            )
        return SignInRequest(authorization_url=authorization_url, flow=dict(flow))

    def complete_sign_in(
        self, flow: Mapping[str, object], response: Mapping[str, str]
    ) -> AuthenticatedIdentity:
        try:
            result = self._application().acquire_token_by_auth_code_flow(
                dict(flow), dict(response)
            )
        except ValueError as error:
            raise IdentityAuthenticationError(
                "identity callback state is invalid"
            ) from error
        claims = result.get("id_token_claims")
        if not isinstance(claims, Mapping):
            raise IdentityAuthenticationError(
                "identity provider did not return an ID token"
            )
        subject = claims.get("oid")
        username = claims.get("preferred_username")
        display_name = claims.get("name")
        if not isinstance(subject, str) or not subject:
            raise IdentityAuthenticationError(
                "identity provider did not return a subject"
            )
        if not isinstance(username, str) or not username:
            raise IdentityAuthenticationError(
                "identity provider did not return a username"
            )
        return AuthenticatedIdentity(
            subject=subject,
            username=username.casefold(),
            display_name=(
                display_name
                if isinstance(display_name, str) and display_name
                else username
            ),
        )

    def _application(self) -> Any:
        from msal import ConfidentialClientApplication  # type: ignore[import-untyped]

        return ConfidentialClientApplication(
            client_id=self._client_id,
            client_credential=self._client_secret,
            authority=f"https://login.microsoftonline.com/{self._tenant_id}",
        )


def create_identity_provider(settings: Settings) -> EntraIdentityProvider:
    """Construct the configured provider or fail closed before a login starts."""

    client_secret = settings.resolved_entra_client_secret()
    if client_secret is None or not settings.has_complete_identity_configuration():
        raise IdentityConfigurationError(
            "Microsoft Entra authentication is not configured"
        )
    return EntraIdentityProvider(
        tenant_id=str(settings.entra_tenant_id),
        client_id=str(settings.entra_client_id),
        client_secret=client_secret,
        redirect_uri=f"http://127.0.0.1:{settings.app_port}/auth/callback",
    )
