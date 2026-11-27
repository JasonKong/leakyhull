# leakyhull

A small bookstore inventory API (books, stock, customers, orders) written in Python 3.12 with
FastAPI and Postgres 16. It is the practice target for the Seaworthy project: `main` is always
green, and scenario branches carry known defects for coding agents to diagnose and fix.

All data is synthetic.

## Setup

Requires [uv](https://docs.astral.sh/uv/) and Docker.

```bash
uv sync
docker run -d --name leakyhull-pg -e POSTGRES_USER=leakyhull -e POSTGRES_PASSWORD=leakyhull \
  -e POSTGRES_DB=leakyhull_test -p 5432:5432 postgres:16
export LEAKYHULL_TEST_DATABASE_URL=postgresql+psycopg://leakyhull:leakyhull@localhost:5432/leakyhull_test
```

## Run it locally

```bash
LEAKYHULL_ADMIN_TOKEN=<any value> docker compose up --build -d   # Postgres 16 and shop-api on :8080
docker compose exec shop-api python -m shop.seed --seed 42       # 500 books, 120 customers, 1,500 orders
curl 'localhost:8080/books/search?q=night&stats=true'
```

`python -m shop.seed --check` prints the SHA-256 of the data; seed 42 always gives the same digest.

## Checks

These are the three CI checks, by name:

| Check | Command |
| --- | --- |
| `pytest` | `uv run pytest -q` |
| `ruff` | `uv run ruff check .` and `uv run ruff format --check .` |
| `mypy` | `uv run mypy` |

## Design

The design document is `docs/design/06-leakyhull.md` in the
[seaworthy](https://github.com/JasonKong/seaworthy) repository.

## Licence

MIT
