"""HTTP routes, one module per resource."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request

from shop.db import Database


def get_db(request: Request) -> Database:
    db: Database = request.app.state.db
    return db


DbDep = Annotated[Database, Depends(get_db)]
