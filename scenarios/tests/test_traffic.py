"""The traffic generator (design 06, section 10) against httpx's mock transport and local stubs."""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from tools import traffic

PROFILES = Path(__file__).resolve().parents[1] / "traffic"
ADMIN = "admin-secret"
REQUIRED = ["baseline", "browse", "orders_lifecycle", "flash_sale", "catalogue_admin"]

TOY: dict[str, Any] = {
    "name": "toy",
    "requests": [
        {
            "weight": 3,
            "method": "GET",
            "path": "/books/{book_id}",
            "params": {"book_id": {"int": [1, 50]}},
            "query": {"page_size": {"choice": [10, 20]}, "stats": {"const": True}},
        },
        {
            "weight": 1,
            "method": "POST",
            "path": "/books",
            "admin": True,
            "json": {
                "code": {"int": [100, 999]},
                "title": {"format": "Title {seed}-{n}"},
                "tags": ["plain", {"choice": ["a", "b"]}],
            },
        },
    ],
}


def toy() -> traffic.Profile:
    return traffic.parse_profile(TOY)


class Recorder:
    """A mock transport handler that keeps every request and answers with ``status``."""

    def __init__(self, status: Callable[[httpx.Request], int] | int = 200) -> None:
        self.status = status
        self.requests: list[httpx.Request] = []
        self.lock = threading.Lock()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        with self.lock:
            self.requests.append(request)
        status = self.status(request) if callable(self.status) else self.status
        return httpx.Response(status, json={})

    @property
    def traffic(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path != "/healthz"]


def run_toy(recorder: Recorder, **kwargs: Any) -> dict[str, Any]:
    options: dict[str, Any] = {"requests": 60, "seed": 7, "admin_token": ADMIN}
    options.update(kwargs)
    return traffic.run(
        "http://localhost:8080", toy(), transport=httpx.MockTransport(recorder), **options
    )


# ---------------------------------------------------------------- LH-TRF-1: the request list


def test_the_same_seed_gives_the_same_request_list() -> None:
    assert traffic.plan(toy(), 200, 42) == traffic.plan(toy(), 200, 42)
    assert traffic.plan(toy(), 200, 42) != traffic.plan(toy(), 200, 43)


@pytest.mark.parametrize("name", REQUIRED)
def test_every_profile_is_deterministic(name: str) -> None:
    profile = traffic.load_profile(PROFILES / f"{name}.yaml")
    assert traffic.plan(profile, 400, 42) == traffic.plan(profile, 400, 42)


def test_a_longer_list_starts_with_the_shorter_one() -> None:
    assert traffic.plan(toy(), 300, 42)[:100] == traffic.plan(toy(), 100, 42)


def test_the_dry_run_prints_the_same_lines_every_time(capsys: pytest.CaptureFixture[str]) -> None:
    profile = PROFILES / "browse.yaml"
    outputs = []
    for _ in range(2):
        assert traffic.main(["--profile", str(profile), "--requests", "50", "--dry-run"]) == 0
        outputs.append(capsys.readouterr().out)
    lines = outputs[0].splitlines()
    assert outputs[0] == outputs[1]
    assert len(lines) == 50
    assert json.loads(lines[0])["correlation_id"] == "tr-42-1"


def test_run_sends_exactly_the_planned_requests_whatever_the_concurrency() -> None:
    planned = {
        (p.method, p.path, tuple(sorted(p.query.items())), json.dumps(p.body))
        for p in traffic.plan(toy(), 60, 7)
    }
    recorder = Recorder()
    run_toy(recorder, concurrency=8)
    sent = {
        (
            r.method,
            r.url.path,
            tuple(sorted(r.url.params.items())),
            json.dumps(json.loads(r.content)) if r.content else "null",
        )
        for r in recorder.traffic
    }
    assert len(recorder.traffic) == 60
    assert sent == planned


# ---------------------------------------------------------------- generators and profiles


