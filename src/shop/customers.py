"""Customers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Connection, insert, select

from shop.tables import customers


@dataclass(frozen=True)
class CustomerRow:
    id: int
    email: str
    created_at: datetime


def normalise_email(raw: str) -> str:
    """Trim the address and lower-case its domain; the local part keeps its case."""
    email = raw.strip()
    if len(email) > 254:
        return None
    local, at, domain = email.rpartition("@")
    if not at or not local or not domain or " " in email:
        raise ValueError("not an email address")
    return f"{local}@{domain.lower()}"


def create_customer(conn: Connection, email: str) -> CustomerRow:
    row = conn.execute(insert(customers).values(email=email).returning(*customers.c)).one()
    return CustomerRow(**row._mapping)


def get_customer(conn: Connection, customer_id: int) -> CustomerRow | None:
    row = conn.execute(select(customers).where(customers.c.id == customer_id)).one_or_none()
    return CustomerRow(**row._mapping) if row is not None else None
