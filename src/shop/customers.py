"""Customers."""

from __future__ import annotations


def normalise_email(raw: str) -> str:
    """Trim the address and lower-case its domain; the local part keeps its case."""
    email = raw.strip()
    local, at, domain = email.rpartition("@")
    if not at or not local or not domain or " " in email:
        raise ValueError("not an email address")
    return f"{local}@{domain.lower()}"
