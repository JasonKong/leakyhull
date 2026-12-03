"""Scrubbing of personal data and secrets from signal messages (design 06, section 9.2).

Only exception messages pass through here: request bodies, headers, cookies, query parameters and
local variables are never read. Short identifiers such as ``'price_cents'`` survive, so messages
stay useful for grouping.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable

# Applied in this order. Secrets go first so no later pattern splits one; a query string goes
# before the patterns that would otherwise replace parts of it; UUIDs before the token rule,
# which would swallow them; tokens before digit runs, so a long token is replaced whole.
_QUERY = re.compile(r"(?<=[\w/.\-])\?[^\s'\"<>#]*=[^\s'\"<>#]*")
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")
_BEARER = re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=\-]+", re.IGNORECASE)
_SK = re.compile(r"\bsk-[A-Za-z0-9_\-]+")
_UUID = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_IPV6_CANDIDATE = re.compile(r"(?<![\w:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![\w:])")
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
_TOKEN = re.compile(r"[A-Za-z0-9_\-]{24,}")
_DIGITS = re.compile(r"\d{6,}")


def _ip_or_text(match: re.Match[str]) -> str:
    try:
        ipaddress.ip_address(match.group(0))
    except ValueError:
        return match.group(0)
    return "<ip>"


def scrub(text: str, secrets: Iterable[str | None] = ()) -> str:
    """Replace personal data, tokens and the configured secret values in ``text``."""
    for secret in sorted({s for s in secrets if s}, key=len, reverse=True):
        text = text.replace(secret, "<secret>")
    text = _QUERY.sub("?<query>", text)
    text = _EMAIL.sub("<email>", text)
    text = _BEARER.sub("<token>", text)
    text = _SK.sub("<token>", text)
    text = _UUID.sub("<uuid>", text)
    text = _IPV6_CANDIDATE.sub(_ip_or_text, text)
    text = _IPV4.sub(_ip_or_text, text)
    text = _TOKEN.sub("<token>", text)
    return _DIGITS.sub("<number>", text)
