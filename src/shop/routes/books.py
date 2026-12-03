"""Catalogue routes: books and search."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError

from shop import books, inventory, isbn, search
from shop.auth import require_admin
from shop.books import BookRow, SortKey, SortOrder
from shop.errors import domain_error, is_unique_violation
from shop.pagination import Page, slice_page
from shop.routes import DbDep

router = APIRouter()
Admin = Depends(require_admin)
PageNo = Annotated[int, Query(ge=1)]
PageSize = Annotated[int, Query(ge=1, le=100)]


class BookOut(BaseModel):
    id: int
    isbn: str
    title: str
    author: str
    price_cents: int
    stock: int
    created_at: datetime
    updated_at: datetime


class BookCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    isbn: str = Field(min_length=1, max_length=32)
    title: str = Field(min_length=1, max_length=300)
    author: str = Field(min_length=1, max_length=200)
    price_cents: int = Field(ge=0)
    stock: int = Field(default=0, ge=0)


class BookUpdate(BaseModel):
    # `stock` is not a field: stock changes only through stock adjustments.
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=300)
    author: str | None = Field(default=None, min_length=1, max_length=200)
    price_cents: int | None = Field(default=None, ge=0)


def book_out(book: BookRow) -> dict[str, Any]:
    return BookOut.model_validate(book, from_attributes=True).model_dump(mode="json")


def page_out(page: Page[BookRow]) -> dict[str, Any]:
    return {
        "items": [book_out(b) for b in page.items],
        "page": page.page,
        "page_size": page.page_size,
        "total": page.total,
        "has_next": page.has_next,
    }


def not_found(book_id: int) -> Exception:
    return domain_error(404, "book_not_found", f"book {book_id} does not exist")


@router.get("/books")
def list_books(
    db: DbDep,
    page: PageNo = 1,
    page_size: PageSize = 20,
    sort: SortKey = "title",
    order: SortOrder = "asc",
) -> dict[str, Any]:
    with db.transaction() as conn:
        result = books.list_books(conn, page=page, page_size=page_size, sort=sort, order=order)
    return page_out(result)


def valid_isbn(raw: str) -> bool:
    """True for an ISBN-13 with a correct check digit; spaces are ignored."""
    digits = raw.replace(" ", "")
    number = int(digits)
    return len(digits) == 13 and number % 10 == isbn.check_digit(digits[:12])


@router.post("/books", status_code=201, dependencies=[Admin])
def create_book(payload: BookCreate, db: DbDep) -> dict[str, Any]:
    if not valid_isbn(payload.isbn):
        raise domain_error(422, "invalid_isbn", "isbn must be a valid ISBN-13")
    try:
        with db.transaction() as conn:
            book = books.create_book(
                conn,
                isbn=isbn.normalise(payload.isbn),
                title=payload.title,
                author=payload.author,
                price_cents=payload.price_cents,
                stock=payload.stock,
            )
    except IntegrityError as exc:
        if is_unique_violation(exc):
            raise domain_error(409, "isbn_taken", "a book with this isbn exists") from exc
        raise
    return book_out(book)


@router.get("/books/search")
def search_books(
    db: DbDep,
    q: Annotated[str, Query(min_length=1, max_length=100)],
    in_stock: bool = False,
    page: PageNo = 1,
    page_size: PageSize = 20,
    stats: bool = False,
) -> dict[str, Any]:
    with db.transaction() as conn:
        candidates = search.search_books(conn, q, in_stock=in_stock)
    matches = search.rank(candidates, q)
    body = page_out(slice_page(matches, page, page_size))
    if stats:
        body["count"] = len(matches)
        body["avg_price_cents"] = search.average_cents([b.price_cents for b in matches])
    return body


@router.get("/books/{book_id}")
def get_book(book_id: int, db: DbDep) -> dict[str, Any]:
    with db.transaction() as conn:
        book = books.get_book(conn, book_id)
    if book is None:
        raise not_found(book_id)
    return book_out(book)


@router.patch("/books/{book_id}", dependencies=[Admin])
def update_book(book_id: int, payload: BookUpdate, db: DbDep) -> dict[str, Any]:
    changes = payload.model_dump(exclude_unset=True, exclude_none=True)
    with db.transaction() as conn:
        book = (
            books.update_book(conn, book_id, changes) if changes else books.get_book(conn, book_id)
        )
    if book is None:
        raise not_found(book_id)
    return book_out(book)


@router.delete("/books/{book_id}", status_code=204, dependencies=[Admin])
def delete_book(book_id: int, db: DbDep) -> Response:
    with db.transaction() as conn:
        deleted = books.soft_delete(conn, book_id)
    if not deleted:
        raise not_found(book_id)
    return Response(status_code=204)


class AdjustmentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: inventory.Reason
    quantity: int
    note: str | None = Field(default=None, max_length=500)


class AdjustmentOut(BaseModel):
    id: int
    book_id: int
    reason: str
    delta: int
    stock_after: int
    note: str | None
    created_at: datetime


def adjustment_out(adjustment: inventory.AdjustmentRow) -> dict[str, Any]:
    return AdjustmentOut.model_validate(adjustment, from_attributes=True).model_dump(mode="json")


@router.post("/books/{book_id}/stock-adjustments", status_code=201, dependencies=[Admin])
def adjust_stock(book_id: int, payload: AdjustmentCreate, db: DbDep) -> dict[str, Any]:
    with db.transaction() as conn:
        adjustment = inventory.adjust_stock(
            conn, book_id, payload.reason, payload.quantity, payload.note
        )
    return adjustment_out(adjustment)


@router.get("/books/{book_id}/stock-adjustments")
def list_adjustments(
    book_id: int, db: DbDep, page: PageNo = 1, page_size: PageSize = 20
) -> dict[str, Any]:
    with db.transaction() as conn:
        if books.get_book(conn, book_id) is None:
            raise not_found(book_id)
        result = inventory.list_adjustments(conn, book_id, page=page, page_size=page_size)
    return {
        "items": [adjustment_out(a) for a in result.items],
        "page": result.page,
        "page_size": result.page_size,
        "total": result.total,
        "has_next": result.has_next,
    }
