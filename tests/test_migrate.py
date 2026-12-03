import os
import secrets
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from shop import migrate
from shop.db import make_engine

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
def fresh_schema(database_url: str) -> Iterator[str]:
    name = f"m_{secrets.token_hex(4)}"
    admin = create_engine(database_url)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{name}"'))
    yield name
    with admin.begin() as conn:
        conn.execute(text(f'DROP SCHEMA "{name}" CASCADE'))
    admin.dispose()


def test_apply_migrations_is_idempotent(database_url: str, fresh_schema: str) -> None:
    engine = make_engine(database_url, schema=fresh_schema)
    with engine.begin() as conn:
        assert migrate.apply_migrations(conn) == ["0001_init"]
        assert migrate.apply_migrations(conn) == []
        tables = set(
            conn.execute(
                text("SELECT table_name FROM information_schema.tables WHERE table_schema = :s"),
                {"s": fresh_schema},
            ).scalars()
        )
    engine.dispose()
    assert tables == {"books", "customers", "orders", "stock_adjustments", "schema_migrations"}


def test_main_applies_pending_migrations(
    database_url: str,
    fresh_schema: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    separator = "&" if "?" in database_url else "?"
    url = f"{database_url}{separator}options=-csearch_path%3D{fresh_schema}"
    monkeypatch.setenv("LEAKYHULL_DATABASE_URL", url)
    assert migrate.main() == 0
    assert migrate.main() == 0
    assert capsys.readouterr().out.splitlines() == [
        "applied 1 migration(s): 0001_init",
        "applied 0 migration(s): none pending",
    ]


def test_main_needs_a_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LEAKYHULL_DATABASE_URL", raising=False)
    assert migrate.main() == 2


def test_database_tests_error_without_a_test_database() -> None:
    env = {k: v for k, v in os.environ.items() if k != "LEAKYHULL_TEST_DATABASE_URL"}
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--no-cov",
            "-p",
            "no:cacheprovider",
            "tests/test_migrate.py::test_apply_migrations_is_idempotent",
        ],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "LEAKYHULL_TEST_DATABASE_URL is not set" in result.stdout
    assert "1 error" in result.stdout
    assert "skipped" not in result.stdout
