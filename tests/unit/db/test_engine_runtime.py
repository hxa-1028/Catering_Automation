from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from catering_agent.config import Settings
from catering_agent.db import runtime
from catering_agent.db.engine import dispose_engines, get_engine


@pytest.fixture(autouse=True)
def _fresh_engines() -> Iterator[None]:
    dispose_engines()
    yield
    dispose_engines()


def _unreachable_url(tmp_path: Path) -> str:
    # SQLite cannot create a file inside a directory that does not exist, so
    # connecting fails immediately, like an unreachable database.
    return f"sqlite:///{(tmp_path / 'missing' / 'catering.db').as_posix()}"


def test_one_engine_is_shared_per_database_url() -> None:
    first = get_engine("sqlite://")

    assert get_engine("sqlite://") is first
    assert get_engine("sqlite:///:memory:") is not first


def test_dispose_engines_forgets_cached_engines() -> None:
    first = get_engine("sqlite://")

    dispose_engines()

    assert get_engine("sqlite://") is not first


def test_readiness_fails_fast_without_retrying(tmp_path: Path) -> None:
    settings = Settings(database_url=_unreachable_url(tmp_path))

    assert runtime.database_is_ready(settings) is False


def test_readiness_is_false_when_no_database_is_configured(tmp_path: Path) -> None:
    settings = Settings(db_password_secret_file=tmp_path / "absent")

    assert runtime.database_is_ready(settings) is False
    assert runtime.wait_for_database(settings) is False


def test_startup_wait_succeeds_when_the_database_answers() -> None:
    assert runtime.wait_for_database(Settings(database_url="sqlite://")) is True


def test_startup_wait_gives_up_after_its_bounded_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime, "_STARTUP_RETRY_SECONDS", 0)

    settings = Settings(database_url=_unreachable_url(tmp_path))

    assert runtime.wait_for_database(settings) is False
