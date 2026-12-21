"""Database readiness checks for the container runtime."""

from __future__ import annotations

from collections.abc import Callable

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from tenacity import (
    RetryError,
    Retrying,
    retry_if_exception_type,
    stop_after_delay,
    wait_exponential,
)

from catering_agent.config import Settings
from catering_agent.db.engine import get_engine

# AGENTS.md section 12: retry only the first connection, bounded to 30 s total.
_STARTUP_RETRY_SECONDS = 30


def _migration_heads() -> set[str]:
    """Return the revision heads declared by this application's migration scripts."""

    return set(ScriptDirectory.from_config(Config("alembic.ini")).get_heads())


def database_is_ready(settings: Settings) -> bool:
    """Answer immediately whether schema, pgvector, and an active catalog exist.

    Readiness probes are asked repeatedly by Docker with a short timeout, so this
    makes one attempt and never waits on retries; patient retrying belongs to
    startup (see ``wait_for_database``).
    """

    database_url = settings.resolved_database_url()
    if database_url is None:
        return False
    try:
        with get_engine(database_url).connect() as connection:
            current_revisions: set[str] = set(
                connection.execute(text("SELECT version_num FROM alembic_version"))
                .scalars()
                .all()
            )
            vector_installed = bool(
                connection.execute(
                    text(
                        "SELECT EXISTS (SELECT 1 FROM pg_extension "
                        "WHERE extname = 'vector')"
                    )
                ).scalar_one()
            )
            active_catalog = bool(
                connection.execute(
                    text(
                        "SELECT EXISTS (SELECT 1 FROM catalog_versions WHERE is_active)"
                    )
                ).scalar_one()
            )
    except SQLAlchemyError:
        return False
    return (
        current_revisions == _migration_heads() and vector_installed and active_catalog
    )


def wait_for_database(settings: Settings) -> bool:
    """At startup, retry the first connection with bounded exponential backoff.

    Returns False instead of raising, so the app still starts and reports
    not-ready through ``/readyz`` rather than crash-looping.
    """

    database_url = settings.resolved_database_url()
    if database_url is None:
        return False
    engine = get_engine(database_url)
    try:
        for attempt in Retrying(
            retry=retry_if_exception_type(SQLAlchemyError),
            stop=stop_after_delay(_STARTUP_RETRY_SECONDS),
            wait=wait_exponential(multiplier=0.25, max=5),
        ):
            with attempt, engine.connect() as connection:
                connection.execute(text("SELECT 1"))
    except RetryError:
        return False
    return True


DatabaseReadinessProbe = Callable[[Settings], bool]
