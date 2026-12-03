"""LH-TRF-5: every profile runs against main, served by uvicorn on seeded data, without a single
5xx or signal event. Also the fake signal sink the runtime checks rely on."""

from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest
from tools import build_scenarios as bs
from tools import validate_scenarios as vs

PROFILES = Path(__file__).resolve().parents[1] / "traffic"
# Requests and concurrency for each profile: what its runtime scenario runs with (06 section 5.3).
SETTINGS = {
    "baseline": (400, 4),
    "browse": (400, 4),
    "catalogue_admin": (400, 4),
    "flash_sale": (600, 16),
    "orders_lifecycle": (400, 4),
}


@pytest.fixture(scope="module")
def database_url() -> str:
    url = os.environ.get("LEAKYHULL_TEST_DATABASE_URL")
    if not url:
        pytest.fail("LEAKYHULL_TEST_DATABASE_URL is not set; these tests need Postgres 16")
    return url


def test_every_profile_is_covered() -> None:
    assert sorted(SETTINGS) == sorted(p.stem for p in PROFILES.glob("*.yaml"))


def test_settings_match_the_runtime_scenarios() -> None:
    runtime = [m for m in vs.active_manifests(PROFILES.parent) if m.kind == "runtime"]
    assert runtime
    for m in runtime:
        traffic = m.data["trigger"]["traffic"]
        assert SETTINGS[traffic["profile"]] == (traffic["requests"], traffic["concurrency"]), m.id


@pytest.mark.parametrize("name", sorted(SETTINGS))
def test_profile_gives_no_server_error_and_no_signal_on_main(name: str, database_url: str) -> None:
    requests, concurrency = SETTINGS[name]
    summary, events = bs.run_traffic(
        bs.REPO,
        database_url,
        PROFILES / f"{name}.yaml",
        requests=requests,
        concurrency=concurrency,
        seed=42,
    )
    assert summary["server_errors"] == 0, summary["status_counts"]
    assert summary["transport_errors"] == 0, summary["status_counts"]
    assert events == []
    # The profile does real work: every template succeeds at times, and none is malformed.
    counts = summary["status_counts"]
    assert all(any(int(status) < 300 for status in by) for by in counts.values()), counts
    malformed = {"400", "401", "403", "405", "422"}
    assert not [route for route, by in counts.items() if malformed & set(by)], counts


def test_the_sink_keeps_authorised_batches_only() -> None:
    with bs.SignalSink() as sink:
        good = httpx.post(
            sink.url, json={"events": [{"a": 1}]}, headers={"Authorization": f"Bearer {sink.token}"}
        )
        bad = httpx.post(sink.url, json={"events": [{"b": 2}]}, headers={"Authorization": "x"})
        broken = httpx.post(
            sink.url, content=b"[]", headers={"Authorization": f"Bearer {sink.token}"}
        )
    assert (good.status_code, bad.status_code, broken.status_code) == (202, 401, 422)
    assert sink.events == [{"a": 1}]
    assert sink.unauthorised == 1


def test_scratch_databases_are_separate_and_dropped(database_url: str) -> None:
    from sqlalchemy import create_engine, text

    with bs.scratch_database(database_url) as first, bs.scratch_database(database_url) as second:
        assert first != second
        engine = create_engine(first)
        with engine.connect() as conn:
            path = conn.execute(text("SHOW search_path")).scalar_one()
        engine.dispose()
    schema = path.strip('"')
    assert schema.startswith("rt_")
    engine = create_engine(database_url)
    with engine.connect() as conn:
        left = conn.execute(
            text("SELECT count(*) FROM pg_namespace WHERE nspname = :n"), {"n": schema}
        ).scalar_one()
    engine.dispose()
    assert left == 0


def test_a_database_that_cannot_be_reached_is_reported() -> None:
    url = f"postgresql+psycopg://leakyhull:leakyhull@127.0.0.1:{bs.free_port()}/nowhere"
    with pytest.raises(bs.BuildError, match=r"shop\.migrate failed"), bs.running_app(bs.REPO, url):
        pass  # pragma: no cover - never reached
