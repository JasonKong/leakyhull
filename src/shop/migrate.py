"""Apply the SQL files in ``migrations/`` in order: ``python -m shop.migrate``."""

from __future__ import annotations

import sys
from pathlib import Path

from sqlalchemy import Connection, text

from shop.config import load_settings
from shop.db import make_engine

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"


def apply_migrations(conn: Connection, directory: Path = MIGRATIONS_DIR) -> list[str]:
    """Apply pending migrations on ``conn`` and return the versions applied."""
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
    )
    applied = set(conn.execute(text("SELECT version FROM schema_migrations")).scalars())
    done: list[str] = []
    for path in sorted(directory.glob("*.sql")):
        if path.stem in applied:
            continue
        # A migration file holds several statements, which only the driver's simple query
        # path accepts; it runs on the same connection and inside the same transaction.
        driver = conn.connection.driver_connection
        if driver is None:  # pragma: no cover - a pooled connection always has one
            raise RuntimeError("no driver connection")
        driver.execute(path.read_text(encoding="utf-8"))
        conn.execute(text("INSERT INTO schema_migrations (version) VALUES (:v)"), {"v": path.stem})
        done.append(path.stem)
    return done


def main() -> int:
    settings = load_settings()
    if not settings.database_url:
        print("LEAKYHULL_DATABASE_URL is not set", file=sys.stderr)
        return 2
    engine = make_engine(settings.database_url)
    with engine.begin() as conn:
        done = apply_migrations(conn)
    engine.dispose()
    print(f"applied {len(done)} migration(s): {', '.join(done) or 'none pending'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
