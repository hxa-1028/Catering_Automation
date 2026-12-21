"""Disposable PostgreSQL + pgvector for integration tests (AGENTS.md section 18).

One container per test session, from the same pinned image as docker-compose.
Each test gets its own freshly migrated database, so tests cannot leak state
into each other. Nothing here touches the Compose stack, its volumes, or any
real data. Tests are skipped when Docker is not running.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from catering_agent.catalog.resolution import clear_snapshot_cache
from catering_agent.db.engine import dispose_engines

ROOT = Path(__file__).parents[2]
# Keep in step with the db service image in docker/docker-compose.yml.
POSTGRES_IMAGE = (
    "pgvector/pgvector:0.8.7-pg16-bookworm@sha256:"
    "a97d77306ff47cc1d8add4d000cec2207da2e110746318df3137ce53c337ca30"
)


def _docker_is_available() -> bool:
    try:
        import docker

        docker.from_env().ping()
    except Exception:
        return False
    return True


@pytest.fixture(scope="session")
def postgres_server_url() -> Iterator[str]:
    if not _docker_is_available():
        pytest.skip("Docker is not running; integration tests need PostgreSQL")
    from testcontainers.community.postgres import PostgresContainer

    with PostgresContainer(
        POSTGRES_IMAGE,
        username="catering",
        password=secrets.token_urlsafe(24),
        dbname="catering",
        driver="psycopg",
    ) as container:
        yield container.get_connection_url()


@pytest.fixture
def database_url(postgres_server_url: str) -> Iterator[str]:
    """A new, migrated database that exists only for one test."""

    name = f"test_{secrets.token_hex(6)}"
    admin = create_engine(postgres_server_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    url = make_url(postgres_server_url).set(database=name)
    rendered = url.render_as_string(hide_password=False)
    _upgrade_to_head(rendered)
    clear_snapshot_cache()
    try:
        yield rendered
    finally:
        dispose_engines()
        clear_snapshot_cache()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


def _upgrade_to_head(database_url: str) -> None:
    previous = os.environ.get("CATERING_DATABASE_URL")
    os.environ["CATERING_DATABASE_URL"] = database_url
    try:
        command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    finally:
        if previous is None:
            os.environ.pop("CATERING_DATABASE_URL", None)
        else:
            os.environ["CATERING_DATABASE_URL"] = previous
