"""Liveness."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

router = APIRouter()


@router.get("/healthz")
def healthz(request: Request) -> dict[str, Any]:
    settings = request.app.state.settings
    # The signal reporter arrives in M8; until then nothing is queued or sent.
    return {
        "status": "ok",
        "release": settings.release,
        "signals": {"enabled": False, "queued": 0, "sent": 0, "dropped": 0},
    }
