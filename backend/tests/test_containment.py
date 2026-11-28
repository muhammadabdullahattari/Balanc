"""Features that are not ready for hosted use stay off there."""

from typing import get_args
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import ValidationError

from ledgerpilot.autonomous.router import router as autonomous_router
from ledgerpilot.config import Settings, UnverifiedOperation
from ledgerpilot.connectors.router import router as connectors_router
from ledgerpilot.shared.containment import operation_allowed
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.workspace.p3_automation import router as p3_router

BASE = "/businesses/{business_id}/"
GUARDED: dict[str, UnverifiedOperation] = {
    BASE + "p3/payout-reconciliation/sync-bank-feed": "bank_feed_sync",
    BASE + "p3/supplier-payments/{payment_id}/approve-and-execute": "supplier_payment_execution",
    BASE + "p3/supplier-portals/{connection_id}/sync": "supplier_portal_sync",
    BASE + "p4/disaster-recovery/drill": "disaster_recovery_drill",
    BASE + "p4/online-migrations/run": "online_migration",
    BASE + "p4/bulk-ingestion/submit": "bulk_ingestion",
    BASE + "connectors/bank-feeds/{connector_id}/sync": "connector_bank_feed_sync",
    BASE + "connectors/ecommerce/{provider}/sync": "ecommerce_sync",
    BASE + "connectors/cloud-drive/{provider}/sync": "cloud_drive_sync",
    "/webhooks/inbound-email": "inbound_email",
    "/public-uploads/{token}": "public_receipt_upload",
}
# Gates behavior inside a handler rather than a whole route.
NOT_A_ROUTE = {"shared_messaging_credentials", "quickbooks_sample_import"}
ROUTERS = (p3_router, connectors_router, autonomous_router)
HOSTED = ("demo", "staging", "production")


@pytest.fixture(autouse=True)
def no_railway(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("RAILWAY_PROJECT_ID", "RAILWAY_ENVIRONMENT", "RAILWAY_SERVICE_ID"):
        monkeypatch.delenv(name, raising=False)


def profile(app_env: str, *enabled: str) -> Settings:
    return Settings(app_env="test").model_copy(
        update={"app_env": app_env, "unverified_operations": frozenset(enabled)}
    )


def client(settings: Settings) -> TestClient:
    # No database or session factory exists here: reaching authentication or a
    # handler would fail, so a clean rejection also shows nothing could be written.
    app = FastAPI()
    app.state.settings = settings
    app.include_router(p3_router)
    app.include_router(connectors_router)
    app.include_router(autonomous_router)

    @app.exception_handler(DomainError)
    async def domain_error(request: Request, error: DomainError) -> JSONResponse:
        return JSONResponse({"error": {"code": error.code, "message": error.message}}, error.status)

    return TestClient(app, raise_server_exceptions=False)


def url(path: str) -> str:
    return path.format(
        business_id=uuid4(),
        payment_id=uuid4(),
        connection_id=uuid4(),
        connector_id=uuid4(),
        provider="shopify" if "ecommerce" in path else "dropbox",
        token="not-a-real-token",
    )


def test_every_named_operation_guards_one_route() -> None:
    assert sorted([*GUARDED.values(), *NOT_A_ROUTE]) == sorted(get_args(UnverifiedOperation))
    posts = {
        route.path
        for router in ROUTERS
        for route in router.routes
        if isinstance(route, APIRoute) and "POST" in route.methods
    }
    assert set(GUARDED) <= posts


@pytest.mark.parametrize("app_env", HOSTED)
@pytest.mark.parametrize("path", GUARDED)
def test_hosted_default_rejects_before_any_work(app_env: str, path: str) -> None:
    response = client(profile(app_env)).post(url(path), json={})
    assert response.status_code == 403, response.text
    assert response.json()["error"] == {
        "code": "ERR_FEATURE_UNAVAILABLE",
        "message": "This feature is currently unavailable. No changes were made.",
    }


@pytest.mark.parametrize("path", GUARDED)
def test_naming_an_operation_lets_only_that_route_through(path: str) -> None:
    enabled = GUARDED[path]
    api = client(profile("production", enabled))
    # Past the guard, the request fails later for lack of identity and database.
    assert "ERR_FEATURE_UNAVAILABLE" not in api.post(url(path), json={}).text
    other = next(item for item, name in GUARDED.items() if name != enabled)
    assert "ERR_FEATURE_UNAVAILABLE" in api.post(url(other), json={}).text


@pytest.mark.parametrize("app_env", ("local", "test"))
def test_local_profiles_stay_available(app_env: str) -> None:
    assert operation_allowed(profile(app_env), "bank_feed_sync")


@pytest.mark.parametrize("app_env", ("local", "test"))
def test_railway_counts_as_hosted_whatever_app_env_says(
    app_env: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAILWAY_ENVIRONMENT", "production")
    assert not operation_allowed(profile(app_env), "bank_feed_sync")
    assert operation_allowed(profile(app_env, "bank_feed_sync"), "bank_feed_sync")


def test_setting_reads_environment_and_rejects_unknown_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UNVERIFIED_OPERATIONS", '["ecommerce_sync"]')
    assert Settings(app_env="test").unverified_operations == {"ecommerce_sync"}
    monkeypatch.setenv("UNVERIFIED_OPERATIONS", '["everything"]')
    with pytest.raises(ValidationError):
        Settings(app_env="test")
