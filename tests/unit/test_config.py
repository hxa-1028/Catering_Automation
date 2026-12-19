from pathlib import Path

import pytest

from catering_agent.config import Settings


def test_settings_have_safe_development_defaults() -> None:
    settings = Settings(_env_file=None)

    assert settings.app_env == "development"
    assert settings.app_port == 8080
    assert settings.log_level == "INFO"


def test_settings_accept_configured_port() -> None:
    settings = Settings(_env_file=None, app_port=9000)

    assert settings.app_port == 9000


def test_blank_entra_configuration_is_unconfigured_not_a_startup_error() -> None:
    settings = Settings(_env_file=None, entra_tenant_id="", entra_client_id="")

    assert settings.entra_tenant_id is None
    assert settings.entra_client_id is None
    assert settings.has_complete_identity_configuration() is False


def test_reviewer_allowlist_rejects_duplicate_or_invalid_entries() -> None:
    with pytest.raises(ValueError, match="duplicates"):
        Settings(
            _env_file=None,
            reviewer_allowlist="reviewer@example.test, REVIEWER@example.test",
        )
    with pytest.raises(ValueError, match="email"):
        Settings(_env_file=None, reviewer_allowlist="not-an-email")
    with pytest.raises(ValueError, match="email"):
        Settings(_env_file=None, reviewer_allowlist="reviewer@")


def test_settings_build_database_url_from_file_secret(tmp_path: Path) -> None:
    secret_directory = tmp_path / "secrets"
    secret_directory.mkdir()
    database_secret = secret_directory / "db_password"
    llm_secret = secret_directory / "llm_api_key"
    entra_secret = secret_directory / "entra_client_secret"
    session_secret = secret_directory / "auth_session_secret"
    database_secret.write_text("sanitized-test-password\\n")
    llm_secret.write_text("sanitized-test-key\\n")
    entra_secret.write_text("sanitized-entra-secret\\n")
    session_secret.write_text("sanitized-session-secret-at-least-thirty-two-characters")
    settings = Settings(
        _env_file=None,
        db_password_secret_file=database_secret,
        llm_api_key_secret_file=llm_secret,
        entra_client_secret_file=entra_secret,
        auth_session_secret_file=session_secret,
        entra_tenant_id="00000000-0000-0000-0000-000000000001",
        entra_client_id="00000000-0000-0000-0000-000000000002",
        reviewer_allowlist="Reviewer@Example.Test, second@example.test",
    )

    assert settings.resolved_database_url() is not None
    assert "@db:5432/catering" in settings.resolved_database_url()
    assert settings.required_secrets_loaded() is True
    assert settings.is_reviewer("reviewer@example.test") is True
    assert settings.is_reviewer("missing@example.test") is False


def test_local_ollama_does_not_require_an_llm_api_key(tmp_path: Path) -> None:
    secret_directory = tmp_path / "secrets"
    secret_directory.mkdir()
    database_secret = secret_directory / "db_password"
    entra_secret = secret_directory / "entra_client_secret"
    session_secret = secret_directory / "auth_session_secret"
    database_secret.write_text("sanitized-test-password", encoding="utf-8")
    entra_secret.write_text("sanitized-entra-secret", encoding="utf-8")
    session_secret.write_text("sanitized-session-secret-at-least-thirty-two-characters")
    settings = Settings(
        _env_file=None,
        llm_provider="ollama",
        db_password_secret_file=database_secret,
        llm_api_key_secret_file=secret_directory / "missing_llm_api_key",
        entra_client_secret_file=entra_secret,
        auth_session_secret_file=session_secret,
        entra_tenant_id="00000000-0000-0000-0000-000000000001",
        entra_client_id="00000000-0000-0000-0000-000000000002",
        reviewer_allowlist="reviewer@example.test",
    )

    assert settings.required_secrets_loaded() is True
