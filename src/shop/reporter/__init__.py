"""The signal reporter: unhandled exceptions become C3 signal events (design 06, section 9).

It uses only the standard library, Pydantic and httpx, and nothing from any Seaworthy package
(LH-ARC-1): it speaks contract C3 on the wire with its own model.
"""

from shop.reporter.client import Reporter
from shop.reporter.middleware import SignalMiddleware

__all__ = ["Reporter", "SignalMiddleware"]
