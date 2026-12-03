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

### From a plain checkout

Any commit (`main` or a scenario branch) runs the same way against a Postgres 16 database of its
own. The `leakyhull-pg` container from Setup will do:

```bash
uv sync
docker exec leakyhull-pg createdb -U leakyhull leakyhull_dev        # once, an empty database
export LEAKYHULL_DATABASE_URL=postgresql+psycopg://leakyhull:leakyhull@localhost:5432/leakyhull_dev
export LEAKYHULL_ADMIN_TOKEN=<any value>
uv run python -m shop.migrate                                        # applies migrations/*.sql
uv run python -m shop.seed --seed 42 --reset                         # --reset needs LEAKYHULL_ENVIRONMENT=local
uv run uvicorn --factory shop.app:create_app --host 127.0.0.1 --port 8080
```

`--reset` truncates the tables first and is refused unless `LEAKYHULL_ENVIRONMENT` is `local` (the
default); on a fresh, empty database leave it out. Pick another `--port` if 8080 is taken.

### With the signal reporter on

The app can report its unhandled exceptions as signal events (contract C3) to an ingest endpoint
such as patchwright's `POST /api/signals`. It is off unless both of the first two variables are
set; tests never turn it on.

| Variable | Default | Meaning |
| --- | --- | --- |
| `LEAKYHULL_SIGNALS_ENABLED` | `false` | `true` turns the reporter on |
| `LEAKYHULL_SIGNALS_URL` | none | Where batches go, for example `http://127.0.0.1:8080/api/signals` |
| `LEAKYHULL_SIGNALS_TOKEN` | none | Sent as `Authorization: Bearer <token>`; the ingest token for source `leakyhull` |
| `LEAKYHULL_ENVIRONMENT` | `local` | The events' `environment` |
| `LEAKYHULL_RELEASE` | `unknown` | The events' `release`, normally the 7-character commit |

```bash
export LEAKYHULL_SIGNALS_ENABLED=true
export LEAKYHULL_SIGNALS_URL=http://127.0.0.1:8080/api/signals    # patchwright's API
export LEAKYHULL_SIGNALS_TOKEN=<ingest token>
export LEAKYHULL_ENVIRONMENT=local
export LEAKYHULL_RELEASE=$(git rev-parse --short=7 HEAD)
uv run uvicorn --factory shop.app:create_app --host 127.0.0.1 --port 8090
curl -s localhost:8090/healthz      # signals: {enabled, queued, sent, dropped, failed_batches}
```

Every response carries `X-Correlation-Id` (the caller's, if it is 1 to 64 of `A-Za-z0-9._-`, else
a new `c-<6 hex>`), and an event carries the same id. Events are scrubbed of personal data and
secrets, batched (up to 100 per request, every 2 seconds or at 50 queued) and retried on
connection errors, timeouts, 429 and 5xx; on shutdown the app flushes for at most 2 seconds. The
reporter never changes a response and never raises into the app.

### Sending traffic

`tools/traffic.py` sends seeded HTTP traffic to a running app and prints a JSON summary: status
counts by route, transport errors, and p50 and p95 latency. It runs a traffic profile (YAML; the
format is in the script's docstring). The profiles live on `main` in `scenarios/traffic/`, so run
the generator from a checkout of `main`, against an app started as above, from any commit:

```bash
uv run python tools/traffic.py --base-url http://127.0.0.1:8090 \
  --profile scenarios/traffic/<name>.yaml --requests 400 --concurrency 4 --seed 42
```

The same seed always gives the same requests, and request `n` carries
`X-Correlation-Id: tr-<seed>-<n>`, so each signal event leads back to the request behind it. Requests
marked `admin` in the profile send `X-Admin-Token` from `--admin-token` (default:
`$LEAKYHULL_ADMIN_TOKEN`). Only `localhost`, `127.0.0.1`, `::1` and single-label (Compose service)
hosts are accepted unless `--allow-remote` is given, and the rate is capped at `--rate` requests per
second (default 50). The exit code is 0 even when the app answers 5xx, 2 when it cannot be reached,
and 1 for a bad profile or a refused host. `--dry-run` prints the planned requests without sending
them.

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
