"""Customer routes."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError

from shop import customers
from shop.errors import domain_error, is_unique_violation
from shop.routes import DbDep

router = APIRouter()


class CustomerCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=254)


class CustomerOut(BaseModel):
    id: int
    email: str
    created_at: datetime


def customer_out(customer: customers.CustomerRow) -> dict[str, Any]:
    return CustomerOut.model_validate(customer, from_attributes=True).model_dump(mode="json")


@router.post("/customers", status_code=201)
def create_customer(payload: CustomerCreate, db: DbDep) -> dict[str, Any]:
    try:
        email = customers.normalise_email(payload.email)
    except ValueError as exc:
        raise domain_error(422, "invalid_email", "email is not an email address") from exc
    try:
        with db.transaction() as conn:
            customer = customers.create_customer(conn, email)
    except IntegrityError as exc:
        if is_unique_violation(exc):
            raise domain_error(409, "email_taken", "a customer with this email exists") from exc
        raise
    return customer_out(customer)


@router.get("/customers/{customer_id}")
def get_customer(customer_id: int, db: DbDep) -> dict[str, Any]:
    with db.transaction() as conn:
        customer = customers.get_customer(conn, customer_id)
    if customer is None:
        raise domain_error(404, "customer_not_found", f"customer {customer_id} does not exist")
    return customer_out(customer)
