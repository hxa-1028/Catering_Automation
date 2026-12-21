"""One shared database connection pool per process.

Creating an engine opens a connection pool; disposing it closes every connection.
Doing that around each query (as earlier phases did) reconnects to PostgreSQL on
every request. Instead, each process keeps one engine per database URL and reuses
its pooled connections across requests and users. Sessions stay short-lived and
per-operation, so transactions are unaffected.
"""

from __future__ import annotations

from threading import Lock

from sqlalchemy import Engine, create_engine

_CONNECT_TIMEOUT_SECONDS = 3
_engines: dict[str, Engine] = {}
_lock = Lock()


def get_engine(database_url: str) -> Engine:
    """Return the process-wide engine for a database URL, creating it once."""

    with _lock:
        engine = _engines.get(database_url)
        if engine is None:
            # pool_pre_ping replaces connections the database closed (for
            # example after a PostgreSQL restart) instead of failing a request.
            engine = create_engine(
                database_url,
                pool_pre_ping=True,
                connect_args=_connect_args(database_url),
            )
            _engines[database_url] = engine
        return engine


def _connect_args(database_url: str) -> dict[str, object]:
    # A short connect timeout keeps an unreachable database from hanging a
    # request or a readiness probe until the operating-system TCP timeout.
    if database_url.startswith("postgresql"):
        return {"connect_timeout": _CONNECT_TIMEOUT_SECONDS}
    return {}


def dispose_engines() -> None:
    """Close every pooled connection (process shutdown and tests)."""

    with _lock:
        engines = tuple(_engines.values())
        _engines.clear()
    for engine in engines:
        engine.dispose()
