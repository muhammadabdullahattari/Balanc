"""Metrics need the configured scraper token; hosted deployments without one expose nothing."""

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import SecretStr

from ledgerpilot.config import Settings
from ledgerpilot.observability.router import router
from ledgerpilot.shared.errors import DomainError


@pytest.fixture(autouse=True)
def no_railway(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("RAILWAY_PROJECT_ID", "RAILWAY_ENVIRONMENT", "RAILWAY_SERVICE_ID"):
        monkeypatch.delenv(name, raising=False)


def api(app_env: str, token: str | None) -> TestClient:
    app = FastAPI()
    app.state.settings = Settings(app_env="test").model_copy(
        update={"app_env": app_env, "metrics_token": SecretStr(token) if token else None}
    )
    app.include_router(router)

    @app.exception_handler(DomainError)
    async def refused(request: Request, error: DomainError) -> JSONResponse:
        return JSONResponse({"code": error.code}, error.status)

    return TestClient(app)


def test_hosted_without_a_token_exposes_nothing() -> None:
    assert api("production", None).get("/metrics").status_code == 404


def test_a_configured_token_is_required_everywhere() -> None:
    for env in ("production", "local"):
        client = api(env, "scrape-secret")
        assert client.get("/metrics").status_code == 404
        assert client.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 404
        good = client.get("/metrics", headers={"Authorization": "Bearer scrape-secret"})
        assert good.status_code == 200 and good.text


def test_local_without_a_token_stays_open() -> None:
    assert api("local", None).get("/metrics").status_code == 200
