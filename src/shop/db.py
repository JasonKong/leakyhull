"""Database access: a SQLAlchemy Core engine over psycopg 3, one transaction per request."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Connection, Engine, create_engine


def make_engine(url: str, *, schema: str | None = None) -> Engine:
    """Create the engine. ``schema`` sets the search path, which tests use for isolation."""
    connect_args = {"options": f"-csearch_path={schema}"} if schema else {}
    return create_engine(
        url, pool_size=5, max_overflow=0, pool_pre_ping=True, connect_args=connect_args
    )


class Database:
    """Hands out connections inside a transaction that commits on success."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    @contextmanager
    def transaction(self) -> Iterator[Connection]:
        with self.engine.begin() as conn:
            yield conn
