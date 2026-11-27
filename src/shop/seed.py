"""Deterministic seed data: ``python -m shop.seed --seed 42 [--reset]`` and ``--check``.

Randomness comes only from ``random.Random(seed)``; titles and authors are built from the word
lists in ``seed_data/``; timestamps are a fixed epoch plus seeded offsets; ids are explicit. The
same seed therefore gives the same rows, and the same digest, on every machine.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from importlib import resources
from typing import Any

from sqlalchemy import Connection, func, insert, select, text

from shop import inventory, isbn, pricing
from shop.config import load_settings
from shop.db import make_engine
from shop.tables import books, customers, orders, stock_adjustments

EPOCH = datetime(2026, 1, 1, tzinfo=UTC)
COUNTS = {"books": 500, "customers": 120, "orders": 1500, "stock_adjustments": 300}
TABLES = (books, customers, orders, stock_adjustments)
DELETED_BOOK = 2


def _words(name: str) -> list[str]:
    text_ = resources.files("shop.seed_data").joinpath(f"{name}.txt").read_text(encoding="utf-8")
    return [line.strip() for line in text_.splitlines() if line.strip()]


@dataclass
class SeedData:
    books: list[dict[str, Any]] = field(default_factory=list)
    customers: list[dict[str, Any]] = field(default_factory=list)
    orders: list[dict[str, Any]] = field(default_factory=list)
    stock_adjustments: list[dict[str, Any]] = field(default_factory=list)


def _title(rng: random.Random, adjectives: list[str], nouns: list[str]) -> str:
    adjective, noun, other = rng.choice(adjectives), rng.choice(nouns), rng.choice(nouns)
    pattern = rng.randrange(5)
    if pattern == 0:
        return f"The {adjective} {noun}"
    if pattern == 1:
        return f"{noun} of {other}s"
    if pattern == 2:
        article = "An" if noun[0] in "AEIOU" else "A"
        return f"{article} {noun} in {adjective} {other}"
    if pattern == 3:
        return f"{adjective} {noun}"
    return f"The {noun} and the {other}"


def generate(seed: int) -> SeedData:
    """Build every row in memory, without touching a database."""
    rng = random.Random(seed)  # noqa: S311 - reproducible test data, not security
    adjectives, nouns = _words("adjectives"), _words("nouns")
    given, family = _words("given_names"), _words("family_names")
    data = SeedData()

    used_isbns: set[str] = set()
    for book_id in range(1, COUNTS["books"] + 1):
        while True:
            first_twelve = f"978{rng.randrange(10**9):09d}"
            code = f"{first_twelve}{isbn.check_digit(first_twelve)}"
            if code not in used_isbns:
                used_isbns.add(code)
                break
        created = EPOCH + timedelta(minutes=book_id * 7 + rng.randrange(7))
        data.books.append(
            {
                "id": book_id,
                "isbn": code,
                "title": _title(rng, adjectives, nouns),
                "author": f"{rng.choice(given)} {rng.choice(family)}",
                "price_cents": rng.randrange(499, 4999),
                "stock": rng.randrange(0, 41),
                "created_at": created,
                "updated_at": created,
                "deleted_at": None,
            }
        )

    # Fixed edge rows (design 06, section 4).
    edge = {book["id"]: book for book in data.books[:6]}
    edge[1]["stock"] = 0
    edge[2]["deleted_at"] = edge[2]["created_at"] + timedelta(days=30)
    edge[3]["title"] = "Café Mémoire: Straße der Lichter"
    edge[4]["title"] = "100% Cotton_Pages"
    edge[5]["price_cents"] = 0
    edge[6]["stock"] = 3

    for customer_id in range(1, COUNTS["customers"] + 1):
        data.customers.append(
            {
                "id": customer_id,
                "email": f"customer-{customer_id:04d}@example.test",
                "created_at": EPOCH + timedelta(hours=customer_id),
            }
        )

    live_books = [book for book in data.books if book["id"] != DELETED_BOOK]
    for order_id in range(1, COUNTS["orders"] + 1):
        # The deleted book keeps exactly three historical orders.
        book = edge[DELETED_BOOK] if order_id in (11, 222, 1333) else rng.choice(live_books)
        quantity = rng.choice((1, 1, 1, 2, 2, 3, 4, 5, 10, 12))
        created = book["created_at"] + timedelta(hours=rng.randrange(1, 24 * 200))
        cancelled = rng.random() < 0.1
        data.orders.append(
            {
                "id": order_id,
                "book_id": book["id"],
                "customer_id": rng.randrange(1, COUNTS["customers"] + 1),
                "quantity": quantity,
                "unit_price_cents": book["price_cents"],
                "total_cents": pricing.total(
                    {"price_cents": book["price_cents"], "quantity": quantity}
                ),
                "status": "cancelled" if cancelled else "placed",
                "created_at": created,
                "updated_at": created + timedelta(hours=2) if cancelled else created,
            }
        )

    for adjustment_id in range(1, COUNTS["stock_adjustments"] + 1):
        book = rng.choice(live_books)
        reason = rng.choice(inventory.REASONS)
        quantity = (
            rng.choice((-3, -2, -1, 1, 2, 3)) if reason == "correction" else rng.randrange(1, 13)
        )
        data.stock_adjustments.append(
            {
                "id": adjustment_id,
                "book_id": book["id"],
                "reason": reason,
                "delta": inventory.signed_delta(reason, quantity),
                "stock_after": rng.randrange(0, 41),
                "note": None if rng.random() < 0.7 else f"{reason} batch {adjustment_id}",
                "created_at": book["created_at"] + timedelta(hours=rng.randrange(1, 24 * 200)),
            }
        )
    return data


def load(conn: Connection, data: SeedData) -> None:
    """Insert ``data`` into empty tables and move each identity past the highest id."""
    for table in TABLES:
        if conn.execute(select(table.c.id).limit(1)).first() is not None:
            raise RuntimeError("the database already holds data; use --reset to start over")
    for table in TABLES:
        conn.execute(insert(table), getattr(data, table.name))
        sequence = conn.execute(
            text("SELECT pg_get_serial_sequence(:table, 'id')"), {"table": table.name}
        ).scalar_one()
        top = conn.execute(select(func.max(table.c.id))).scalar_one()
        conn.execute(text("SELECT setval(:sequence, :top)"), {"sequence": sequence, "top": top})


def reset(conn: Connection) -> None:
    conn.execute(text("TRUNCATE stock_adjustments, orders, customers, books RESTART IDENTITY"))


def _canonical(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    return value


def digest(conn: Connection) -> str:
    """SHA-256 of every row, by table and id, as canonical JSON lines."""
    sha = hashlib.sha256()
    for table in TABLES:
        for row in conn.execute(select(table).order_by(table.c.id)):
            record = {key: _canonical(value) for key, value in row._mapping.items()}
            line = json.dumps({"table": table.name, **record}, sort_keys=True, ensure_ascii=False)
            sha.update(line.encode("utf-8") + b"\n")
    return sha.hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m shop.seed", description=__doc__)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--reset", action="store_true", help="truncate first (local only)")
    parser.add_argument("--check", action="store_true", help="print the digest; load nothing")
    args = parser.parse_args(argv)

    settings = load_settings()
    if not settings.database_url:
        print("LEAKYHULL_DATABASE_URL is not set", file=sys.stderr)
        return 2
    if args.reset and settings.environment != "local":
        print("--reset is refused unless LEAKYHULL_ENVIRONMENT=local", file=sys.stderr)
        return 2
    engine = make_engine(settings.database_url)
    try:
        with engine.begin() as conn:
            if args.check:
                print(digest(conn))
                return 0
            if args.reset:
                reset(conn)
            load(conn, generate(args.seed))
            print(f"seed {args.seed}: " + ", ".join(f"{n} {k}" for k, n in COUNTS.items()))
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
