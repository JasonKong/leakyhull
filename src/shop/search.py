"""Book search: a SQL prefilter, then ranking in Python."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from sqlalchemy import Connection, func, or_, select

from shop.books import BookRow, to_book
from shop.tables import books

EXTRA_FILTERS = {"author"}


def escape_like(term: str) -> str:
    """Escape ``LIKE`` wildcards so a search for ``50%`` matches the literal text."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def search_books(
    conn: Connection,
    query: str,
    *,
    in_stock: bool = False,
    extra: Mapping[str, str] | None = None,
) -> list[BookRow]:
    """Live books whose title or author contains ``query``, case-insensitively.

    ``extra`` holds optional exact-match filters; only ``author`` is supported.
    """
    pattern = f"%{escape_like(query)}%"
    statement = select(books).where(
        books.c.deleted_at.is_(None),
        or_(
            books.c.title.ilike(pattern, escape="\\"),
            books.c.author.ilike(pattern, escape="\\"),
        ),
    )
    if in_stock:
        statement = statement.where(books.c.stock > 0)
    for key, value in (extra or {}).items():
        if key not in EXTRA_FILTERS:
            raise ValueError(f"unsupported filter {key!r}")
        statement = statement.where(func.lower(books.c[key]) == value.lower())
    return [to_book(row) for row in conn.execute(statement)]


def rank_tier(book: BookRow, query: str) -> int:
    """0 exact title, 1 title prefix, 2 title contains, 3 author contains, 4 no match."""
    q = query.casefold()
    title = book.title.casefold()
    if title == q:
        return 0
    if title.startswith(q):
        return 1
    if q in title:
        return 2
    if q in book.author.casefold():
        return 3
    return 4


def rank(rows: Iterable[BookRow], query: str) -> list[BookRow]:
    """Order matches by tier, then title, then id; drop rows that do not match at all."""
    tiered = [(rank_tier(book, query), book) for book in rows]
    matched = [(tier, book) for tier, book in tiered if tier < 4]
    matched.sort(key=lambda item: (item[0], item[1].title.casefold(), item[1].id))
    return [book for _, book in matched]


def average_cents(prices: list[int]) -> int | None:
    """Mean price rounded half-up to a whole cent, or ``None`` when nothing matched."""
    if not prices:
        return None
    return (2 * sum(prices) + len(prices)) // (2 * len(prices))
