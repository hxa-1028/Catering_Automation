"""Source-storage and identity integration boundaries."""

from catering_agent.integrations.identity import (
    AuthenticatedIdentity,
    EntraIdentityProvider,
    IdentityAuthenticationError,
    IdentityConfigurationError,
    IdentityProvider,
    SignInRequest,
    create_identity_provider,
)

__all__ = [
    "AuthenticatedIdentity",
    "EntraIdentityProvider",
    "IdentityAuthenticationError",
    "IdentityConfigurationError",
    "IdentityProvider",
    "SignInRequest",
    "create_identity_provider",
]
