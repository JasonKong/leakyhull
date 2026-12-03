"""Queueing, batching and delivery of signal events (design 06, section 9.3).

The reporter fails open (LH-SIG-6): nothing here raises into the application, queueing never
blocks a request, and delivery happens on a background thread. It is disabled unless
``LEAKYHULL_SIGNALS_ENABLED=true`` and ``LEAKYHULL_SIGNALS_URL`` are both set (LH-SIG-8).
"""

from __future__ import annotations

import logging
import random
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from pydantic import ValidationError

from shop.config import Settings
from shop.reporter.event import (
    SCHEMA,
    SERVICE,
    SOURCE,
    SignalEvent,
    message_of,
    new_correlation_id,
    stack_of,
    timestamp,
)

logger = logging.getLogger("shop.reporter")

QUEUE_LIMIT = 1000  # LH-SIG-4
FLUSH_INTERVAL = 2.0
FLUSH_AT = 50
BATCH_LIMIT = 100  # the C3 batch limit
RETRY_DELAYS = (0.5, 1.0, 2.0)  # LH-SIG-5: up to three retries after the first attempt
JITTER = 0.2
RETRY_AFTER_LIMIT = 10.0
CONNECT_TIMEOUT = 1.0
TOTAL_TIMEOUT = 3.0
RATE_PER_SECOND = 50.0  # LH-SIG-7
LOG_EVERY = 60.0  # LH-SIG-6: the reporter's own errors, at most once a minute each
SHUTDOWN_FLUSH = 2.0  # LH-SIG-9


class _Retry(Exception):
    """A delivery attempt that may be retried, with the server's ``Retry-After`` if any."""

    def __init__(self, reason: str, retry_after: float | None = None) -> None:
        super().__init__(reason)
        self.retry_after = retry_after


class _Rejected(Exception):
    """A 4xx other than 429: the batch is dropped, not retried."""


def retry_after_seconds(value: str | None, now: datetime | None = None) -> float | None:
    """Parse ``Retry-After`` (seconds or an HTTP date), capped at ``RETRY_AFTER_LIMIT``."""
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        seconds = (when - (now or datetime.now(UTC))).total_seconds()
    return min(max(seconds, 0.0), RETRY_AFTER_LIMIT)


class TokenBucket:
    """``rate`` tokens per second, holding at most ``rate`` tokens."""

    def __init__(self, rate: float, clock: Callable[[], float]) -> None:
        self.rate = rate
        self.clock = clock
        self.tokens = rate
        self.updated = clock()

    def take(self) -> bool:
        now = self.clock()
        self.tokens = min(self.rate, self.tokens + (now - self.updated) * self.rate)
        self.updated = now
        if self.tokens < 1:
            return False
        self.tokens -= 1
        return True


