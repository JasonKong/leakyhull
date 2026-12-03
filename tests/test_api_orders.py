from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

Make = Callable[..., dict[str, object]]


def stock_of(client: TestClient, book_id: object) -> int:
    stock: int = client.get(f"/books/{book_id}").json()["stock"]
    return stock


def place(client: TestClient, customer: dict[str, object], book: dict[str, object], quantity: int):  # type: ignore[no-untyped-def]
    return client.post(
        "/orders",
        json={"customer_id": customer["id"], "book_id": book["id"], "quantity": quantity},
    )


def test_place_reserves_stock_and_prices_the_order(
    client: TestClient, make_book: Make, make_customer: Make
) -> None:
    book = make_book(price_cents=1000, stock=12)
    response = place(client, make_customer(), book, 10)
    assert response.status_code == 201
    order = response.json()
    assert (order["unit_price_cents"], order["total_cents"], order["status"]) == (
        1000,
        9000,
        "placed",
    )
    assert stock_of(client, book["id"]) == 2


def test_insufficient_stock_is_409_and_changes_nothing(
    client: TestClient, make_book: Make, make_customer: Make
) -> None:
    book = make_book(stock=3)
    response = place(client, make_customer(), book, 4)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "insufficient_stock"
    assert stock_of(client, book["id"]) == 3


def test_missing_customer_or_book_is_404(
    client: TestClient, admin: dict[str, str], make_book: Make, make_customer: Make
) -> None:
    book = make_book()
    customer = make_customer()
    ghost = {"id": 999999999}
    assert place(client, ghost, book, 1).json()["detail"]["code"] == "customer_not_found"
    assert place(client, customer, ghost, 1).json()["detail"]["code"] == "book_not_found"
    client.delete(f"/books/{book['id']}", headers=admin)
    assert place(client, customer, book, 1).status_code == 404


@pytest.mark.parametrize("quantity", [0, 51])
def test_quantity_is_validated(
    client: TestClient, make_book: Make, make_customer: Make, quantity: int
) -> None:
    assert place(client, make_customer(), make_book(stock=60), quantity).status_code == 422


def test_order_keeps_its_price_when_the_book_changes(
    client: TestClient, admin: dict[str, str], make_book: Make, make_customer: Make
) -> None:
    book = make_book(price_cents=500)
    order = place(client, make_customer(), book, 2).json()
    client.patch(f"/books/{book['id']}", json={"price_cents": 9999}, headers=admin)
    assert client.get(f"/orders/{order['id']}").json()["total_cents"] == 1000


def test_get_includes_the_book(client: TestClient, make_book: Make, make_customer: Make) -> None:
    book = make_book(title="Night Garden")
    order = place(client, make_customer(), book, 1).json()
    body = client.get(f"/orders/{order['id']}").json()
    assert body["book"] == {"id": book["id"], "title": "Night Garden"}
    assert body["total_cents"] == order["total_cents"]


def test_orders_stay_listed_after_the_book_is_deleted(
    client: TestClient, admin: dict[str, str], make_book: Make, make_customer: Make
) -> None:
    customer = make_customer()
    order = place(client, customer, make_book(title="Withdrawn"), 1).json()
    client.delete(f"/books/{order['book_id']}", headers=admin)
    listed = client.get("/orders", params={"customer_id": customer["id"]}).json()
    assert [o["id"] for o in listed["items"]] == [order["id"]]


def test_cancelled_orders_can_still_be_read(
    client: TestClient, make_book: Make, make_customer: Make
) -> None:
    order = place(client, make_customer(), make_book(), 1).json()
    client.post(f"/orders/{order['id']}/cancel")
    response = client.get(f"/orders/{order['id']}")
    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"


def test_missing_order_is_404(client: TestClient) -> None:
    response = client.get("/orders/999999999")
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "order_not_found"
    assert client.post("/orders/999999999/cancel").status_code == 404


def test_cancel_restores_stock(client: TestClient, make_book: Make, make_customer: Make) -> None:
    book = make_book(stock=5)
    order = place(client, make_customer(), book, 2).json()
    response = client.post(f"/orders/{order['id']}/cancel")
    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"
    assert stock_of(client, book["id"]) == 5


def test_cancelling_twice_restores_stock_once(
    client: TestClient, make_book: Make, make_customer: Make
) -> None:
    book = make_book(stock=5)
    order = place(client, make_customer(), book, 2).json()
    first = client.post(f"/orders/{order['id']}/cancel")
    second = client.post(f"/orders/{order['id']}/cancel")
    assert (first.status_code, second.status_code) == (200, 200)
    assert second.json()["status"] == "cancelled"
    assert stock_of(client, book["id"]) == 5


def test_list_filters_and_orders_newest_first(
    client: TestClient, make_book: Make, make_customer: Make
) -> None:
    book = make_book(stock=50)
    alice, bob = make_customer(), make_customer()
    a1 = place(client, alice, book, 1).json()
    a2 = place(client, alice, book, 2).json()
    place(client, bob, book, 3)
    client.post(f"/orders/{a1['id']}/cancel")

    mine = client.get("/orders", params={"customer_id": alice["id"]}).json()
    assert [o["id"] for o in mine["items"]] == [a2["id"], a1["id"]]
    cancelled = client.get(
        "/orders", params={"customer_id": alice["id"], "status": "cancelled"}
    ).json()
    assert [o["id"] for o in cancelled["items"]] == [a1["id"]]
    paged = client.get("/orders", params={"customer_id": alice["id"], "page_size": 1}).json()
    assert (len(paged["items"]), paged["total"], paged["has_next"]) == (1, 2, True)


def test_list_since_needs_an_offset(
    client: TestClient, make_book: Make, make_customer: Make
) -> None:
    customer = make_customer()
    place(client, customer, make_book(), 1)
    past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    future = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    base = {"customer_id": customer["id"]}
    assert client.get("/orders", params={**base, "since": past}).json()["total"] == 1
    assert client.get("/orders", params={**base, "since": future}).json()["total"] == 0
    assert client.get("/orders", params={"since": "2026-01-01T00:00:00"}).status_code == 422
