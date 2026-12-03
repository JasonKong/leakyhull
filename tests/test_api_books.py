from collections.abc import Callable

from fastapi.testclient import TestClient

from tests.conftest import new_isbn

MakeBook = Callable[..., dict[str, object]]


def test_create_returns_the_book(client: TestClient, admin: dict[str, str]) -> None:
    isbn = new_isbn()
    response = client.post(
        "/books",
        json={"isbn": isbn, "title": "Night Garden", "author": "R. Vale", "price_cents": 1299},
        headers=admin,
    )
    assert response.status_code == 201
    body = response.json()
    assert {k: body[k] for k in ("isbn", "title", "author", "price_cents", "stock")} == {
        "isbn": isbn,
        "title": "Night Garden",
        "author": "R. Vale",
        "price_cents": 1299,
        "stock": 0,
    }
    assert set(body) == {
        "id",
        "isbn",
        "title",
        "author",
        "price_cents",
        "stock",
        "created_at",
        "updated_at",
    }


def test_create_normalises_hyphenated_isbn(client: TestClient, admin: dict[str, str]) -> None:
    response = client.post(
        "/books",
        json={"isbn": "978-0-306-40615-7", "title": "T", "author": "A", "price_cents": 1},
        headers=admin,
    )
    assert response.status_code == 201
    assert response.json()["isbn"] == "9780306406157"


def test_create_rejects_invalid_isbn(client: TestClient, admin: dict[str, str]) -> None:
    response = client.post(
        "/books",
        json={"isbn": "9780306406158", "title": "T", "author": "A", "price_cents": 1},
        headers=admin,
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "invalid_isbn"


def test_duplicate_isbn_is_409(
    client: TestClient, admin: dict[str, str], make_book: MakeBook
) -> None:
    book = make_book()
    response = client.post(
        "/books",
        json={"isbn": book["isbn"], "title": "Again", "author": "A", "price_cents": 1},
        headers=admin,
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "isbn_taken"
    assert client.get(f"/books/{book['id']}").status_code == 200


def test_create_validates_fields(client: TestClient, admin: dict[str, str]) -> None:
    response = client.post(
        "/books",
        json={"isbn": new_isbn(), "title": "", "author": "A", "price_cents": -1},
        headers=admin,
    )
    assert response.status_code == 422
    assert isinstance(response.json()["detail"], list)


def test_get_and_missing(client: TestClient, make_book: MakeBook) -> None:
    book = make_book(title="Found")
    assert client.get(f"/books/{book['id']}").json()["title"] == "Found"
    missing = client.get("/books/999999999")
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "book_not_found"


def test_patch_updates_fields(
    client: TestClient, admin: dict[str, str], make_book: MakeBook
) -> None:
    book = make_book(title="Old", price_cents=500)
    response = client.patch(
        f"/books/{book['id']}", json={"title": "New", "price_cents": 750}, headers=admin
    )
    assert response.status_code == 200
    assert (response.json()["title"], response.json()["price_cents"]) == ("New", 750)
    assert response.json()["author"] == book["author"]


def test_patch_with_no_changes_returns_the_book(
    client: TestClient, admin: dict[str, str], make_book: MakeBook
) -> None:
    book = make_book(title="Same")
    response = client.patch(f"/books/{book['id']}", json={}, headers=admin)
    assert response.status_code == 200
    assert response.json()["title"] == "Same"


def test_patch_rejects_stock(
    client: TestClient, admin: dict[str, str], make_book: MakeBook
) -> None:
    book = make_book(stock=5)
    response = client.patch(f"/books/{book['id']}", json={"stock": 99}, headers=admin)
    assert response.status_code == 422
    assert client.get(f"/books/{book['id']}").json()["stock"] == 5


def test_patch_missing_book_is_404(client: TestClient, admin: dict[str, str]) -> None:
    assert client.patch("/books/999999999", json={"title": "X"}, headers=admin).status_code == 404
    assert client.patch("/books/999999999", json={}, headers=admin).status_code == 404


def test_delete_is_soft(client: TestClient, admin: dict[str, str], make_book: MakeBook) -> None:
    book = make_book(title="Gone Soon")
    assert client.delete(f"/books/{book['id']}", headers=admin).status_code == 204
    assert client.get(f"/books/{book['id']}").status_code == 404
    assert client.delete(f"/books/{book['id']}", headers=admin).status_code == 404
    titles = [b["title"] for b in client.get("/books?page_size=100").json()["items"]]
    assert "Gone Soon" not in titles
    assert (
        client.patch(f"/books/{book['id']}", json={"title": "X"}, headers=admin).status_code == 404
    )


def test_list_paginates_and_sorts(client: TestClient, make_book: MakeBook) -> None:
    for title, price in [("Cedar", 300), ("Alder", 100), ("Birch", 200)]:
        make_book(title=title, price_cents=price)
    first = client.get("/books?page_size=2&sort=title").json()
    assert [b["title"] for b in first["items"]] == ["Alder", "Birch"]
    assert (first["total"], first["has_next"], first["page"]) == (3, True, 1)
    second = client.get("/books?page=2&page_size=2&sort=title").json()
    assert [b["title"] for b in second["items"]] == ["Cedar"]
    assert second["has_next"] is False
    by_price = client.get("/books?sort=price_cents&order=desc").json()
    assert [b["price_cents"] for b in by_price["items"]] == [300, 200, 100]


def test_list_page_past_the_end_is_empty(client: TestClient, make_book: MakeBook) -> None:
    make_book()
    body = client.get("/books?page=50").json()
    assert (body["items"], body["has_next"]) == ([], False)


def test_list_validates_parameters(client: TestClient) -> None:
    assert client.get("/books?page=0").status_code == 422
    assert client.get("/books?page_size=101").status_code == 422
    assert client.get("/books?sort=stock").status_code == 422
