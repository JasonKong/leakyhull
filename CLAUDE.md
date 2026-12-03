# leakyhull

A small bookstore inventory API: books, stock, customers and orders. Python 3.12, FastAPI,
SQLAlchemy Core 2 over psycopg 3, Postgres 16. All data is synthetic.

## Commands

```bash
uv sync
# API tests need a real Postgres 16; they error (never skip) without this variable.
docker run -d --name leakyhull-pg -e POSTGRES_USER=leakyhull -e POSTGRES_PASSWORD=leakyhull \
  -e POSTGRES_DB=leakyhull_test -p 5432:5432 postgres:16
export LEAKYHULL_TEST_DATABASE_URL=postgresql+psycopg://leakyhull:leakyhull@localhost:5432/leakyhull_test

uv run pytest -q                                   # check: pytest
uv run ruff check . && uv run ruff format --check . # check: ruff
uv run mypy                                        # check: mypy
```

## Layout

- `src/shop/`: the application package (`app.py` factory, domain modules, `routes/`).
- `src/shop/reporter/`: the signal reporter (C3 events for unhandled exceptions); off unless
  `LEAKYHULL_SIGNALS_ENABLED=true` and `LEAKYHULL_SIGNALS_URL` are set.
- `migrations/`: plain SQL files applied in order by `python -m shop.migrate`.
- `tests/`: application tests, flat (`tests/test_<area>.py`).
- `tools/`: maintenance scripts; `tools/traffic.py` sends seeded traffic to a running app.

## Conventions

- Money is integer cents everywhere.
- Domain errors return `{"detail": {"code": "...", "message": "..."}}`; validation errors keep
  FastAPI's default 422 body.
- Pure functions are tested without a database; API tests use FastAPI's test client against the
  real database, each session in its own schema.
- Type everything; mypy runs in strict mode.

## Design

`docs/design/06-leakyhull.md` in the [seaworthy](https://github.com/JasonKong/seaworthy)
repository.
