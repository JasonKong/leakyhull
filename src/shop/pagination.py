"""Page arithmetic shared by every list endpoint."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Page[T]:
    items: list[T]
    page: int
    page_size: int
    total: int
    has_next: bool


def page_bounds(page: int, page_size: int) -> tuple[int, int]:
    """Return ``(start, end)`` offsets for a 1-based page; ``end`` is exclusive."""
    if page < 1 or page_size < 1:
        raise ValueError("page and page_size must be at least 1")
    start = (page - 1) * page_size
    return start, start + page_size


def page_of[T](items: list[T], *, page: int, page_size: int, total: int) -> Page[T]:
    """Wrap one page of ``items`` taken from a result of ``total`` rows."""
    start, _ = page_bounds(page, page_size)
    positions = range(start + 1, start + len(items) + 1)
    has_next = total > 0 and positions[-1] < total
    return Page(items=items, page=page, page_size=page_size, total=total, has_next=has_next)


def slice_page[T](items: Sequence[T], page: int, page_size: int) -> Page[T]:
    """Cut one page out of an in-memory list. A page past the end is empty, not an error."""
    start, end = page_bounds(page, page_size)
    return page_of(list(items[start:end]), page=page, page_size=page_size, total=len(items))
