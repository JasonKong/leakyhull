"""Book search: a SQL prefilter, then ranking in Python."""

from __future__ import annotations

from collections.abc import Iterable

from shop.books import BookRow


def escape_like(term: str) -> str:
    """Escape ``LIKE`` wildcards so a search for ``50%`` matches the literal text."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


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


def rank(books: Iterable[BookRow], query: str) -> list[BookRow]:
    """Order matches by tier, then title, then id; drop rows that do not match at all."""
    tiered = [(rank_tier(book, query), book) for book in books]
    matched = [(tier, book) for tier, book in tiered if tier < 4]
    matched.sort(key=lambda item: (item[0], item[1].title.casefold(), item[1].id))
    return [book for _, book in matched]


def average_cents(prices: list[int]) -> int | None:
    """Mean price rounded half-up to a whole cent, or ``None`` when nothing matched."""
    if not prices:
        return None
    return (2 * sum(prices) + len(prices)) // (2 * len(prices))
