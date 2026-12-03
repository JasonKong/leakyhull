import re
import secrets
from collections.abc import Iterator

import pytest
from sqlalchemy import Connection, create_engine, func, select, text

from shop import isbn, migrate, pricing, seed
from shop.db import make_engine
from shop.tables import books

# The digest of seed 42. A change here is a deliberate change to the seed data.
SEED_42_DIGEST = "940b050df5169cc7af9749f01cd99f0b9df15fa4668b427ca6a137dcd698dc45"


def test_generation_is_deterministic() -> None:
    assert seed.generate(42) == seed.generate(42)
    assert seed.generate(42) != seed.generate(43)


def test_counts() -> None:
    data = seed.generate(42)
    assert {name: len(getattr(data, name)) for name in seed.COUNTS} == seed.COUNTS


def test_fixed_edge_rows() -> None:
    by_id = {book["id"]: book for book in seed.generate(42).books}
    orders = seed.generate(42).orders
    assert by_id[1]["stock"] == 0
    assert by_id[2]["deleted_at"] is not None
    assert sum(order["book_id"] == 2 for order in orders) == 3
    assert not by_id[3]["title"].isascii()
    assert "%" in by_id[4]["title"]
    assert "_" in by_id[4]["title"]
    assert by_id[5]["price_cents"] == 0
    assert by_id[6]["stock"] == 3
    assert all(book["deleted_at"] is None for book in by_id.values() if book["id"] != 2)


def test_rows_are_valid() -> None:
    data = seed.generate(42)
    isbns = [book["isbn"] for book in data.books]
    assert len(set(isbns)) == len(isbns)
    assert all(isbn.is_valid(code) for code in isbns)
    assert data.customers[0]["email"] == "customer-0001@example.test"
    for order in data.orders:
        line = {"price_cents": order["unit_price_cents"], "quantity": order["quantity"]}
        assert order["total_cents"] == pricing.total(line)
    assert all(adj["delta"] != 0 for adj in data.stock_adjustments)


@pytest.mark.parametrize("name", ["adjectives", "nouns", "given_names", "family_names"])
def test_word_lists_hold_one_capitalised_word_per_line(name: str) -> None:
    assert [word for word in seed._words(name) if not re.fullmatch(r"[A-Z][a-z]+", word)] == []


def test_load_and_digest(conn: Connection) -> None:
    seed.load(conn, seed.generate(42))
    assert seed.digest(conn) == SEED_42_DIGEST
    assert conn.execute(select(func.count()).select_from(books)).scalar_one() == 500


def test_load_refuses_a_non_empty_database(conn: Connection) -> None:
    seed.load(conn, seed.generate(1))
    with pytest.raises(RuntimeError, match="already holds data"):
        seed.load(conn, seed.generate(1))


@pytest.fixture
def seed_url(database_url: str) -> Iterator[str]:
    name = f"s_{secrets.token_hex(4)}"
    admin = create_engine(database_url)
    with admin.begin() as c:
        c.execute(text(f'CREATE SCHEMA "{name}"'))
    engine = make_engine(database_url, schema=name)
    with engine.begin() as c:
        migrate.apply_migrations(c)
    engine.dispose()
    separator = "&" if "?" in database_url else "?"
    yield f"{database_url}{separator}options=-csearch_path%3D{name}"
    with admin.begin() as c:
        c.execute(text(f'DROP SCHEMA "{name}" CASCADE'))
    admin.dispose()


def test_cli(
    seed_url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LEAKYHULL_DATABASE_URL", seed_url)
    monkeypatch.setenv("LEAKYHULL_ENVIRONMENT", "local")
    assert seed.main(["--seed", "42"]) == 0
    assert seed.main(["--check"]) == 0
    assert seed.main(["--seed", "42"]) == 1
    assert seed.main(["--seed", "42", "--reset"]) == 0
    assert seed.main(["--check"]) == 0
    out, err = capsys.readouterr()
    lines = out.splitlines()
    assert lines[0] == "seed 42: 500 books, 120 customers, 1500 orders, 300 stock_adjustments"
    assert lines[1] == SEED_42_DIGEST
    assert lines[3] == SEED_42_DIGEST
    assert "already holds data" in err


def test_cli_new_rows_get_fresh_ids(seed_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LEAKYHULL_DATABASE_URL", seed_url)
    assert seed.main(["--seed", "7"]) == 0
    engine = create_engine(seed_url)
    with engine.begin() as c:
        new_id = c.execute(
            text(
                "INSERT INTO books (isbn, title, author, price_cents) "
                "VALUES ('9780306406157', 't', 'a', 1) RETURNING id"
            )
        ).scalar_one()
    engine.dispose()
    assert new_id == 501


def test_cli_reset_is_local_only(
    seed_url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LEAKYHULL_DATABASE_URL", seed_url)
    monkeypatch.setenv("LEAKYHULL_ENVIRONMENT", "demo")
    assert seed.main(["--reset"]) == 2
    assert "refused" in capsys.readouterr().err


def test_cli_needs_a_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LEAKYHULL_DATABASE_URL", raising=False)
    assert seed.main([]) == 2
