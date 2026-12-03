"""Seeded traffic against a running shop-api: ``uv run python tools/traffic.py``.

    --base-url URL     the application (default http://localhost:8080)
    --profile PATH     a traffic profile (YAML); the profiles live on main only
    --requests N       how many requests to send (default 400)
    --concurrency N    requests in flight at once (default 1)
    --seed N           seeds the request list (default 42)
    --rate R           at most R requests per second (default 50)
    --admin-token T    for requests marked ``admin`` (default: $LEAKYHULL_ADMIN_TOKEN)
    --allow-remote     allow hosts other than localhost, 127.0.0.1 and Compose service names
    --timeout S        per-request timeout in seconds (default 10)
    --dry-run          print the planned requests as JSON lines and send nothing

Design 06, section 10. The whole request list is generated from ``random.Random(seed)`` before
anything is sent (LH-TRF-1), and request ``n`` carries ``X-Correlation-Id: tr-<seed>-<n>``
(LH-TRF-2). The summary is one JSON object on stdout. The exit code is 0 even when the application
answers 5xx, 2 only when it cannot be reached, and 1 for a bad profile or a refused host.

A profile is a name and weighted request templates::

    name: example
    requests:
      - weight: 5
        method: GET
        path: /customers/{customer_id}
        params: { customer_id: { int: [1, 120] } }
      - weight: 1
        method: POST
        path: /customers
        json: { email: { format: "reader-{seed}-{n}@example.test" } }

A value is a literal, a mapping of fields, a list, or one generator: ``const: v``,
``int: [low, high]`` (inclusive), ``choice: [...]`` or ``format: "..."`` (``{seed}`` and ``{n}``,
the request's number, are filled in). Templates marked ``admin: true`` send ``X-Admin-Token``.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import math
import os
import random
import re
import string
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
import yaml

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
GENERATORS = {"const", "int", "choice", "format"}
DEFAULT_RATE = 50.0
EXIT_OK, EXIT_BAD_INPUT, EXIT_UNREACHABLE = 0, 1, 2


class ProfileError(ValueError):
    pass


class Unreachable(RuntimeError):
    pass


# ---------------------------------------------------------------- profiles and the request list


@dataclass(frozen=True)
class Template:
    method: str
    path: str
    weight: int = 1
    params: Mapping[str, Any] = field(default_factory=dict)
    query: Mapping[str, Any] = field(default_factory=dict)
    body: Any = None
    admin: bool = False


@dataclass(frozen=True)
class Profile:
    name: str
    templates: tuple[Template, ...]


@dataclass(frozen=True)
class Planned:
    """One request of the list, fully decided before sending."""

    n: int
    method: str
    route: str
    path: str
    query: dict[str, str]
    body: Any
    admin: bool
    correlation_id: str


def _check_value(value: Any, where: str) -> None:
    if isinstance(value, Mapping):
        if len(value) == 1 and next(iter(value)) in GENERATORS:
            kind, arg = next(iter(value.items()))
            if kind == "int" and not (
                isinstance(arg, list)
                and len(arg) == 2
                and all(isinstance(x, int) for x in arg)
                and arg[0] <= arg[1]
            ):
                raise ProfileError(f"{where}: int takes [low, high]")
            if kind == "choice" and not (isinstance(arg, list) and arg):
                raise ProfileError(f"{where}: choice takes a non-empty list")
            if kind == "format" and not isinstance(arg, str):
                raise ProfileError(f"{where}: format takes a string")
            return
        for key, item in value.items():
            _check_value(item, f"{where}.{key}")
    elif isinstance(value, list):
        for i, item in enumerate(value):
            _check_value(item, f"{where}[{i}]")


def parse_profile(data: Any) -> Profile:
    """Validate a loaded profile and return it; raise ``ProfileError`` naming the problem."""
    if not isinstance(data, Mapping):
        raise ProfileError("a profile is a mapping with name and requests")
    name = data.get("name")
    if not isinstance(name, str) or not re.fullmatch(r"[a-z_]+", name):
        raise ProfileError("name must match ^[a-z_]+$")
    items = data.get("requests")
    if not isinstance(items, list) or not items:
        raise ProfileError("requests must be a non-empty list")
    unknown_top = set(data) - {"name", "requests"}
    if unknown_top:
        raise ProfileError(f"unknown keys: {', '.join(sorted(unknown_top))}")
    templates = []
    for i, item in enumerate(items):
        where = f"requests[{i}]"
        if not isinstance(item, Mapping):
            raise ProfileError(f"{where}: must be a mapping")
        unknown = set(item) - {"weight", "method", "path", "params", "query", "json", "admin"}
        if unknown:
            raise ProfileError(f"{where}: unknown keys: {', '.join(sorted(unknown))}")
        method = item.get("method")
        if method not in METHODS:
            raise ProfileError(f"{where}: method must be one of {', '.join(sorted(METHODS))}")
        path = item.get("path")
        if not isinstance(path, str) or not path.startswith("/"):
            raise ProfileError(f"{where}: path must start with /")
        weight = item.get("weight", 1)
        if not isinstance(weight, int) or isinstance(weight, bool) or weight < 1:
            raise ProfileError(f"{where}: weight must be a positive integer")
        params = item.get("params", {})
        query = item.get("query", {})
        for key, part in (("params", params), ("query", query)):
            if not isinstance(part, Mapping):
                raise ProfileError(f"{where}: {key} must be a mapping")
        placeholders = {f for _, f, _, _ in string.Formatter().parse(path) if f}
        if placeholders != set(params):
            raise ProfileError(f"{where}: params must name exactly the placeholders in {path}")
        for key, part in (("params", params), ("query", query), ("json", item.get("json"))):
            _check_value(part, f"{where}.{key}")
        admin = item.get("admin", False)
        if not isinstance(admin, bool):
            raise ProfileError(f"{where}: admin must be true or false")
        templates.append(
            Template(method, path, weight, dict(params), dict(query), item.get("json"), admin)
        )
    return Profile(name, tuple(templates))


def load_profile(path: Path) -> Profile:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ProfileError(f"cannot read {path}: {exc}") from exc
    return parse_profile(data)


def generate(value: Any, rng: random.Random, seed: int, n: int) -> Any:
    """One concrete value. Draws happen in a fixed order, so a seed always gives the same value."""
    if isinstance(value, Mapping):
        if len(value) == 1 and next(iter(value)) in GENERATORS:
            kind, arg = next(iter(value.items()))
            if kind == "const":
                return arg
            if kind == "int":
                return rng.randint(arg[0], arg[1])
            if kind == "choice":
                return rng.choice(arg)
            return str(arg).format(seed=seed, n=n)
        return {key: generate(item, rng, seed, n) for key, item in value.items()}
    if isinstance(value, list):
        return [generate(item, rng, seed, n) for item in value]
    return value


def _query_text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def plan(profile: Profile, requests: int, seed: int) -> list[Planned]:
    """The whole request list, from ``random.Random(seed)`` alone (LH-TRF-1)."""
    rng = random.Random(seed)  # noqa: S311 - reproducible traffic, not security
    weights = [t.weight for t in profile.templates]
    planned = []
    for n in range(1, requests + 1):
        template = rng.choices(profile.templates, weights=weights)[0]
        params = {k: generate(v, rng, seed, n) for k, v in template.params.items()}
        query = {k: _query_text(generate(v, rng, seed, n)) for k, v in template.query.items()}
        body = generate(template.body, rng, seed, n) if template.body is not None else None
        path = template.path.format(**{k: quote(str(v), safe="") for k, v in params.items()})
        planned.append(
            Planned(
                n=n,
                method=template.method,
                route=template.path,
                path=path,
                query=query,
                body=body,
                admin=template.admin,
                correlation_id=f"tr-{seed}-{n}",
            )
        )
    return planned


# ---------------------------------------------------------------- sending


def check_host(base_url: str, allow_remote: bool) -> None:
    """Refuse anything but local hosts and Compose service names unless allowed (LH-TRF-3)."""
    parts = urlsplit(base_url)
    host = parts.hostname
    if parts.scheme not in {"http", "https"} or not host:
        raise ProfileError(f"--base-url must be an http(s) URL, not {base_url!r}")
    if allow_remote or host in LOCAL_HOSTS:
        return
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if "." not in host:  # a single label: a Compose service name such as shop-api
            return
    raise ProfileError(f"refusing to send traffic to {host}; pass --allow-remote to allow it")


class RateLimiter:
    """A token bucket: ``rate`` requests per second, with bursts of up to one second's worth."""

    def __init__(
        self,
        rate: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if rate <= 0:
            raise ProfileError("--rate must be positive")
        self.rate = rate
        self.capacity = max(1.0, rate)
        self.tokens = self.capacity
        self.clock = clock
        self.sleep = sleep
        self.updated = clock()
        self.lock = threading.Lock()

    def acquire(self) -> None:
        """Take one token, waiting for it if the bucket is empty. A caller that finds no token
        takes one on credit (the count goes negative) and sleeps until it is earned, so callers
        on other threads queue up behind it in order."""
        with self.lock:
            now = self.clock()
            self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
            self.updated = now
            self.tokens -= 1
            wait = -self.tokens / self.rate
        if wait > 0:
            self.sleep(wait)


@dataclass
class Result:
    planned: Planned
    status: int | None  # None: no response (connection error or timeout)
    seconds: float


def _percentile(values: list[float], q: float) -> float | None:
    """Nearest-rank percentile."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)]


def summarise(profile: Profile, results: list[Result], **meta: Any) -> dict[str, Any]:
    counts: dict[str, Counter[str]] = {}
    for result in results:
        key = f"{result.planned.method} {result.planned.route}"
        status = str(result.status) if result.status is not None else "error"
        counts.setdefault(key, Counter())[status] += 1
    answered = [r.seconds * 1000 for r in results if r.status is not None]
    p50, p95 = _percentile(answered, 0.50), _percentile(answered, 0.95)
    return {
        "profile": profile.name,
        **meta,
        "sent": len(results),
        "status_counts": {
            key: dict(sorted(counter.items())) for key, counter in sorted(counts.items())
        },
        "server_errors": sum(1 for r in results if r.status is not None and r.status >= 500),
        "transport_errors": sum(1 for r in results if r.status is None),
        "latency_ms": {
            "p50": round(p50, 2) if p50 is not None else None,
            "p95": round(p95, 2) if p95 is not None else None,
        },
    }


def run(
    base_url: str,
    profile: Profile,
    *,
    requests: int,
    seed: int,
    concurrency: int = 1,
    rate: float = DEFAULT_RATE,
    admin_token: str | None = None,
    allow_remote: bool = False,
    timeout: float = 10.0,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Send the planned requests and return the summary. Raise ``Unreachable`` if the
    application cannot be reached at all, ``ProfileError`` for bad input."""
    check_host(base_url, allow_remote)
    if requests < 1 or concurrency < 1:
        raise ProfileError("--requests and --concurrency must be at least 1")
    planned = plan(profile, requests, seed)
    if any(p.admin for p in planned) and not admin_token:
        raise ProfileError("the profile sends admin requests; set --admin-token")
    limiter = RateLimiter(rate)
    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
    with httpx.Client(
        base_url=base_url, timeout=timeout, limits=limits, transport=transport
    ) as client:
        try:
            client.get("/healthz", headers={"X-Correlation-Id": f"tr-{seed}-0"})
        except httpx.TransportError as exc:
            raise Unreachable(f"cannot reach {base_url}: {exc}") from exc

        work: Iterator[Planned] = iter(planned)
        take = threading.Lock()
        results: list[Result] = []

        def worker() -> None:
            while True:
                with take:
                    item = next(work, None)
                if item is None:
                    return
                limiter.acquire()
                results.append(_send(client, item, admin_token))

        started = time.monotonic()
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            for future in [pool.submit(worker) for _ in range(concurrency)]:
                future.result()
        duration = time.monotonic() - started
    results.sort(key=lambda r: r.planned.n)
    if all(r.status is None for r in results):
        raise Unreachable(f"no request to {base_url} got a response")
    return summarise(
        profile,
        results,
        base_url=base_url,
        seed=seed,
        requests=requests,
        concurrency=concurrency,
        rate=rate,
        duration_s=round(duration, 3),
    )


def _send(client: httpx.Client, item: Planned, admin_token: str | None) -> Result:
    headers = {"X-Correlation-Id": item.correlation_id}
    if item.admin and admin_token:
        headers["X-Admin-Token"] = admin_token
    started = time.perf_counter()
    try:
        response = client.request(
            item.method, item.path, params=item.query or None, json=item.body, headers=headers
        )
    except httpx.TransportError:
        return Result(item, None, time.perf_counter() - started)
    return Result(item, response.status_code, time.perf_counter() - started)


# ---------------------------------------------------------------- command line


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--base-url", default="http://localhost:8080")
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--requests", type=int, default=400)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--rate", type=float, default=DEFAULT_RATE)
    parser.add_argument("--admin-token", default=os.environ.get("LEAKYHULL_ADMIN_TOKEN"))
    parser.add_argument("--allow-remote", action="store_true")
    parser.add_argument("--timeout", type=float, default=10.0)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        profile = load_profile(args.profile)
        if args.dry_run:
            for item in plan(profile, args.requests, args.seed):
                print(json.dumps(asdict(item), sort_keys=True))
            return EXIT_OK
        summary = run(
            args.base_url,
            profile,
            requests=args.requests,
            seed=args.seed,
            concurrency=args.concurrency,
            rate=args.rate,
            admin_token=args.admin_token,
            allow_remote=args.allow_remote,
            timeout=args.timeout,
        )
    except ProfileError as exc:
        print(f"traffic: {exc}", file=sys.stderr)
        return EXIT_BAD_INPUT
    except Unreachable as exc:
        print(f"traffic: {exc}", file=sys.stderr)
        return EXIT_UNREACHABLE
    print(json.dumps(summary, indent=2))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
