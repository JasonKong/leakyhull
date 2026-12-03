"""A pure ASGI middleware that reports unhandled exceptions (LH-SIG-1).

It is not ``BaseHTTPMiddleware``, so it adds no task and no buffering to responses. The
application installs it outermost, around Starlette's error handling: the client's 500 response
passes through it (and gets the correlation id header), and the exception is reported and
re-raised, so the server logs it as before. ``HTTPException``, validation errors and domain
errors are handled further in and never reach it.
"""

from __future__ import annotations

import logging
from collections.abc import MutableMapping
from typing import Any

from fastapi.exceptions import RequestValidationError
from fastapi.routing import iter_route_contexts
from starlette.exceptions import HTTPException
from starlette.routing import BaseRoute
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from shop.reporter.client import Reporter
from shop.reporter.event import UNMATCHED_ROUTE, correlation_id_from

logger = logging.getLogger("shop.reporter")
HEADER = "x-correlation-id"
NOT_SIGNALS = (HTTPException, RequestValidationError)


def route_template(routes: list[BaseRoute], scope: Scope) -> str:
    """The template of the route that matches ``scope`` (``/orders/{order_id}``), never the path.

    Routes are tried in the router's order against the request path and method, through
    FastAPI's effective route contexts, so routes of included routers carry their full path.
    """
    path = _route_path(scope)
    method = scope.get("method")
    for context in iter_route_contexts(routes):
        regex = getattr(context, "path_regex", None)
        template = context.path
        if regex is None or not isinstance(template, str) or not regex.match(path):
            continue
        methods = context.methods
        if methods and method not in methods:
            continue
        return template
    return UNMATCHED_ROUTE


def _route_path(scope: Scope) -> str:
    path = str(scope.get("path", ""))
    root = str(scope.get("root_path", ""))
    if root and path.startswith(root + "/"):
        return path[len(root) :]
    return path


class SignalMiddleware:
    def __init__(self, app: ASGIApp, *, reporter: Reporter, routes: list[BaseRoute]) -> None:
        self.app = app
        self.reporter = reporter
        self.routes = routes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        correlation_id = correlation_id_from(_header(scope, HEADER))
        status: dict[str, int] = {}

        async def send_with_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
                headers = [
                    (k, v) for k, v in message.get("headers", []) if k.lower() != HEADER.encode()
                ]
                headers.append((HEADER.encode(), correlation_id.encode()))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        except Exception as exc:
            if not isinstance(exc, NOT_SIGNALS):
                self._report(exc, scope, correlation_id, status.get("code", 500))
            raise

    def _report(self, exc: Exception, scope: Scope, correlation_id: str, http_status: int) -> None:
        try:
            route = route_template(self.routes, scope)
            method = str(scope.get("method", "")) or None
            logger.error(
                "unhandled %s on %s %s correlation_id=%s",
                type(exc).__name__,
                method,
                route,
                correlation_id,
            )
            self.reporter.capture_exception(
                exc,
                route=route,
                correlation_id=correlation_id,
                method=method,
                http_status=http_status,
            )
        except Exception:  # fail open (LH-SIG-6): the original exception still propagates
            logger.debug("signal middleware could not report an exception", exc_info=True)


def _header(scope: MutableMapping[str, Any], name: str) -> str | None:
    wanted = name.encode()
    for key, value in scope.get("headers", []):
        if key.lower() == wanted:
            decoded: str = value.decode("latin-1")
            return decoded
    return None
