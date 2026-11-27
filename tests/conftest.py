"""Shared fixtures. API tests run against real Postgres 16 (LH-TST-2), in a schema per session
(LH-TST-3), each test inside an outer transaction that is rolled back."""

from __future__ import annotations

import os
import secrets
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, create_engine, text

from shop.app import create_app
from shop.config import Settings
from shop.db import Database, make_engine
from shop.migrate import apply_migrations

ADMIN_TOKEN = "test-admin-token"
MISSING_DB_MESSAGE = (
    "LEAKYHULL_TEST_DATABASE_URL is not set. API tests need a real Postgres 16 server; "
    "see README.md. Database tests never skip."
)


@pytest.fixture(scope="session")
def database_url() -> str:
    url = os.environ.get("LEAKYHULL_TEST_DATABASE_URL")
    if not url:
        pytest.fail(MISSING_DB_MESSAGE, pytrace=False)
    return url


@pytest.fixture(scope="session")
def schema(database_url: str) -> Iterator[str]:
    name = f"t_{secrets.token_hex(4)}"
    admin = create_engine(database_url)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{name}"'))
    try:
        yield name
    finally:
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{name}" CASCADE'))
        admin.dispose()


@pytest.fixture(scope="session")
def engine(database_url: str, schema: str) -> Iterator[Engine]:
    eng = make_engine(database_url, schema=schema)
    with eng.begin() as conn:
        apply_migrations(conn)
    yield eng
    eng.dispose()


@pytest.fixture
def conn(engine: Engine) -> Iterator[Connection]:
    with engine.connect() as connection:
        outer = connection.begin()
        try:
            yield connection
        finally:
            outer.rollback()


class SavepointDatabase(Database):
    """Runs each request in a savepoint of the test's outer transaction."""

    def __init__(self, connection: Connection) -> None:
        self.connection = connection

    @contextmanager
    def transaction(self) -> Iterator[Connection]:
        with self.connection.begin_nested():
            yield self.connection


@pytest.fixture
def settings() -> Settings:
    return Settings(admin_token=ADMIN_TOKEN, environment="test", release="test")


@pytest.fixture
def client(conn: Connection, settings: Settings) -> Iterator[TestClient]:
    app = create_app(settings, SavepointDatabase(conn))
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def admin() -> dict[str, str]:
    return {"X-Admin-Token": ADMIN_TOKEN}
