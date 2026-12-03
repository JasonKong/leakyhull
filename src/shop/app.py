"""The FastAPI application factory: ``uvicorn --factory shop.app:create_app``."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.types import ASGIApp

from shop import __version__, errors
from shop.config import Settings, load_settings
from shop.db import Database, make_engine
from shop.reporter import Reporter, SignalMiddleware
from shop.routes import books, customers, health, orders


class ShopAPI(FastAPI):
    """FastAPI with the signal middleware outermost, around Starlette's own error handling."""

    def build_middleware_stack(self) -> ASGIApp:
        return SignalMiddleware(
            super().build_middleware_stack(), reporter=self.state.reporter, routes=self.routes
        )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    reporter: Reporter = app.state.reporter
    reporter.start()
    try:
        yield
    finally:
        reporter.close()  # flushes for at most two seconds (LH-SIG-9)


def create_app(
    settings: Settings | None = None,
    db: Database | None = None,
    reporter: Reporter | None = None,
) -> FastAPI:
    settings = settings or load_settings()
    if not settings.admin_token:
        raise RuntimeError("LEAKYHULL_ADMIN_TOKEN is not set; refusing to start")
    if db is None:
        if not settings.database_url:
            raise RuntimeError("LEAKYHULL_DATABASE_URL is not set; refusing to start")
        db = Database(make_engine(settings.database_url))
    app = ShopAPI(title="leakyhull shop-api", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.db = db
    app.state.reporter = reporter or Reporter.from_settings(settings)
    errors.install(app)
    app.include_router(health.router)
    app.include_router(books.router)
    app.include_router(customers.router)
    app.include_router(orders.router)
    return app
