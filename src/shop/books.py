"""Books: rows and catalogue queries."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import Connection, Row, func, insert, select, update

from shop.pagination import Page, page_bounds, page_of
from shop.tables import books

SortKey = Literal["title", "author", "price_cents", "created_at"]
SortOrder = Literal["asc", "desc"]


@dataclass(frozen=True)
class BookRow:
    id: int
    isbn: str
    title: str
    author: str
    price_cents: int
    stock: int
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None


def to_book(row: Row[Any]) -> BookRow:
    return BookRow(**row._mapping)


def get_book(conn: Connection, book_id: int, *, include_deleted: bool = False) -> BookRow | None:
    query = select(books).where(books.c.id == book_id)
    if not include_deleted:
        query = query.where(books.c.deleted_at.is_(None))
    row = conn.execute(query).one_or_none()
    return to_book(row) if row is not None else None


def list_books(
    conn: Connection, *, page: int, page_size: int, sort: SortKey, order: SortOrder
) -> Page[BookRow]:
    start, _ = page_bounds(page, page_size)
    live = books.c.deleted_at.is_(None)
    total = conn.execute(select(func.count()).select_from(books).where(live)).scalar_one()
    column = books.c[sort]
    keys = (
        (column.asc(), books.c.id.asc()) if order == 'asc' else (column.desc(), books.c.id.desc())
    )
    rows = conn.execute(select(books).where(live).order_by(*keys).limit(page_size).offset(start))
    return page_of([to_book(r) for r in rows], page=page, page_size=page_size, total=total)


def create_book(
    conn: Connection, *, isbn: str, title: str, author: str, price_cents: int, stock: int
) -> BookRow:
    row = conn.execute(
        insert(books)
        .values(isbn=isbn, title=title, author=author, price_cents=price_cents, stock=stock)
        .returning(*books.c)
    ).one()
    return to_book(row)


def update_book(conn: Connection, book_id: int, changes: dict[str, Any]) -> BookRow | None:
    """Apply ``changes`` (title, author, price_cents) to a live book."""
    row = conn.execute(
        update(books)
        .where(books.c.id == book_id, books.c.deleted_at.is_(None))
        .values(**changes, updated_at=func.now())
        .returning(*books.c)
    ).one_or_none()
    return to_book(row) if row is not None else None


def soft_delete(conn: Connection, book_id: int) -> bool:
    result = conn.execute(
        update(books)
        .where(books.c.id == book_id, books.c.deleted_at.is_(None))
        .values(deleted_at=func.now(), updated_at=func.now())
        .returning(books.c.id)
    )
    return result.one_or_none() is not None
