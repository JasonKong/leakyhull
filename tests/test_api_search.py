from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection

from shop import search

MakeBook = Callable[..., dict[str, object]]


@pytest.fixture
def shelf(make_book: MakeBook) -> None:
    make_book(title="Night Garden", author="R. Vale", price_cents=1200, stock=3)
    make_book(title="The Night Train", author="L. Moss", price_cents=900, stock=0)
    make_book(title="Gardens of Stone", author="K. Night", price_cents=1500, stock=2)
    make_book(title="50% Off_Season", author="P. Ward", price_cents=700, stock=1)
    make_book(title="500 Offseason Recipes", author="P. Ward", price_cents=800, stock=1)


def titles(body: dict[str, object]) -> list[str]:
    items = body["items"]
    assert isinstance(items, list)
    return [item["title"] for item in items]


@pytest.mark.usefixtures("shelf")
def test_search_is_case_insensitive(client: TestClient) -> None:
    body = client.get("/books/search", params={"q": "NIGHT"}).json()
    assert titles(body) == ["Night Garden", "The Night Train", "Gardens of Stone"]


@pytest.mark.usefixtures("shelf")
def test_search_matches_authors(client: TestClient) -> None:
    assert titles(client.get("/books/search", params={"q": "moss"}).json()) == ["The Night Train"]


@pytest.mark.usefixtures("shelf")
def test_wildcards_are_literal(client: TestClient) -> None:
    assert titles(client.get("/books/search", params={"q": "50%"}).json()) == ["50% Off_Season"]
    assert titles(client.get("/books/search", params={"q": "f_s"}).json()) == ["50% Off_Season"]


@pytest.mark.usefixtures("shelf")
def test_in_stock_filter(client: TestClient) -> None:
    body = client.get("/books/search", params={"q": "night", "in_stock": "true"}).json()
    assert titles(body) == ["Night Garden", "Gardens of Stone"]


@pytest.mark.usefixtures("shelf")
def test_stats(client: TestClient) -> None:
    body = client.get("/books/search", params={"q": "night", "stats": "true"}).json()
    assert (body["count"], body["avg_price_cents"]) == (3, 1200)
    none = client.get("/books/search", params={"q": "zzzz-no-match", "stats": "true"}).json()
    assert (none["items"], none["count"], none["avg_price_cents"]) == ([], 0, None)


@pytest.mark.usefixtures("shelf")
def test_no_stats_keys_unless_asked(client: TestClient) -> None:
    body = client.get("/books/search", params={"q": "night"}).json()
    assert "count" not in body
    assert "avg_price_cents" not in body


@pytest.mark.usefixtures("shelf")
def test_search_paginates_ranked_results(client: TestClient) -> None:
    first = client.get("/books/search", params={"q": "night", "page_size": 2}).json()
    second = client.get("/books/search", params={"q": "night", "page_size": 2, "page": 2}).json()
    assert titles(first) == ["Night Garden", "The Night Train"]
    assert (first["has_next"], first["total"]) == (True, 3)
    assert titles(second) == ["Gardens of Stone"]
    assert second["has_next"] is False


def test_search_skips_deleted_books(
    client: TestClient, admin: dict[str, str], make_book: MakeBook
) -> None:
    book = make_book(title="Hidden Night")
    client.delete(f"/books/{book['id']}", headers=admin)
    assert titles(client.get("/books/search", params={"q": "hidden"}).json()) == []


def test_query_length_is_validated(client: TestClient) -> None:
    assert client.get("/books/search", params={"q": ""}).status_code == 422
    assert client.get("/books/search", params={"q": "x" * 101}).status_code == 422


@pytest.mark.usefixtures("shelf")
def test_extra_author_filter(conn: Connection) -> None:
    found = search.search_books(conn, "season", extra={"author": "p. ward"})
    assert sorted(b.title for b in found) == ["50% Off_Season", "500 Offseason Recipes"]
    assert search.search_books(conn, "season", extra={"author": "nobody"}) == []
    with pytest.raises(ValueError, match="unsupported filter"):
        search.search_books(conn, "season", extra={"isbn": "1"})
