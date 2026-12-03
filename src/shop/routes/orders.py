"""Order routes."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from shop import books, orders
from shop.errors import domain_error
from shop.orders import OrderRow, Status
from shop.routes import DbDep

router = APIRouter()


class OrderCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: int
    book_id: int
    quantity: int = Field(ge=1, le=50)


class OrderOut(BaseModel):
    id: int
    book_id: int
    customer_id: int
    quantity: int
    unit_price_cents: int
    total_cents: int
    status: str
    created_at: datetime
    updated_at: datetime


def order_out(order: OrderRow) -> dict[str, Any]:
    return OrderOut.model_validate(order, from_attributes=True).model_dump(mode="json")


def not_found(order_id: int) -> Exception:
    return domain_error(404, "order_not_found", f"order {order_id} does not exist")


@router.post("/orders", status_code=201)
def place_order(payload: OrderCreate, db: DbDep) -> dict[str, Any]:
    with db.transaction() as conn:
        order = orders.place_order(
            conn,
            customer_id=payload.customer_id,
            book_id=payload.book_id,
            quantity=payload.quantity,
        )
    return order_out(order)


@router.get("/orders")
def list_orders(
    db: DbDep,
    customer_id: int | None = None,
    status: Status | None = None,
    since: AwareDatetime | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> dict[str, Any]:
    with db.transaction() as conn:
        result = orders.list_orders(
            conn,
            customer_id=customer_id,
            status=status,
            since=since,
            page=page,
            page_size=page_size,
        )
    return {
        "items": [order_out(o) for o in result.items],
        "page": result.page,
        "page_size": result.page_size,
        "total": result.total,
        "has_next": result.has_next,
    }


@router.get("/orders/{order_id}")
def get_order(order_id: int, db: DbDep) -> dict[str, Any]:
    with db.transaction() as conn:
        order = orders.get_order(conn, order_id)
        if order is None:
            raise not_found(order_id)
        book = books.get_book(conn, order.book_id, include_deleted=True)
    if book is None:  # pragma: no cover - orders.book_id is a foreign key to books
        raise RuntimeError(f"order {order_id} references a missing book")
    return {
        **order_out(order),
        "total_cents": orders.order_total(order, book),
        "book": {"id": book.id, "title": book.title},
    }


@router.post("/orders/{order_id}/cancel")
def cancel_order(order_id: int, db: DbDep) -> dict[str, Any]:
    with db.transaction() as conn:
        order = orders.cancel_order(conn, order_id)
    if order is None:
        raise not_found(order_id)
    return order_out(order)
