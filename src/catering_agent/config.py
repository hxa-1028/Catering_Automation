"""Application settings loaded from the environment or an optional .env file."""

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy import URL

from catering_agent.constants import APP_PORT, DB_NAME


class Settings(BaseSettings):
    """Application settings, including paths to container-managed secret files."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="CATERING_",
        extra="ignore",
    )

    app_env: Literal["development", "test", "production"] = "development"
    app_port: int = Field(default=APP_PORT, ge=1, le=65535)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    database_url: str | None = None
    database_host: str = "db"
    database_port: int = Field(default=5432, ge=1, le=65535)
    database_name: str = DB_NAME
    database_user: str = "catering"
    db_password_secret_file: Path = Path("/run/secrets/db_password")
    llm_api_key_secret_file: Path = Path("/run/secrets/llm_api_key")
    llm_provider: Literal["anthropic", "ollama", "openai"] = "anthropic"
    llm_model: str | None = None
    ollama_chat_url: str = "http://ollama:11434/api/chat"
    gotenberg_url: str = "http://docconv:3000"
    # Approved venue DOCX templates. The default is the sanitized sample set;
    # a client deployment must point this at its approved template location.
    template_directory: Path = Path("/app/data/samples/templates")
    docstore_directory: Path = Path("/data/docstore")
    identity_provider: Literal["entra"] = "entra"
    entra_tenant_id: UUID | None = None
    entra_client_id: UUID | None = None
    entra_client_secret_file: Path = Path("/run/secrets/entra_client_secret")
    auth_session_secret_file: Path = Path("/run/secrets/auth_session_secret")
    reviewer_allowlist: Annotated[tuple[str, ...], NoDecode] = ()

    @staticmethod
    def _read_secret_file(path: Path) -> str | None:
        """Read a non-empty file secret without exposing its value to callers."""

        try:
            value = path.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        return value or None

    def resolved_database_url(self) -> str | None:
        """Return an explicit development URL or construct one from the DB secret."""

        if self.database_url:
            return self.database_url

        password = self._read_secret_file(self.db_password_secret_file)
        if password is None:
            return None
        return URL.create(
            drivername="postgresql+psycopg",
            username=self.database_user,
            password=password,
            host=self.database_host,
            port=self.database_port,
            database=self.database_name,
        ).render_as_string(hide_password=False)

    def required_secrets_loaded(self) -> bool:
        """Check the Compose-managed secrets needed by app and worker services."""

        llm_secret_loaded = (
            self.llm_provider == "ollama"
            or self._read_secret_file(self.llm_api_key_secret_file) is not None
        )
        return (
            self._read_secret_file(self.db_password_secret_file) is not None
            and llm_secret_loaded
            and self._read_secret_file(self.entra_client_secret_file) is not None
            and self.has_complete_identity_configuration()
        )

    def resolved_llm_api_key(self) -> str | None:
        """Return the configured file secret without logging or persisting it."""

        return self._read_secret_file(self.llm_api_key_secret_file)

    @field_validator("reviewer_allowlist", mode="before")
    @classmethod
    def parse_reviewer_allowlist(cls, value: object) -> tuple[str, ...]:
        """Accept a comma-separated environment value without defaulting access."""

        if value is None or value == "":
            return ()
        if isinstance(value, str):
            allowlist = tuple(
                item.strip().casefold() for item in value.split(",") if item.strip()
            )
        elif isinstance(value, (list, tuple)) and all(
            isinstance(item, str) for item in value
        ):
            allowlist = tuple(item.strip().casefold() for item in value if item.strip())
        else:
            raise ValueError("reviewer allowlist must contain email addresses")
        if any(
            not (local and domain)
            for local, _, domain in (item.partition("@") for item in allowlist)
        ):
            raise ValueError("reviewer allowlist must contain email addresses")
        if len(set(allowlist)) != len(allowlist):
            raise ValueError("reviewer allowlist must not contain duplicates")
        return allowlist

    @field_validator("entra_tenant_id", "entra_client_id", mode="before")
    @classmethod
    def empty_entra_identifier_is_unconfigured(cls, value: object) -> object:
        """Allow the Compose template to omit Entra IDs while the app fails closed."""

        return None if value == "" else value

    def resolved_entra_client_secret(self) -> str | None:
        """Return the identity secret only to the Entra provider factory."""

        return self._read_secret_file(self.entra_client_secret_file)

    def resolved_auth_session_secret(self) -> str | None:
        """Return the session signing secret without persisting or logging it."""

        return self._read_secret_file(self.auth_session_secret_file)

    def is_reviewer(self, username: str) -> bool:
        """Check the configured allowlist without granting a default reviewer role."""

        return username.casefold() in self.reviewer_allowlist

    def has_complete_identity_configuration(self) -> bool:
        """Return whether the portal can create a secure configured session."""

        session_secret = self.resolved_auth_session_secret()
        return (
            self.entra_tenant_id is not None
            and self.entra_client_id is not None
            and bool(self.reviewer_allowlist)
            and session_secret is not None
            and len(session_secret) >= 32
        )


@lru_cache
def get_settings() -> Settings:
    """Return cached process settings after Pydantic validation."""

    return Settings()
