"""Domain errors: ``{"detail": {"code": "...", "message": "..."}}``."""

from __future__ import annotations

from fastapi import HTTPException


def domain_error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message})


def is_unique_violation(exc: Exception) -> bool:
    """True when a database error is a unique-constraint violation (SQLSTATE 23505)."""
    return getattr(getattr(exc, "orig", None), "sqlstate", None) == "23505"
