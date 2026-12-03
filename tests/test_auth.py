import pytest
from fastapi.testclient import TestClient

from tests.conftest import new_isbn

WRITES = [
    ("post", "/books"),
    ("patch", "/books/1"),
    ("delete", "/books/1"),
]


def payload() -> dict[str, object]:
    return {"isbn": new_isbn(), "title": "T", "author": "A", "price_cents": 1}


@pytest.mark.parametrize(("method", "path"), WRITES)
def test_missing_token_is_401(client: TestClient, method: str, path: str) -> None:
    response = client.request(method, path, json=payload())
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "missing_admin_token"


@pytest.mark.parametrize(("method", "path"), WRITES)
def test_wrong_token_is_403(client: TestClient, method: str, path: str) -> None:
    response = client.request(method, path, json=payload(), headers={"X-Admin-Token": "nope"})
    assert response.status_code == 403
    assert response.json()["detail"] == {
        "code": "invalid_admin_token",
        "message": "X-Admin-Token is not valid",
    }


def test_reads_need_no_token(client: TestClient) -> None:
    assert client.get("/books").status_code == 200


def test_error_body_never_echoes_the_token(client: TestClient) -> None:
    response = client.post("/books", json=payload(), headers={"X-Admin-Token": "secret-guess"})
    assert "secret-guess" not in response.text