class Reporter:
    """Turns exceptions into C3 events and delivers them in batches."""

    def __init__(
        self,
        *,
        url: str | None,
        token: str | None = None,
        enabled: bool = True,
        environment: str = "local",
        release: str = "unknown",
        secrets: tuple[str | None, ...] = (),
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] = random.random,
        flush_interval: float = FLUSH_INTERVAL,
    ) -> None:
        self.url = url
        self.enabled = bool(enabled and url)
        self.environment = environment
        self.release = release
        self._token = token
        self._secrets = (token, *secrets)
        self._transport = transport
        self._clock = clock
        self._sleep = sleep
        self._jitter = jitter
        self._flush_interval = flush_interval
        self._queue: deque[dict[str, Any]] = deque()
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        self._bucket = TokenBucket(RATE_PER_SECOND, clock)
        self._counters = {"queued": 0, "sent": 0, "dropped": 0, "failed_batches": 0}
        self._last_logged: dict[str, float] = {}
        self._client: httpx.Client | None = None
        self._thread: threading.Thread | None = None
        self._stopping = False
        self._deadline: float | None = None

    @classmethod
    def from_settings(
        cls, settings: Settings, *, transport: httpx.BaseTransport | None = None
    ) -> Reporter:
        return cls(
            url=settings.signals_url,
            token=settings.signals_token,
            enabled=settings.signals_enabled,
            environment=settings.environment,
            release=settings.release,
            secrets=(settings.admin_token,),
            transport=transport,
        )

    # ------------------------------------------------------------------ capture

    def capture_exception(
        self,
        exc: BaseException,
        *,
        route: str,
        correlation_id: str,
        method: str | None = None,
        http_status: int | None = 500,
    ) -> None:
        """Queue an ``error`` event for an unhandled exception. Never raises."""
        if not self.enabled:
            return
        try:
            error_type = type(exc).__name__
            self.submit(
                self._event(
                    level="error",
                    error_type=error_type,
                    message=message_of(error_type, str(exc), self._secrets),
                    stack=stack_of(exc),
                    route=route,
                    correlation_id=correlation_id,
                    attributes={"http_status": http_status, "method": method},
                )
            )
        except Exception as problem:  # fail open (LH-SIG-6)
            self._log_problem("reporter.capture_failed", "could not build an event: %r", problem)

    def report_warning(
        self,
        message: str,
        *,
        route: str = "<unmatched>",
        correlation_id: str | None = None,
        error_type: str = "Warning",
    ) -> None:
        """Queue a ``warning`` event; the only way a warning is reported. Never raises."""
        if not self.enabled:
            return
        try:
            self.submit(
                self._event(
                    level="warning",
                    error_type=error_type,
                    message=message_of(error_type, message, self._secrets),
                    stack=[],
                    route=route,
                    correlation_id=correlation_id or new_correlation_id(),
                    attributes={},
                )
            )
        except Exception as problem:  # fail open (LH-SIG-6)
            self._log_problem("reporter.capture_failed", "could not build an event: %r", problem)

    def _event(self, **fields: Any) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "source": SOURCE,
            "service": SERVICE,
            "environment": self.environment,
            "release": self.release,
            "occurred_at": timestamp(),
            **fields,
        }

    def submit(self, event: Mapping[str, Any]) -> bool:
        """Validate, rate-limit and queue one event without blocking. False if it was dropped."""
        if not self.enabled:
            return False
        try:
            wire = SignalEvent.model_validate(dict(event)).wire()
        except ValidationError as problem:  # LH-SIG-2: invalid events are dropped and counted
            self._count("dropped")
            self._log_problem("reporter.invalid_event", "dropped an invalid event: %s", problem)
            return False
        with self._lock:
            if not self._bucket.take() or len(self._queue) >= QUEUE_LIMIT:
                self._counters["dropped"] += 1
                return False
            self._queue.append(wire)
            self._counters["queued"] += 1
            if len(self._queue) >= FLUSH_AT:
                self._wake.notify()
        return True

    # ------------------------------------------------------------------ delivery

    def flush(self, deadline: float | None = None) -> None:
        """Send everything queued now, in batches of at most ``BATCH_LIMIT``."""
        while True:
            with self._lock:
                batch = [self._queue.popleft() for _ in range(min(BATCH_LIMIT, len(self._queue)))]
            if not batch:
                return
            self._deliver(batch, deadline)

    def _deliver(self, batch: list[dict[str, Any]], deadline: float | None) -> None:
        try:
            for attempt in range(len(RETRY_DELAYS) + 1):
                try:
                    self._post(batch, deadline)
                except _Retry as retry:
                    if attempt == len(RETRY_DELAYS):
                        raise
                    delay = retry.retry_after
                    if delay is None:
                        delay = RETRY_DELAYS[attempt] * (1 + JITTER * (2 * self._jitter() - 1))
                    if deadline is not None and self._clock() + delay > deadline:
                        raise
                    self._sleep(delay)
                else:
                    self._count("sent", len(batch))
                    return
        except _Retry as retry:
            self._fail(batch)
            self._log_problem("reporter.failed", "gave up on a batch: %s", retry)
        except _Rejected as rejected:
            self._fail(batch)
            self._log_problem(
                "reporter.rejected", "the signal endpoint rejected a batch: %s", rejected
            )
        except Exception as problem:  # fail open (LH-SIG-6)
            self._fail(batch)
            self._log_problem("reporter.error", "could not deliver a batch: %r", problem)

    def _post(self, batch: list[dict[str, Any]], deadline: float | None) -> None:
        total = TOTAL_TIMEOUT
        if deadline is not None:
            total = max(0.01, min(total, deadline - self._clock()))
        timeout = httpx.Timeout(total, connect=min(CONNECT_TIMEOUT, total))
        headers = {"Authorization": f"Bearer {self._token}"} if self._token else {}
        try:
            response = self._http().post(
                str(self.url), json={"events": batch}, headers=headers, timeout=timeout
            )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise _Retry(type(exc).__name__) from exc
        status = response.status_code
        if 200 <= status < 300:
            return
        if status == 429 or status >= 500:
            raise _Retry(f"HTTP {status}", retry_after_seconds(response.headers.get("Retry-After")))
        raise _Rejected(f"HTTP {status}")

    def _http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(transport=self._transport)
        return self._client

    def _fail(self, batch: list[dict[str, Any]]) -> None:
        with self._lock:
            self._counters["failed_batches"] += 1
            self._counters["dropped"] += len(batch)

    # ------------------------------------------------------------------ lifecycle

    def start(self) -> None:
        """Start the background sender (from the application's lifespan)."""
        if not self.enabled or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="signal-reporter", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while True:
            with self._lock:
                if not self._stopping:
                    self._wake.wait_for(
                        lambda: self._stopping or len(self._queue) >= FLUSH_AT,
                        timeout=self._flush_interval,
                    )
                stopping, deadline = self._stopping, self._deadline
            try:
                self.flush(deadline if stopping else None)
            except Exception as problem:  # the sender thread must not die
                self._log_problem("reporter.error", "flush failed: %r", problem)
            if stopping:
                return

    def close(self, timeout: float = SHUTDOWN_FLUSH) -> None:
        """Flush for at most ``timeout`` seconds, then drop what remains (LH-SIG-9)."""
        if not self.enabled:
            return
        with self._lock:
            self._stopping = True
            self._deadline = self._clock() + timeout
            self._wake.notify_all()
        if self._thread is not None:
            self._thread.join(timeout)
        else:
            self.flush(self._deadline)
        with self._lock:
            self._counters["dropped"] += len(self._queue)
            self._queue.clear()
        if self._client is not None and (self._thread is None or not self._thread.is_alive()):
            self._client.close()

    # ------------------------------------------------------------------ counters and logging

    def counters(self) -> dict[str, Any]:
        with self._lock:
            return {"enabled": self.enabled, **self._counters}

    def _count(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self._counters[name] += amount

    def _log_problem(self, event: str, template: str, *args: object) -> None:
        now = self._clock()
        last = self._last_logged.get(event)
        if last is not None and now - last < LOG_EVERY:
            return
        self._last_logged[event] = now
        logger.warning(f"{event}: {template}", *args)
