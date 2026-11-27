"""The admin token that guards catalogue writes. The token value is never logged."""

from __future__ import annotations

import hmac
from typing import Annotated

from fastapi import Header, Request

from shop.errors import domain_error


def require_admin(request: Request, x_admin_token: Annotated[str | None, Header()] = None) -> None:
    expected: str = request.app.state.settings.admin_token
    if x_admin_token is None:
        raise domain_error(401, "missing_admin_token", "X-Admin-Token header is required")
    if not hmac.compare_digest(x_admin_token.encode(), expected.encode()):
        raise domain_error(403, "invalid_admin_token", "X-Admin-Token is not valid")
