"""Order pricing. Money is integer cents; no floats anywhere in this module."""

from __future__ import annotations

from collections.abc import Mapping

BULK_QUANTITY = 10
BULK_DISCOUNT_PERCENT = 10


def total(line: Mapping[str, int]) -> int:
    """Total for an order line with ``price_cents`` and ``quantity``.

    Lines of ``BULK_QUANTITY`` or more get ``BULK_DISCOUNT_PERCENT`` off the subtotal; the
    discount is rounded half-up to a whole cent.
    """
    subtotal = line["price_cents"] * line["quantity"]
    if line["quantity"] >= BULK_QUANTITY:
        discount = (subtotal * BULK_DISCOUNT_PERCENT + 50) // 100
        return subtotal - discount
    return subtotal
