"""Stock movements."""

from __future__ import annotations

from typing import Literal

Reason = Literal["restock", "return", "damage", "correction"]
REASONS: tuple[Reason, ...] = ("restock", "return", "damage", "correction")


def signed_delta(reason: str, quantity: int) -> int:
    """The change in stock for an adjustment.

    ``restock`` and ``return`` add a positive quantity, ``damage`` removes one, and ``correction``
    takes a signed, non-zero quantity as given.
    """
    if reason in ("restock", "return"):
        if quantity <= 0:
            raise ValueError(f"{reason} needs a positive quantity")
        return quantity
    if reason == "damage":
        if quantity <= 0:
            raise ValueError("damage needs a positive quantity")
        return -quantity
    if reason == "correction":
        if quantity == 0:
            raise ValueError("correction needs a non-zero quantity")
        return quantity
    raise ValueError(f"unknown reason {reason!r}")
