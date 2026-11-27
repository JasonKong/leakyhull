"""Books."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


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
