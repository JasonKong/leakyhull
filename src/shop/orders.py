"""Orders: placing, reading, listing and cancelling."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import Connection, Row, func, insert, select, update

from shop import books, customers, inventory, pricing
from shop.errors import domain_error
from shop.pagination import Page, page_bounds, page_of
from shop.tables import orders

Status = Literal["placed", "cancelled"]


@dataclass(frozen=True)
class OrderRow:
    id: int
    book_id: int
    customer_id: int
    quantity: int
    unit_price_cents: int
    total_cents: int
    status: str
    created_at: datetime
    updated_at: datetime


def to_order(row: Row[Any]) -> OrderRow:
    return OrderRow(**row._mapping)


def place_order(conn: Connection, *, customer_id: int, book_id: int, quantity: int) -> OrderRow:
    if customers.get_customer(conn, customer_id) is None:
        raise domain_error(404, "customer_not_found", f"customer {customer_id} does not exist")
    book = books.get_book(conn, book_id)
    if book is None:
        raise domain_error(404, "book_not_found", f"book {book_id} does not exist")
    if inventory.reserve_stock(conn, book_id, quantity) is None:
        raise domain_error(409, "insufficient_stock", f"not enough stock for book {book_id}")
    line = {"price_cents": book.price_cents, "quantity": quantity}
    row = conn.execute(
        insert(orders)
        .values(
            book_id=book_id,
            customer_id=customer_id,
            quantity=quantity,
            unit_price_cents=book.price_cents,
            total_cents=pricing.total(line),
            status="placed",
        )
        .returning(*orders.c)
    ).one()
    return to_order(row)


def order_total(order: OrderRow, book: books.BookRow) -> int:
    """Price an order's line from its book's catalogue row."""
    line = {"quantity": order.quantity}
    if book.deleted_at is None:
        line["price_cents"] = order.unit_price_cents
    return pricing.total(line)


def get_order(conn: Connection, order_id: int) -> OrderRow | None:
    row = conn.execute(select(orders).where(orders.c.id == order_id)).one_or_none()
    return to_order(row) if row is not None else None


def list_orders(
    conn: Connection,
    *,
    customer_id: int | None,
    status: Status | None,
    since: datetime | None,
    page: int,
    page_size: int,
) -> Page[OrderRow]:
    start, _ = page_bounds(page, page_size)
    conditions = []
    if customer_id is not None:
        conditions.append(orders.c.customer_id == customer_id)
    if status is not None:
        conditions.append(orders.c.status == status)
    if since is not None:
        conditions.append(orders.c.created_at >= since)
    total = conn.execute(select(func.count()).select_from(orders).where(*conditions)).scalar_one()
    rows = conn.execute(
        select(orders)
        .where(*conditions)
        .order_by(orders.c.created_at.desc(), orders.c.id.desc())
        .limit(page_size)
        .offset(start)
    )
    return page_of([to_order(r) for r in rows], page=page, page_size=page_size, total=total)


def cancel_order(conn: Connection, order_id: int) -> OrderRow | None:
    """Cancel a placed order and restore its stock, in the caller's transaction.

    Idempotent: cancelling a cancelled order changes nothing and returns it unchanged.
    """
    row = conn.execute(
        update(orders)
        .where(orders.c.id == order_id, orders.c.status == "placed")
        .values(status="cancelled", updated_at=func.now())
        .returning(*orders.c)
    ).one_or_none()
    if row is None:
        return get_order(conn, order_id)
    order = to_order(row)
    inventory.release_stock(conn, order.book_id, order.quantity)
    return order
