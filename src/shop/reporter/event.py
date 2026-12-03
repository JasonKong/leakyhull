"""The C3 signal event (``seaworthy.signal/v1``) and how an exception maps onto it.

The model is leakyhull's own copy of the wire contract (design 01, C3); nothing here imports a
Seaworthy package (LH-ARC-1). Events are validated against it before they are queued (LH-SIG-2).
"""

from __future__ import annotations

import re
import secrets
import sysconfig
import traceback
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

import shop
from shop.reporter.scrub import scrub

SCHEMA = "seaworthy.signal/v1"
SOURCE = "leakyhull"
SERVICE = "shop-api"
UNMATCHED_ROUTE = "<unmatched>"
MAX_FRAMES = 20
MAX_MESSAGE = 500
CORRELATION_ID_PATTERN = r"^[A-Za-z0-9._-]{1,64}$"
_CORRELATION_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")

_SHOP_DIR = Path(shop.__file__).resolve().parent
_REPO_ROOT = _SHOP_DIR.parent.parent if _SHOP_DIR.parent.name == "src" else None
_STDLIB_DIRS = tuple(
    Path(p).resolve()
    for p in {sysconfig.get_paths()["stdlib"], sysconfig.get_paths()["platstdlib"]}
)


class Frame(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file: str = Field(min_length=1, max_length=300)
    function: str = Field(min_length=1, max_length=200)
    line: int = Field(ge=0)


class Attributes(BaseModel):
    """Only allowlisted keys may travel with an event."""

    model_config = ConfigDict(extra="forbid")

    http_status: int | None = Field(default=None, ge=100, le=599)
    method: str | None = Field(default=None, pattern=r"^[A-Z]{1,16}$")


class SignalEvent(BaseModel):
    """One C3 v1 event. ``schema`` is aliased: the name shadows a BaseModel attribute."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    schema_: Literal["seaworthy.signal/v1"] = Field(default="seaworthy.signal/v1", alias="schema")
    source: str = Field(min_length=1, max_length=64)
    service: str = Field(min_length=1, max_length=64)
    environment: str = Field(min_length=1, max_length=64)
    release: str = Field(min_length=1, max_length=64)
    level: Literal["error", "warning"]
    error_type: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$", max_length=128)
    message: str = Field(min_length=1, max_length=MAX_MESSAGE)
    stack: list[Frame] = Field(default_factory=list, max_length=MAX_FRAMES)
    route: str = Field(pattern=r"^(/.*|<unmatched>)$", max_length=300)
    correlation_id: str = Field(pattern=CORRELATION_ID_PATTERN)
    occurred_at: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
    attributes: Attributes = Field(default_factory=Attributes)

    def wire(self) -> dict[str, Any]:
        """The JSON object sent in a C3 batch."""
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


def correlation_id_from(header: str | None) -> str:
    """The caller's ``X-Correlation-Id`` if it is well formed, else a fresh ``c-<6 hex>``."""
    if header is not None and _CORRELATION_ID.fullmatch(header):
        return header
    return new_correlation_id()


def new_correlation_id() -> str:
    return f"c-{secrets.token_hex(3)}"


def timestamp(moment: datetime | None = None) -> str:
    """UTC with millisecond precision and a ``Z`` suffix: ``2026-11-27T03:14:15.926Z``."""
    moment = (moment or datetime.now(UTC)).astimezone(UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def _under(path: Path, root: Path) -> str | None:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return None


def frame_file(filename: str) -> str:
    """Where a frame's code lives, without revealing the machine's directory layout.

    Application code is relative to the repository root (``src/shop/pricing.py``); installed
    packages become ``<site-packages>/<package>/...`` and the standard library ``<stdlib>/...``.
    """
    if filename.startswith("<"):  # <frozen ...>, <string>
        return filename
    path = Path(filename).resolve()
    inside_shop = _under(path, _SHOP_DIR)
    if inside_shop is not None:
        return f"src/shop/{inside_shop}"
    parts = path.parts
    for marker in ("site-packages", "dist-packages"):
        if marker in parts:
            rest = parts[len(parts) - parts[::-1].index(marker) :]
            return "/".join((f"<{marker}>", *rest))
    for stdlib in _STDLIB_DIRS:
        inside_stdlib = _under(path, stdlib)
        if inside_stdlib is not None:
            return f"<stdlib>/{inside_stdlib}"
    if _REPO_ROOT is not None:
        inside_repo = _under(path, _REPO_ROOT)
        if inside_repo is not None:
            return inside_repo
    return f"<other>/{path.name}"


def stack_of(exc: BaseException) -> list[dict[str, Any]]:
    """The innermost ``MAX_FRAMES`` frames, outermost first (Python traceback order, as C3 says).

    Only file, function and line: no locals and no source text.
    """
    frames = traceback.extract_tb(exc.__traceback__)[-MAX_FRAMES:]
    return [
        {"file": frame_file(f.filename), "function": f.name or "<unknown>", "line": f.lineno or 0}
        for f in frames
    ]


def message_of(error_type: str, text: str, hidden: Iterable[str | None]) -> str:
    """``"<error_type>: <scrubbed text>"``, at most ``MAX_MESSAGE`` characters."""
    cleaned = scrub(text, hidden)
    message = f"{error_type}: {cleaned}" if cleaned else error_type
    return message[:MAX_MESSAGE]