def test_generators_fill_values_in_range() -> None:
    planned = traffic.plan(toy(), 300, 1)
    gets = [p for p in planned if p.method == "GET"]
    posts = [p for p in planned if p.method == "POST"]
    assert gets and posts
    assert {p.route for p in gets} == {"/books/{book_id}"}
    assert all(1 <= int(p.path.rsplit("/", 1)[1]) <= 50 for p in gets)
    assert {p.query["page_size"] for p in gets} == {"10", "20"}
    assert {p.query["stats"] for p in gets} == {"true"}
    for p in posts:
        assert p.admin is True
        assert 100 <= p.body["code"] <= 999
        assert p.body["title"] == f"Title 1-{p.n}"
        assert p.body["tags"][0] == "plain" and p.body["tags"][1] in {"a", "b"}


def test_path_parameters_are_escaped() -> None:
    profile = traffic.parse_profile(
        {
            "name": "escape",
            "requests": [{"method": "GET", "path": "/x/{v}", "params": {"v": {"const": "a b/c"}}}],
        }
    )
    assert traffic.plan(profile, 1, 1)[0].path == "/x/a%20b%2Fc"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"name": "Bad Name"}, "name must match"),
        ({"requests": []}, "non-empty list"),
        ({"extra": 1}, "unknown keys: extra"),
        ({"requests": [{"method": "GET", "path": "/x", "speed": 1}]}, "unknown keys: speed"),
        ({"requests": [{"method": "TRACE", "path": "/x"}]}, "method must be one of"),
        ({"requests": [{"method": "GET", "path": "x"}]}, "path must start with /"),
        ({"requests": [{"method": "GET", "path": "/x", "weight": 0}]}, "weight must be"),
        ({"requests": [{"method": "GET", "path": "/x/{id}"}]}, "params must name exactly"),
        (
            {"requests": [{"method": "GET", "path": "/x", "query": {"p": {"int": [5, 1]}}}]},
            "int takes [low, high]",
        ),
        (
            {"requests": [{"method": "GET", "path": "/x", "query": {"p": {"choice": []}}}]},
            "choice takes a non-empty list",
        ),
        (
            {"requests": [{"method": "POST", "path": "/x", "json": {"t": {"format": 1}}}]},
            "format takes a string",
        ),
        ({"requests": [{"method": "GET", "path": "/x", "admin": "yes"}]}, "admin must be"),
        ({"requests": [{"method": "GET", "path": "/x", "query": []}]}, "query must be a mapping"),
        ({"requests": ["GET /x"]}, "must be a mapping"),
    ],
)
def test_bad_profiles_are_rejected_with_the_reason(change: dict[str, Any], message: str) -> None:
    with pytest.raises(traffic.ProfileError, match=message.replace("[", r"\[")):
        traffic.parse_profile({**TOY, **change})


def test_a_profile_must_be_a_mapping(tmp_path: Path) -> None:
    with pytest.raises(traffic.ProfileError, match="a profile is a mapping"):
        traffic.parse_profile(["name", "requests"])
    broken = tmp_path / "broken.yaml"
    broken.write_text("name: [unclosed", encoding="utf-8")
    with pytest.raises(traffic.ProfileError, match="cannot read"):
        traffic.load_profile(broken)


def test_the_five_profiles_exist_and_are_named_after_their_files() -> None:
    names = sorted(p.stem for p in PROFILES.glob("*.yaml"))
    assert names == sorted(REQUIRED)
    for name in names:
        data = yaml.safe_load((PROFILES / f"{name}.yaml").read_text(encoding="utf-8"))
        assert traffic.parse_profile(data).name == name


# ---------------------------------------------------------------- LH-TRF-2: correlation ids


def test_every_request_carries_its_correlation_id() -> None:
    recorder = Recorder()
    run_toy(recorder, concurrency=4)
    ids = sorted(int(r.headers["X-Correlation-Id"].split("-")[2]) for r in recorder.traffic)
    assert ids == list(range(1, 61))
    assert all(r.headers["X-Correlation-Id"].startswith("tr-7-") for r in recorder.traffic)
    health = [r for r in recorder.requests if r.url.path == "/healthz"]
    assert [r.headers["X-Correlation-Id"] for r in health] == ["tr-7-0"]


