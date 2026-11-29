"""The website can show plans and prices without an account, and nothing more."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from ledgerpilot.provider_integrations import PUBLIC_PLAN_FIELDS, YEARLY_PLANS, router


def test_plans_are_public_and_limited_to_marketing_fields() -> None:
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    reply = TestClient(app).get("/api/v1/public/plans")
    assert reply.status_code == 200
    plans = reply.json()["plans"]
    assert [p["id"] for p in plans] == [p["id"] for p in YEARLY_PLANS]
    assert all(set(p) == set(PUBLIC_PLAN_FIELDS) for p in plans)
    assert plans[0]["price_display"] == YEARLY_PLANS[0]["price_display"]
