from datetime import UTC, datetime

from shop.books import BookRow
from shop.search import average_cents, escape_like, rank, rank_tier

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def book(book_id: int, title: str, author: str = "A. Writer") -> BookRow:
    return BookRow(book_id, "9780306406157", title, author, 1000, 1, NOW, NOW)


def test_escape_like_escapes_wildcards_and_backslash() -> None:
    assert escape_like("50%_off\\") == "50\\%\\_off\\\\"


def test_tiers() -> None:
    assert rank_tier(book(1, "Night Garden"), "night garden") == 0
    assert rank_tier(book(1, "Night Garden"), "night") == 1
    assert rank_tier(book(1, "The Night Garden"), "garden") == 2
    assert rank_tier(book(1, "Rivers", author="Nightingale"), "night") == 3
    assert rank_tier(book(1, "Rivers"), "night") == 4


def test_rank_orders_by_tier_then_title_then_id() -> None:
    books = [
        book(5, "Under the Night", author="B"),
        book(4, "Rivers", author="Nightly Press"),
        book(3, "Night Train"),
        book(2, "Night"),
        book(6, "Nightfall"),
        book(1, "Nightfall"),
        book(7, "Unrelated"),
    ]
    assert [b.id for b in rank(books, "NIGHT")] == [2, 3, 1, 6, 5, 4]


def test_average_rounds_half_up_and_is_none_when_empty() -> None:
    assert average_cents([]) is None
    assert average_cents([100, 101]) == 101
    assert average_cents([100, 100, 101]) == 100