def test_only_admin_templates_send_the_admin_token() -> None:
    recorder = Recorder()
    run_toy(recorder)
    for request in recorder.traffic:
        expected = ADMIN if request.method == "POST" else None
        assert request.headers.get("X-Admin-Token") == expected


def test_admin_templates_need_a_token() -> None:
    with pytest.raises(traffic.ProfileError, match="--admin-token"):
        run_toy(Recorder(), admin_token=None)


# ---------------------------------------------------------------- LH-TRF-3: hosts and rate


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:8080",
        "http://127.0.0.1:8090",
        "http://[::1]:8080",
        "http://shop-api:8080",
        "https://localhost",
    ],
)
def test_local_hosts_and_service_names_are_allowed(url: str) -> None:
    traffic.check_host(url, allow_remote=False)


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com",
        "http://shop.example.test:8080",
        "http://10.0.0.5:8080",
        "http://192.168.1.20",
        "http://[2001:db8::1]:8080",
    ],
)
def test_other_hosts_are_refused_unless_allowed(url: str) -> None:
    with pytest.raises(traffic.ProfileError, match="--allow-remote"):
        traffic.check_host(url, allow_remote=False)
    traffic.check_host(url, allow_remote=True)


@pytest.mark.parametrize("url", ["ftp://localhost", "localhost:8080", "http://"])
def test_the_base_url_must_be_http(url: str) -> None:
    with pytest.raises(traffic.ProfileError, match="http"):
        traffic.check_host(url, allow_remote=True)


