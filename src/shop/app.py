"""The FastAPI application factory: ``uvicorn --factory shop.app:create_app``."""

from __future__ import annotations

from fastapi import FastAPI

from shop import __version__, errors
from shop.config import Settings, load_settings
from shop.db import Database, make_engine
from shop.routes import books, customers, health, orders


def create_app(settings: Settings | None = None, db: Database | None = None) -> FastAPI:
    settings = settings or load_settings()
    if not settings.admin_token:
        raise RuntimeError("LEAKYHULL_ADMIN_TOKEN is not set; refusing to start")
    if db is None:
        if not settings.database_url:
            raise RuntimeError("LEAKYHULL_DATABASE_URL is not set; refusing to start")
        db = Database(make_engine(settings.database_url))
    app = FastAPI(title="leakyhull shop-api", version=__version__)
    app.state.settings = settings
    app.state.db = db
    errors.install(app)
    app.include_router(health.router)
    app.include_router(books.router)
    app.include_router(customers.router)
    app.include_router(orders.router)
    return app
