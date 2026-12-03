"""Domain errors, rendered as ``{"detail": {"code": "...", "message": "..."}}``."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse


class DomainError(Exception):
    """An expected failure with an HTTP status, a stable code and a message."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def domain_error(status_code: int, code: str, message: str) -> DomainError:
    return DomainError(status_code, code, message)


async def _render(_: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, DomainError):  # pragma: no cover - registered for DomainError only
        raise exc
    return JSONResponse(
        status_code=exc.status_code, content={"detail": {"code": exc.code, "message": exc.message}}
    )


def install(app: FastAPI) -> None:
    app.add_exception_handler(DomainError, _render)


def is_unique_violation(exc: Exception) -> bool:
    """True when a database error is a unique-constraint violation (SQLSTATE 23505)."""
    return getattr(getattr(exc, "orig", None), "sqlstate", None) == "23505"