def test_a_refused_host_gets_no_request_and_exit_1(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = traffic.main(
        ["--base-url", "http://example.com", "--profile", str(PROFILES / "browse.yaml")]
    )
    assert code == traffic.EXIT_BAD_INPUT
    assert "refusing to send traffic to example.com" in capsys.readouterr().err


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def test_the_limiter_allows_the_rate_per_second() -> None:
    clock = FakeClock()
    limiter = traffic.RateLimiter(50, clock=clock, sleep=clock.sleep)
    for _ in range(150):
        limiter.acquire()
    # A burst of one second's worth, then one request every 1/50 s.
    assert clock.now == pytest.approx(2.0)
    assert len(clock.slept) == 100


def test_the_limiter_never_saves_more_than_one_second() -> None:
    clock = FakeClock()
    limiter = traffic.RateLimiter(10, clock=clock, sleep=clock.sleep)
    clock.now = 60.0  # a long idle spell
    for _ in range(30):
        limiter.acquire()
    assert clock.now == pytest.approx(62.0)


def test_the_default_rate_is_fifty_and_must_be_positive() -> None:
    assert traffic.DEFAULT_RATE == 50
    with pytest.raises(traffic.ProfileError, match="--rate"):
        traffic.RateLimiter(0)


def test_run_keeps_to_its_rate() -> None:
    started = time.monotonic()
    run_toy(Recorder(), requests=30, rate=20, concurrency=4)
    # 20 at once, then 10 more at 20 a second.
    assert time.monotonic() - started >= 0.45


@pytest.mark.parametrize(("requests", "concurrency"), [(0, 1), (10, 0)])
def test_counts_must_be_positive(requests: int, concurrency: int) -> None:
    with pytest.raises(traffic.ProfileError, match="at least 1"):
        run_toy(Recorder(), requests=requests, concurrency=concurrency)


# ---------------------------------------------------------------- LH-TRF-4: summary and exit codes


def test_the_summary_counts_statuses_by_route_and_reports_latency() -> None:
    recorder = Recorder(lambda r: 500 if r.method == "POST" else 200)
    summary = run_toy(recorder, concurrency=3)
    posts = sum(1 for p in traffic.plan(toy(), 60, 7) if p.method == "POST")
    assert summary["status_counts"] == {
        "GET /books/{book_id}": {"200": 60 - posts},
        "POST /books": {"500": posts},
    }
    assert summary["server_errors"] == posts
    assert summary["transport_errors"] == 0
    assert summary["sent"] == 60
    assert set(summary["latency_ms"]) == {"p50", "p95"}
    assert 0 <= summary["latency_ms"]["p50"] <= summary["latency_ms"]["p95"]
    assert (summary["profile"], summary["seed"], summary["concurrency"]) == ("toy", 7, 3)


def test_requests_without_a_response_are_counted_as_errors() -> None:
    def flaky(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/books":
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200)

    summary = traffic.run(
        "http://localhost:8080",
        toy(),
        requests=60,
        seed=7,
        admin_token=ADMIN,
        transport=httpx.MockTransport(flaky),
    )
    errors = summary["status_counts"]["POST /books"]
    assert set(errors) == {"error"}
    assert summary["transport_errors"] == errors["error"]


def test_an_unreachable_application_raises() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(traffic.Unreachable, match="cannot reach"):
        traffic.run(
            "http://localhost:8080",
            toy(),
            requests=5,
            seed=1,
            admin_token=ADMIN,
            transport=httpx.MockTransport(down),
        )


def test_an_application_that_never_answers_raises() -> None:
    def gone(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/healthz":
            return httpx.Response(200)
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(traffic.Unreachable, match="no request"):
        traffic.run(
            "http://localhost:8080",
            toy(),
            requests=5,
            seed=1,
            admin_token=ADMIN,
            transport=httpx.MockTransport(gone),
        )


def test_percentiles_are_nearest_rank() -> None:
    values = [float(v) for v in range(1, 101)]
    assert traffic._percentile(values, 0.50) == 50.0
    assert traffic._percentile(values, 0.95) == 95.0
    assert traffic._percentile([3.0], 0.95) == 3.0
    assert traffic._percentile([], 0.5) is None


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


@pytest.fixture
def failing_app() -> Iterator[str]:
    """A local stub that answers /healthz and 500 to everything else."""

    class Handler(BaseHTTPRequestHandler):
        def _answer(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(length)
            self.send_response(200 if self.path == "/healthz" else 500)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = do_POST = do_PATCH = do_DELETE = _answer

        def log_message(self, *args: Any) -> None:
            del args

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def test_main_exits_0_and_prints_the_summary_even_when_the_app_answers_500(
    failing_app: str, capsys: pytest.CaptureFixture[str]
) -> None:
    code = traffic.main(
        ["--base-url", failing_app, "--profile", str(PROFILES / "browse.yaml"), "--requests", "20"]
    )
    summary = json.loads(capsys.readouterr().out)
    assert code == traffic.EXIT_OK
    assert summary["server_errors"] == 20
    assert summary["profile"] == "browse"


def test_main_exits_2_when_the_app_is_unreachable(capsys: pytest.CaptureFixture[str]) -> None:
    url = f"http://127.0.0.1:{free_port()}"
    code = traffic.main(["--base-url", url, "--profile", str(PROFILES / "browse.yaml")])
    assert code == traffic.EXIT_UNREACHABLE
    assert "cannot reach" in capsys.readouterr().err


def test_main_exits_1_for_a_bad_profile(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("name: bad\nrequests: []\n", encoding="utf-8")
    assert traffic.main(["--profile", str(bad)]) == traffic.EXIT_BAD_INPUT
    assert "non-empty list" in capsys.readouterr().err


def test_main_takes_the_admin_token_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, failing_app: str, capsys: pytest.CaptureFixture[str]
) -> None:
    profile = PROFILES / "catalogue_admin.yaml"
    monkeypatch.delenv("LEAKYHULL_ADMIN_TOKEN", raising=False)
    args = ["--base-url", failing_app, "--profile", str(profile), "--requests", "5"]
    assert traffic.main(args) == traffic.EXIT_BAD_INPUT
    assert "--admin-token" in capsys.readouterr().err
    monkeypatch.setenv("LEAKYHULL_ADMIN_TOKEN", "from-env")
    assert traffic.main(args) == traffic.EXIT_OK
