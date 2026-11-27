from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient

MakeBook = Callable[..., dict[str, object]]


def adjust(client: TestClient, admin: dict[str, str], book_id: object, **body: object):  # type: ignore[no-untyped-def]
    return client.post(f"/books/{book_id}/stock-adjustments", json=body, headers=admin)


@pytest.mark.parametrize(
    ("reason", "quantity", "stock_after"),
    [("restock", 4, 9), ("return", 2, 7), ("damage", 3, 2), ("correction", -5, 0)],
)
def test_adjustments_move_stock(
    client: TestClient,
    admin: dict[str, str],
    make_book: MakeBook,
    reason: str,
    quantity: int,
    stock_after: int,
) -> None:
    book = make_book(stock=5)
    response = adjust(client, admin, book["id"], reason=reason, quantity=quantity, note="count")
    assert response.status_code == 201
    body = response.json()
    assert (body["reason"], body["stock_after"], body["note"]) == (reason, stock_after, "count")
    assert body["delta"] == stock_after - 5
    assert client.get(f"/books/{book['id']}").json()["stock"] == stock_after


def test_stock_cannot_go_below_zero(
    client: TestClient, admin: dict[str, str], make_book: MakeBook
) -> None:
    book = make_book(stock=2)
    response = adjust(client, admin, book["id"], reason="damage", quantity=3)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "insufficient_stock"
    assert client.get(f"/books/{book['id']}").json()["stock"] == 2


@pytest.mark.parametrize(
    ("reason", "quantity"), [("restock", 0), ("damage", -1), ("correction", 0)]
)
def test_nonsense_quantities_are_422(
    client: TestClient, admin: dict[str, str], make_book: MakeBook, reason: str, quantity: int
) -> None:
    response = adjust(client, admin, make_book()["id"], reason=reason, quantity=quantity)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "invalid_quantity"


def test_unknown_reason_is_422(
    client: TestClient, admin: dict[str, str], make_book: MakeBook
) -> None:
    assert adjust(client, admin, make_book()["id"], reason="theft", quantity=1).status_code == 422


def test_missing_or_deleted_book_is_404(
    client: TestClient, admin: dict[str, str], make_book: MakeBook
) -> None:
    assert adjust(client, admin, 999999999, reason="restock", quantity=1).status_code == 404
    book = make_book()
    client.delete(f"/books/{book['id']}", headers=admin)
    assert adjust(client, admin, book["id"], reason="restock", quantity=1).status_code == 404
    assert client.get(f"/books/{book['id']}/stock-adjustments").status_code == 404


def test_adjustments_need_the_admin_token(client: TestClient, make_book: MakeBook) -> None:
    book = make_book()
    response = client.post(
        f"/books/{book['id']}/stock-adjustments", json={"reason": "restock", "quantity": 1}
    )
    assert response.status_code == 401


def test_history_is_newest_first_and_paginated(
    client: TestClient, admin: dict[str, str], make_book: MakeBook
) -> None:
    book = make_book(stock=0)
    for quantity in (1, 2, 3):
        adjust(client, admin, book["id"], reason="restock", quantity=quantity)
    body = client.get(f"/books/{book['id']}/stock-adjustments").json()
    assert [a["delta"] for a in body["items"]] == [3, 2, 1]
    assert [a["stock_after"] for a in body["items"]] == [6, 3, 1]
    page = client.get(f"/books/{book['id']}/stock-adjustments?page_size=2&page=2").json()
    assert ([a["delta"] for a in page["items"]], page["has_next"]) == ([1], False)
