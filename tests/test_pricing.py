import pytest

from shop.pricing import total


def test_small_orders_pay_the_subtotal() -> None:
    assert total({"price_cents": 1250, "quantity": 3}) == 3750


def test_bulk_discount_starts_at_ten() -> None:
    assert total({"price_cents": 1000, "quantity": 9}) == 9000
    assert total({"price_cents": 1000, "quantity": 10}) == 9000
    assert total({"price_cents": 1000, "quantity": 11}) == 9900


@pytest.mark.parametrize(
    ("price_cents", "quantity", "expected"),
    [
        (1, 15, 13),  # subtotal 15, discount 1.5 rounds up to 2
        (5, 11, 49),  # subtotal 55, discount 5.5 rounds up to 6
        (3, 11, 30),  # subtotal 33, discount 3.3 rounds down to 3
        (1, 25, 22),  # subtotal 25, discount 2.5 rounds up to 3, not to the even 2
        (0, 50, 0),
    ],
)
def test_discount_rounds_half_up_to_a_cent(price_cents: int, quantity: int, expected: int) -> None:
    assert total({"price_cents": price_cents, "quantity": quantity}) == expected


def test_result_is_an_integer() -> None:
    assert isinstance(total({"price_cents": 999, "quantity": 12}), int)
