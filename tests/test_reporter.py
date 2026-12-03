"""The signal reporter (design 06, section 9): LH-SIG-1 to LH-SIG-10.

Every reporter here sends through httpx's mock transport; no test opens a network connection
(LH-TST-5). Clocks and sleeps are injected, so retries and rate limits run instantly.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
from fastapi import APIRouter, Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import Connection

import shop
from shop import orders
from shop.app import create_app
from shop.config import Settings, load_settings
from shop.reporter import client as client_module
from shop.reporter import event as event_module
from shop.reporter.client import Reporter, TokenBucket, retry_after_seconds
from shop.reporter.event import SignalEvent, frame_file, message_of, stack_of, timestamp
from shop.reporter.scrub import scrub
from tests.conftest import ADMIN_TOKEN, SavepointDatabase

URL = "http://signals.test/api/signals"
SIGNALS_TOKEN = "signals-ingest-token"


class Sink:
    """A mock C3 endpoint: records every request and answers with scripted responses."""

    def __init__(self, *responses: int | Exception | httpx.Response) -> None:
        self.script = list(responses)
        self.requests: list[httpx.Request] = []
        self.called = threading.Event()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.called.set()
        step: int | Exception | httpx.Response = self.script.pop(0) if self.script else 202
        if isinstance(step, Exception):
            raise step
        if isinstance(step, httpx.Response):
            return step
        return httpx.Response(step)

    @property
    def events(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        for request in self.requests:
            found += json.loads(request.content)["events"]
        return found

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make_reporter(sink: Sink, clock: Callable[[], float] | None = None, **kwargs: Any) -> Reporter:
    clock = clock or FakeClock()
    options: dict[str, Any] = {
        "url": URL,
        "token": SIGNALS_TOKEN,
        "enabled": True,
        "environment": "test",
        "release": "abc1234",
        "secrets": (ADMIN_TOKEN,),
        "transport": sink.transport(),
        "clock": clock,
        "sleep": getattr(clock, "sleep", time.sleep),
        "jitter": lambda: 0.5,
    }
    options.update(kwargs)
    return Reporter(**options)


def an_event(**overrides: Any) -> dict[str, Any]:
    event: dict[str, Any] = {
        "schema": "seaworthy.signal/v1",
        "source": "leakyhull",
        "service": "shop-api",
        "environment": "test",
        "release": "abc1234",
        "level": "error",
        "error_type": "KeyError",
        "message": "KeyError: 'price_cents'",
        "stack": [{"file": "src/shop/pricing.py", "function": "total", "line": 17}],
        "route": "/orders/{order_id}",
        "correlation_id": "c-8d21f0",
        "occurred_at": "2026-11-27T03:14:15.926Z",
        "attributes": {"http_status": 500},
    }
    event.update(overrides)
    return event


# ---------------------------------------------------------------- an app with failing routes


def broken_dependency() -> None:
    raise ZeroDivisionError("division by zero")


failing = APIRouter()


@failing.get("/boom/{item_id}")
def fail_in_handler(item_id: int) -> None:
    raise KeyError("price_cents")


@failing.get("/needs-dependency", dependencies=[Depends(broken_dependency)])
def needs_dependency() -> dict[str, str]:
    return {"never": "reached"}  # pragma: no cover - the dependency always fails


@failing.get("/teapot")
def teapot() -> None:
    raise HTTPException(status_code=418, detail="short and stout")


@failing.get("/personal")
def personal() -> None:
    raise ValueError(f"customer-0001@example.test sent {ADMIN_TOKEN} for isbn 9780306406157")


@pytest.fixture
def sink() -> Sink:
    return Sink()


@pytest.fixture
def reporter(sink: Sink) -> Reporter:
    return make_reporter(sink)


def build_app(conn: Connection, settings: Settings, reporter: Reporter | None) -> FastAPI:
    app = create_app(settings, SavepointDatabase(conn), reporter=reporter)
    app.include_router(failing)
    return app


@pytest.fixture
def app(conn: Connection, settings: Settings, reporter: Reporter) -> FastAPI:
    return build_app(conn, settings, reporter)


@pytest.fixture
def api(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def flushed(reporter: Reporter, sink: Sink) -> list[dict[str, Any]]:
    reporter.flush()
    return sink.events


# ---------------------------------------------------------------- LH-SIG-1: what is captured


def test_handler_exception_is_reported_and_the_client_still_gets_a_500(
    api: TestClient, reporter: Reporter, sink: Sink
) -> None:
    response = api.get("/boom/7", headers={"X-Correlation-Id": "tr-42-1"})
    assert (response.status_code, response.text) == (500, "Internal Server Error")
    [event] = flushed(reporter, sink)
    assert event["error_type"] == "KeyError"
    assert event["message"] == "KeyError: 'price_cents'"
    assert event["route"] == "/boom/{item_id}"
    assert event["correlation_id"] == "tr-42-1"
    assert event["attributes"] == {"http_status": 500, "method": "GET"}


def test_dependency_exception_is_reported(api: TestClient, reporter: Reporter, sink: Sink) -> None:
    assert api.get("/needs-dependency").status_code == 500
    [event] = flushed(reporter, sink)
    assert (event["error_type"], event["route"]) == ("ZeroDivisionError", "/needs-dependency")
    assert event["stack"][-1]["function"] == "broken_dependency"


def test_the_exception_is_re_raised(app: FastAPI) -> None:
    with TestClient(app) as raising, pytest.raises(KeyError, match="price_cents"):
        raising.get("/boom/1")


def test_http_validation_and_domain_errors_are_not_signals(
    api: TestClient, admin: dict[str, str], reporter: Reporter, sink: Sink
) -> None:
    assert api.get("/teapot").status_code == 418
    assert api.get("/boom/not-a-number").status_code == 422
    assert api.get("/books/999999999").status_code == 404
    assert api.post("/books", json={"isbn": "1"}, headers=admin).status_code == 422
    assert api.get("/no/such/path").status_code == 404
    assert flushed(reporter, sink) == []
    assert reporter.counters()["queued"] == 0


def test_real_routes_report_their_template_and_application_frames(
    api: TestClient, reporter: Reporter, sink: Sink, monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(conn: Connection, order_id: int) -> None:
        raise KeyError("price_cents")

    monkeypatch.setattr(orders, "get_order", explode)
    assert api.get("/orders/123").status_code == 500
    [event] = flushed(reporter, sink)
    assert event["route"] == "/orders/{order_id}"
    files = [frame["file"] for frame in event["stack"]]
    # Outermost first: the route handler comes before the function that raised.
    route_frame = files.index("src/shop/routes/orders.py")
    assert event["stack"][route_frame]["function"] == "get_order"
    assert event["stack"][-1] == {
        "file": "tests/test_reporter.py",
        "function": "explode",
        "line": event["stack"][-1]["line"],
    }
    assert route_frame < len(files) - 1
    assert len(files) <= 20
    assert not [f for f in files if f.startswith("/")]
    assert any(f.startswith("<site-packages>/") for f in files)


def test_route_template_matches_path_and_method_in_router_order(app: FastAPI) -> None:
    from shop.reporter.middleware import route_template

    def scope(method: str, path: str, root: str = "") -> dict[str, Any]:
        return {"type": "http", "method": method, "path": path, "root_path": root, "headers": []}

    assert route_template(app.routes, scope("GET", "/orders/5")) == "/orders/{order_id}"
    assert route_template(app.routes, scope("POST", "/orders/5/cancel")) == (
        "/orders/{order_id}/cancel"
    )
    assert route_template(app.routes, scope("GET", "/books/search")) == "/books/search"
    assert route_template(app.routes, scope("PUT", "/books/5")) == "<unmatched>"
    assert route_template(app.routes, scope("GET", "/nowhere")) == "<unmatched>"
    assert route_template(app.routes, scope("GET", "/shop/books/7", "/shop")) == (
        "/books/{book_id}"
    )


def test_correlation_id_is_echoed_or_generated(api: TestClient, reporter: Reporter) -> None:
    ok = api.get("/healthz", headers={"X-Correlation-Id": "tr-42-9"})
    assert ok.headers["X-Correlation-Id"] == "tr-42-9"
    failed = api.get("/boom/1", headers={"X-Correlation-Id": "tr-42-10"})
    assert failed.headers["X-Correlation-Id"] == "tr-42-10"
    for bad in ("has space", "x" * 65, "semi;colon"):
        replaced = api.get("/healthz", headers={"X-Correlation-Id": bad}).headers
        assert replaced["X-Correlation-Id"].startswith("c-")
        assert len(replaced["X-Correlation-Id"]) == 8
    generated = api.get("/healthz").headers["X-Correlation-Id"]
    assert generated.startswith("c-") and int(generated[2:], 16) >= 0


def test_correlation_id_is_logged_with_the_error(
    api: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR, logger="shop.reporter"):
        api.get("/boom/1", headers={"X-Correlation-Id": "tr-42-77"})
    assert "correlation_id=tr-42-77" in caplog.text


# ---------------------------------------------------------------- event mapping (9.1)


def test_event_carries_the_c3_fields(api: TestClient, reporter: Reporter, sink: Sink) -> None:
    api.get("/boom/3")
    [event] = flushed(reporter, sink)
    assert set(event) == {
        "schema",
        "source",
        "service",
        "environment",
        "release",
        "level",
        "error_type",
        "message",
        "stack",
        "route",
        "correlation_id",
        "occurred_at",
        "attributes",
    }
    assert (event["schema"], event["source"], event["service"]) == (
        "seaworthy.signal/v1",
        "leakyhull",
        "shop-api",
    )
    assert (event["environment"], event["release"], event["level"]) == ("test", "abc1234", "error")
    assert event["occurred_at"].endswith("Z") and len(event["occurred_at"]) == 24


def test_timestamp_is_utc_with_milliseconds() -> None:
    from datetime import UTC, datetime, timedelta, timezone

    moment = datetime(2026, 11, 27, 16, 14, 15, 926_999, tzinfo=timezone(timedelta(hours=13)))
    assert timestamp(moment) == "2026-11-27T03:14:15.926Z"
    assert timestamp().endswith("Z") and datetime.now(UTC).year >= 2026


def test_frame_files_never_reveal_the_machine_layout() -> None:
    import email

    assert frame_file(shop.__file__.replace("__init__.py", "pricing.py")) == "src/shop/pricing.py"
    assert frame_file(httpx.__file__) == "<site-packages>/httpx/__init__.py"
    assert frame_file(json.__file__) == "<stdlib>/json/__init__.py"
    assert frame_file(email.__file__) == "<stdlib>/email/__init__.py"
    assert frame_file(__file__) == "tests/test_reporter.py"
    assert frame_file("/somewhere/else/module.py") == "<other>/module.py"
    assert frame_file("<frozen importlib._bootstrap>") == "<frozen importlib._bootstrap>"
    assert frame_file("/opt/py/lib/python3.12/dist-packages/pkg/m.py") == "<dist-packages>/pkg/m.py"


def test_stack_keeps_the_innermost_twenty_frames_outermost_first() -> None:
    def dive(depth: int) -> None:
        if depth == 0:
            raise RuntimeError("bottom")
        dive(depth - 1)

    try:
        dive(30)
    except RuntimeError as exc:
        frames = stack_of(exc)
    assert len(frames) == 20
    assert all(f["function"] == "dive" for f in frames)
    assert frames[-1]["line"] == frames[-2]["line"] - 1  # the raise sits above the recursion
    assert set(frames[0]) == {"file", "function", "line"}  # no locals, no source text


def test_message_is_scrubbed_typed_and_capped() -> None:
    assert message_of("KeyError", "'price_cents'", ()) == "KeyError: 'price_cents'"
    assert message_of("RuntimeError", "", ()) == "RuntimeError"
    long = message_of("ValueError", "word " * 200, ())
    assert len(long) == 500 and long.startswith("ValueError: word")


# ---------------------------------------------------------------- scrubbing (9.2), LH-SIG-3


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("no customer-0042@example.test here", "no <email> here"),
        ("id 123e4567-e89b-42d3-a456-426614174000", "id <uuid>"),
        ("from 10.20.30.40 and 192.168.0.1:5432", "from <ip> and <ip>:5432"),
        ("peer ::1 and 2001:db8::8a2e:370:7334", "peer <ip> and <ip>"),
        ("isbn 9780306406157 card 4111111111111111", "isbn <number> card <number>"),
        ("Bearer abc.def-ghi", "<token>"),
        ("key sk-live_abcdef123", "key <token>"),
        ("tok AbCdEfGhIjKlMnOpQrStUvWxYz012", "tok <token>"),
        ("GET /books/search?q=night&stats=true failed", "GET /books/search?<query> failed"),
        ("http://h.test/x?token=1 ok", "http://h.test/x?<query> ok"),
        ("'price_cents' at 12:30:45, line 41", "'price_cents' at 12:30:45, line 41"),
        ("version 1.2.3 and 999.999.999.999", "version 1.2.3 and 999.999.999.999"),
        ("is it? yes", "is it? yes"),
    ],
)
def test_scrub_patterns(text: str, expected: str) -> None:
    assert scrub(text) == expected


def test_scrub_replaces_configured_secrets_literally() -> None:
    assert scrub("admin=s3cr3t! signals=ingest", ["s3cr3t!", "ingest", None, ""]) == (
        "admin=<secret> signals=<secret>"
    )


def test_events_are_scrubbed_before_they_are_queued(
    api: TestClient, reporter: Reporter, sink: Sink
) -> None:
    api.get("/personal")
    with reporter._lock:
        queued = list(reporter._queue)
    assert queued[0]["message"] == "ValueError: <email> sent <secret> for isbn <number>"
    assert flushed(reporter, sink)[0]["message"] == queued[0]["message"]


def test_the_signals_token_is_scrubbed_too(reporter: Reporter, sink: Sink) -> None:
    reporter.capture_exception(
        RuntimeError(f"token {SIGNALS_TOKEN}"), route="/x", correlation_id="c-000000"
    )
    assert flushed(reporter, sink)[0]["message"] == "RuntimeError: token <secret>"


# ---------------------------------------------------------------- LH-SIG-2: validation


@pytest.mark.parametrize(
    "bad",
    [
        {"level": "fatal"},
        {"route": "orders/7"},
        {"correlation_id": "has space"},
        {"occurred_at": "2026-11-27T03:14:15Z"},
        {"attributes": {"http_status": 500, "user": "x"}},
        {"stack": [{"file": "a.py", "function": "f", "line": 1}] * 21},
        {"message": "x" * 501},
        {"source": ""},
        {"extra": "field"},
    ],
)
def test_invalid_events_are_dropped_and_counted(
    reporter: Reporter, sink: Sink, bad: dict[str, Any]
) -> None:
    assert reporter.submit(an_event(**bad)) is False
    assert reporter.counters() == {
        "enabled": True,
        "queued": 0,
        "sent": 0,
        "dropped": 1,
        "failed_batches": 0,
    }
    assert flushed(reporter, sink) == []


def test_the_c3_example_validates() -> None:
    event = SignalEvent.model_validate(an_event())
    assert event.wire() == an_event()


# ---------------------------------------------------------------- LH-SIG-4: batching


def test_a_flush_sends_at_most_one_hundred_events_per_request(
    sink: Sink, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(client_module, "RATE_PER_SECOND", 1000.0)
    many = make_reporter(sink)
    for n in range(250):
        assert many.submit(an_event(correlation_id=f"tr-1-{n}"))
    many.flush()
    assert [len(json.loads(r.content)["events"]) for r in sink.requests] == [100, 100, 50]
    assert [e["correlation_id"] for e in sink.events] == [f"tr-1-{n}" for n in range(250)]


def test_a_full_queue_drops_new_events(sink: Sink) -> None:
    clock = FakeClock()
    capped = make_reporter(sink, clock)
    for _ in range(1005):
        clock.now += 1  # keep the rate limit out of the way
        capped.submit(an_event())
    counters = capped.counters()
    assert (counters["queued"], counters["dropped"]) == (1000, 5)


def test_fifty_queued_events_wake_the_sender(sink: Sink) -> None:
    clock = FakeClock()
    eager = make_reporter(sink, clock, flush_interval=60.0)
    eager.start()
    try:
        for _ in range(49):
            clock.now += 1
            eager.submit(an_event())
        assert not sink.called.wait(0.2)
        eager.submit(an_event())
        assert sink.called.wait(2.0)
    finally:
        eager.close()
    assert len(json.loads(sink.requests[0].content)["events"]) == 50


def test_the_sender_flushes_on_its_interval(sink: Sink) -> None:
    patient = make_reporter(sink, flush_interval=0.05)
    patient.start()
    try:
        patient.submit(an_event())
        assert sink.called.wait(2.0)
    finally:
        patient.close()
    assert patient.counters()["sent"] == 1


# ---------------------------------------------------------------- LH-SIG-5: retries


def test_server_errors_and_429_are_retried_with_backoff() -> None:
    sink = Sink(503, 429, 500, 202)
    clock = FakeClock()
    reporter = make_reporter(sink, clock)
    reporter.submit(an_event())
    reporter.flush()
    assert len(sink.requests) == 4
    assert clock.sleeps == [0.5, 1.0, 2.0]
    assert reporter.counters()["sent"] == 1


@pytest.mark.parametrize(("draw", "factor"), [(0.0, 0.8), (1.0, 1.2)])
def test_backoff_jitter_is_twenty_percent(draw: float, factor: float) -> None:
    sink = Sink(503, 202)
    clock = FakeClock()
    reporter = make_reporter(sink, clock, jitter=lambda: draw)
    reporter.submit(an_event())
    reporter.flush()
    assert clock.sleeps == [pytest.approx(0.5 * factor)]


def test_connection_errors_and_timeouts_are_retried_then_the_batch_is_dropped(
    caplog: pytest.LogCaptureFixture,
) -> None:
    request = httpx.Request("POST", URL)
    sink = Sink(
        httpx.ConnectError("refused", request=request),
        httpx.ReadTimeout("slow", request=request),
        httpx.ConnectTimeout("slow", request=request),
        httpx.RemoteProtocolError("bye", request=request),
    )
    clock = FakeClock()
    reporter = make_reporter(sink, clock)
    reporter.submit(an_event())
    reporter.submit(an_event())
    with caplog.at_level(logging.WARNING, logger="shop.reporter"):
        reporter.flush()
    assert len(sink.requests) == 4
    assert clock.sleeps == [0.5, 1.0, 2.0]
    counters = reporter.counters()
    assert (counters["sent"], counters["dropped"], counters["failed_batches"]) == (0, 2, 1)
    assert "reporter.failed" in caplog.text


def test_retry_after_is_honoured_up_to_ten_seconds() -> None:
    sink = Sink(
        httpx.Response(429, headers={"Retry-After": "3"}),
        httpx.Response(503, headers={"Retry-After": "120"}),
        202,
    )
    clock = FakeClock()
    reporter = make_reporter(sink, clock)
    reporter.submit(an_event())
    reporter.flush()
    assert clock.sleeps == [3.0, 10.0]


def test_retry_after_accepts_http_dates() -> None:
    from datetime import UTC, datetime

    now = datetime(2026, 11, 27, 3, 0, 0, tzinfo=UTC)
    assert retry_after_seconds("Fri, 27 Nov 2026 03:00:04 GMT", now) == 4.0
    assert retry_after_seconds("Fri, 27 Nov 2026 03:30:00 GMT", now) == 10.0
    assert retry_after_seconds("Fri, 27 Nov 2026 02:00:00 GMT", now) == 0.0
    assert retry_after_seconds("Fri, 27 Nov 2026 03:00:02", now) == 2.0
    assert retry_after_seconds("soon", now) is None
    assert retry_after_seconds(None) is None
    assert retry_after_seconds("-5") == 0.0


def test_other_4xx_drop_the_batch_without_retrying(caplog: pytest.LogCaptureFixture) -> None:
    sink = Sink(400)
    clock = FakeClock()
    reporter = make_reporter(sink, clock)
    reporter.submit(an_event())
    with caplog.at_level(logging.WARNING, logger="shop.reporter"):
        reporter.flush()
    assert (len(sink.requests), clock.sleeps) == (1, [])
    assert reporter.counters()["failed_batches"] == 1
    assert "reporter.rejected" in caplog.text


def test_timeouts_are_one_second_to_connect_and_three_in_total() -> None:
    seen: list[dict[str, float | None]] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request.extensions["timeout"])
        return httpx.Response(202)

    timed = make_reporter(Sink(), transport=httpx.MockTransport(record))
    timed.submit(an_event())
    timed.flush()
    assert seen == [{"connect": 1.0, "read": 3.0, "write": 3.0, "pool": 3.0}]


# ---------------------------------------------------------------- LH-SIG-6: fail open


def test_delivery_errors_never_reach_the_caller_and_are_logged_once_a_minute(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sink = Sink(RuntimeError("boom"), RuntimeError("boom"), RuntimeError("boom"))
    clock = FakeClock()
    reporter = make_reporter(sink, clock)
    with caplog.at_level(logging.WARNING, logger="shop.reporter"):
        for _ in range(2):
            reporter.submit(an_event())
            reporter.flush()
        assert caplog.text.count("reporter.error") == 1
        clock.now += 61
        reporter.submit(an_event())
        reporter.flush()
    assert caplog.text.count("reporter.error") == 2
    assert reporter.counters()["failed_batches"] == 3


def test_a_broken_reporter_never_changes_the_response(
    conn: Connection, settings: Settings, sink: Sink, monkeypatch: pytest.MonkeyPatch
) -> None:
    with TestClient(build_app(conn, settings, None), raise_server_exceptions=False) as plain:
        expected = plain.get("/boom/1")
        expected_ok = plain.get("/books?page_size=1")

    def broken(exc: BaseException) -> list[dict[str, Any]]:
        raise RuntimeError("the reporter itself failed")

    monkeypatch.setattr(client_module, "stack_of", broken)
    reporter = make_reporter(sink)
    with TestClient(build_app(conn, settings, reporter), raise_server_exceptions=False) as api:
        got = api.get("/boom/1")
        got_ok = api.get("/books?page_size=1")
    assert (got.status_code, got.text) == (expected.status_code, expected.text)
    assert (got_ok.status_code, got_ok.json()) == (expected_ok.status_code, expected_ok.json())
    assert sink.events == []


def test_a_failure_inside_the_middleware_still_re_raises(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    from shop.reporter import middleware

    def broken(routes: object, scope: object) -> str:
        raise RuntimeError("no routes today")

    monkeypatch.setattr(middleware, "route_template", broken)
    with TestClient(app) as raising, pytest.raises(KeyError):
        raising.get("/boom/1")


def test_queueing_does_not_wait_for_a_slow_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()

    def slow(request: httpx.Request) -> httpx.Response:
        release.wait(5)
        return httpx.Response(202)

    reporter = make_reporter(Sink(), transport=httpx.MockTransport(slow), flush_interval=0.01)
    reporter.start()
    try:
        reporter.submit(an_event())
        time.sleep(0.1)  # the sender is now blocked inside the request
        started = time.perf_counter()
        for _ in range(20):
            reporter.submit(an_event())
        assert time.perf_counter() - started < 0.5
    finally:
        release.set()
        reporter.close()


# ---------------------------------------------------------------- LH-SIG-7: rate limit


def test_a_token_bucket_allows_fifty_events_a_second(sink: Sink) -> None:
    clock = FakeClock()
    reporter = make_reporter(sink, clock)
    accepted = [reporter.submit(an_event()) for _ in range(60)]
    assert accepted.count(True) == 50
    assert reporter.counters()["dropped"] == 10
    clock.now += 0.5
    assert [reporter.submit(an_event()) for _ in range(30)].count(True) == 25


def test_the_bucket_never_holds_more_than_its_rate() -> None:
    clock = FakeClock()
    bucket = TokenBucket(50, clock)
    clock.now += 3600
    assert [bucket.take() for _ in range(60)].count(True) == 50


# ---------------------------------------------------------------- LH-SIG-8: disabled by default


def test_the_test_suite_never_enables_the_reporter(settings: Settings) -> None:
    assert (settings.signals_enabled, settings.signals_url, settings.signals_token) == (
        False,
        None,
        None,
    )


@pytest.mark.parametrize(
    ("enabled", "url", "on"),
    [(False, None, False), (True, None, False), (False, URL, False), (True, URL, True)],
)
def test_enabled_only_with_the_flag_and_a_url(enabled: bool, url: str | None, on: bool) -> None:
    settings = Settings(admin_token="t", signals_enabled=enabled, signals_url=url)
    assert Reporter.from_settings(settings).enabled is on


def test_settings_from_the_environment_switch_it_on() -> None:
    settings = load_settings(
        {
            "LEAKYHULL_SIGNALS_ENABLED": "true",
            "LEAKYHULL_SIGNALS_URL": URL,
            "LEAKYHULL_SIGNALS_TOKEN": SIGNALS_TOKEN,
            "LEAKYHULL_ENVIRONMENT": "demo",
            "LEAKYHULL_RELEASE": "1a2b3c4",
        }
    )
    reporter = Reporter.from_settings(settings, transport=Sink().transport())
    assert (reporter.enabled, reporter.url, reporter.environment, reporter.release) == (
        True,
        URL,
        "demo",
        "1a2b3c4",
    )


def test_a_disabled_reporter_does_nothing(client: TestClient) -> None:
    reporter: Reporter = client.app.state.reporter  # type: ignore[attr-defined]
    assert reporter.enabled is False
    reporter.capture_exception(KeyError("x"), route="/x", correlation_id="c-000000")
    reporter.report_warning("careful")
    assert reporter.submit(an_event()) is False
    reporter.start()
    reporter.flush()
    reporter.close()
    assert client.get("/healthz").json()["signals"] == {
        "enabled": False,
        "queued": 0,
        "sent": 0,
        "dropped": 0,
        "failed_batches": 0,
    }


# ---------------------------------------------------------------- LH-SIG-9: shutdown, counters


def test_shutdown_flushes_what_is_queued(app: FastAPI, sink: Sink, reporter: Reporter) -> None:
    with TestClient(app, raise_server_exceptions=False) as api:
        api.get("/boom/1")
        api.get("/boom/2")
    assert [e["route"] for e in sink.events] == ["/boom/{item_id}", "/boom/{item_id}"]
    assert reporter.counters()["sent"] == 2


def test_shutdown_gives_up_after_its_time_and_drops_the_rest() -> None:
    release = threading.Event()

    def stuck(request: httpx.Request) -> httpx.Response:
        release.wait(5)
        return httpx.Response(202)

    reporter = make_reporter(
        Sink(), clock=time.monotonic, transport=httpx.MockTransport(stuck), flush_interval=60.0
    )
    for n in range(150):
        reporter._bucket.tokens = 50  # keep the rate limit out of the way
        reporter.submit(an_event(correlation_id=f"tr-1-{n}"))
    reporter.start()
    started = time.perf_counter()
    reporter.close(timeout=0.3)
    elapsed = time.perf_counter() - started
    release.set()
    assert elapsed < 1.5
    # The first hundred were in flight; the fifty still queued are dropped.
    assert reporter.counters()["dropped"] == 50


def test_close_without_a_sender_thread_still_flushes(reporter: Reporter, sink: Sink) -> None:
    reporter.submit(an_event())
    reporter.close()
    assert len(sink.events) == 1


def test_shutdown_stops_retrying_at_its_deadline() -> None:
    sink = Sink(503, 503, 503, 503)
    clock = FakeClock()
    reporter = make_reporter(sink, clock)
    reporter.submit(an_event())
    reporter.close(timeout=1.0)
    # 0.5 s fits before the deadline, the next 1 s does not.
    assert clock.sleeps == [0.5]
    assert reporter.counters()["failed_batches"] == 1


def test_counters_appear_in_healthz(api: TestClient, reporter: Reporter) -> None:
    api.get("/boom/1")
    reporter.flush()
    assert api.get("/healthz").json()["signals"] == {
        "enabled": True,
        "queued": 1,
        "sent": 1,
        "dropped": 0,
        "failed_batches": 0,
    }


def test_the_sender_thread_survives_a_failing_flush(
    sink: Sink, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    reporter = make_reporter(sink, flush_interval=0.01)
    calls: list[float | None] = []

    def failing_flush(deadline: float | None = None) -> None:
        calls.append(deadline)
        raise RuntimeError("flush broke")

    monkeypatch.setattr(reporter, "flush", failing_flush)
    with caplog.at_level(logging.WARNING, logger="shop.reporter"):
        reporter.start()
        time.sleep(0.1)
        reporter.close()
    assert len(calls) >= 2
    assert "flush failed" in caplog.text


# ---------------------------------------------------------------- LH-SIG-10: the wire


def test_a_batch_is_c3_with_a_bearer_token(api: TestClient, reporter: Reporter, sink: Sink) -> None:
    api.get("/boom/1")
    reporter.flush()
    [request] = sink.requests
    assert (request.method, str(request.url)) == ("POST", URL)
    assert request.headers["Authorization"] == f"Bearer {SIGNALS_TOKEN}"
    assert request.headers["Content-Type"] == "application/json"
    body = json.loads(request.content)
    assert list(body) == ["events"]
    SignalEvent.model_validate(body["events"][0])


def test_without_a_token_no_authorization_header_is_sent(sink: Sink) -> None:
    reporter = make_reporter(sink, token=None)
    reporter.submit(an_event())
    reporter.flush()
    assert "Authorization" not in sink.requests[0].headers


# ---------------------------------------------------------------- warnings


def test_warnings_only_through_report_warning(reporter: Reporter, sink: Sink) -> None:
    reporter.report_warning("stock low for book 6", route="/books/{book_id}")
    reporter.report_warning("no route")
    first, second = flushed(reporter, sink)
    assert (first["level"], first["error_type"], first["route"]) == (
        "warning",
        "Warning",
        "/books/{book_id}",
    )
    assert first["message"] == "Warning: stock low for book 6"
    assert first["stack"] == []
    assert second["route"] == "<unmatched>" and second["correlation_id"].startswith("c-")


def test_a_warning_that_cannot_be_built_is_logged_not_raised(
    reporter: Reporter, sink: Sink, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object) -> str:
        raise RuntimeError("no message")

    monkeypatch.setattr(client_module, "message_of", broken)
    reporter.report_warning("x")
    assert flushed(reporter, sink) == []


def test_event_module_names_no_seaworthy_package() -> None:
    import inspect

    for module in (event_module, client_module):
        source = inspect.getsource(module)
        assert "import seaworthy" not in source and "from seaworthy" not in source
        assert "patchwright" not in source
