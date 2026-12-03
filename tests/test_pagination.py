import pytest

from shop.pagination import page_bounds, page_of, slice_page

ITEMS = list(range(1, 46))  # 45 items: two full pages of 20 and one of 5


def test_page_bounds_are_end_exclusive() -> None:
    assert page_bounds(1, 20) == (0, 20)
    assert page_bounds(3, 20) == (40, 60)


@pytest.mark.parametrize(("page", "page_size"), [(0, 20), (1, 0), (-1, 5)])
def test_page_bounds_reject_non_positive_values(page: int, page_size: int) -> None:
    with pytest.raises(ValueError, match="at least 1"):
        page_bounds(page, page_size)


def test_full_pages_hold_page_size_items() -> None:
    first = slice_page(ITEMS, 1, 20)
    second = slice_page(ITEMS, 2, 20)
    assert first.items == list(range(1, 21))
    assert second.items == list(range(21, 41))
    assert (first.has_next, second.has_next) == (True, True)


def test_last_page_includes_the_last_item() -> None:
    last = slice_page(ITEMS, 3, 20)
    assert last.items == [41, 42, 43, 44, 45]
    assert last.has_next is False
    assert last.total == 45


def test_exact_fit_has_no_next_page() -> None:
    page = slice_page(ITEMS[:40], 2, 20)
    assert len(page.items) == 20
    assert page.has_next is False


def test_page_past_the_end_is_empty_not_an_error() -> None:
    page = slice_page(ITEMS, 9, 20)
    assert page.items == []
    assert page.has_next is False


def test_every_item_appears_exactly_once_across_pages() -> None:
    seen = [item for n in range(1, 6) for item in slice_page(ITEMS, n, 10).items]
    assert seen == ITEMS


def test_page_of_wraps_database_pages() -> None:
    page = page_of(["a", "b"], page=2, page_size=2, total=5)
    assert (page.items, page.page, page.page_size, page.total, page.has_next) == (
        ["a", "b"],
        2,
        2,
        5,
        True,
    )
