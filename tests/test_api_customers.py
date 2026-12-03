from collections.abc import Callable

from fastapi.testclient import TestClient

MakeCustomer = Callable[..., dict[str, object]]


def test_create_normalises_the_address(client: TestClient) -> None:
    response = client.post("/customers", json={"email": "  Reader.One@Example.TEST "})
    assert response.status_code == 201
    assert response.json()["email"] == "Reader.One@example.test"
    assert set(response.json()) == {"id", "email", "created_at"}


def test_duplicates_are_case_insensitive(client: TestClient, make_customer: MakeCustomer) -> None:
    make_customer("reader.two@example.test")
    response = client.post("/customers", json={"email": "READER.TWO@example.test"})
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "email_taken"


def test_invalid_address_is_422(client: TestClient) -> None:
    response = client.post("/customers", json={"email": "not an address"})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "invalid_email"


def test_get_and_missing(client: TestClient, make_customer: MakeCustomer) -> None:
    customer = make_customer()
    assert client.get(f"/customers/{customer['id']}").json() == customer
    missing = client.get("/customers/999999999")
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "customer_not_found"
