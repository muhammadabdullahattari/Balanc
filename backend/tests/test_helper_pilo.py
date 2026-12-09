"""Tests for Pilo — LedgerPilot's read-only animated app guide."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from ledgerpilot.config import Settings
from ledgerpilot.helper import router as helper_router
from ledgerpilot.helper.knowledge import (
    HELP_ARTICLES,
    search_help,
    suggestions_for_route,
)
from ledgerpilot.identity.dependencies import db_session, principal
from ledgerpilot.shared.errors import DomainError


def _make_test_app(*, app_env: str = "test") -> FastAPI:
    app = FastAPI()
    app.state.settings = Settings(_env_file=None, app_env=app_env)

    @app.exception_handler(DomainError)
    async def _on_domain_error(_request: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status,
            content={"error": {"code": exc.code, "message": exc.message}},
        )

    app.include_router(helper_router.router, prefix="/api/v1")

    actor_id = uuid4()
    app.dependency_overrides[db_session] = lambda: object()
    app.dependency_overrides[principal] = lambda: SimpleNamespace(
        user=SimpleNamespace(id=actor_id, email="owner@example.com"),
    )
    return app


def test_knowledge_search_matches_english_and_multilingual_queries() -> None:
    assert len(HELP_ARTICLES) >= 15

    supplier_hits = search_help("How do I approve a supplier payment?", current_route="/")
    assert supplier_hits
    assert supplier_hits[0][0].id == "supplier-payments"

    roman_urdu_hits = search_help("bhasha ya urdu language kaise badlein?", current_route="/")
    assert roman_urdu_hits
    assert roman_urdu_hits[0][0].id == "settings-team-billing-language"

    route_hits = search_help("what can I do here", current_route="/banking")
    assert route_hits
    assert route_hits[0][0].route == "/banking"

    unknown_hits = search_help("quantum teleportation recipe", current_route="/unknown")
    assert unknown_hits == []


def test_suggestions_for_route_returns_contextual_prompts() -> None:
    banking_qs = suggestions_for_route("/banking")
    assert len(banking_qs) >= 2
    assert any("statement" in q.lower() or "bank" in q.lower() for q in banking_qs)

    fallback_qs = suggestions_for_route("/nonexistent-route")
    assert len(fallback_qs) >= 2


def test_helper_suggestions_and_ask_endpoints() -> None:
    helper_router._RATE_BUCKETS.clear()
    app = _make_test_app(app_env="test")
    biz_id = uuid4()

    with (
        patch.object(helper_router, "authorize", return_value=SimpleNamespace(role="owner")),
        TestClient(app) as client,
    ):
        sugg = client.get(
            f"/api/v1/businesses/{biz_id}/helper/suggestions",
            params={"route": "/supplier-payments"},
        )
        assert sugg.status_code == 200
        sugg_body = sugg.json()
        assert sugg_body["route"] == "/supplier-payments"
        assert len(sugg_body["suggestions"]) >= 2
        assert len(sugg_body["quick_tour"]) >= 2

        ask = client.post(
            f"/api/v1/businesses/{biz_id}/helper/ask",
            json={
                "question": "How do I pay a supplier?",
                "current_route": "/",
                "locale": "en",
            },
        )
        assert ask.status_code == 200
        body = ask.json()
        assert body["grounded"] is True
        assert body["used_llm"] is False
        assert body["mood"] in {"happy", "talking"}
        assert any("Supplier Payments" in s for s in body["sources"])
        assert len(body["steps"]) >= 3
        assert any(link["route"] == "/supplier-payments" for link in body["links"])
        assert len(body["tour"]) >= 2


def test_helper_unknown_question_returns_confused_mood() -> None:
    helper_router._RATE_BUCKETS.clear()
    app = _make_test_app(app_env="test")
    biz_id = uuid4()

    with (
        patch.object(helper_router, "authorize", return_value=SimpleNamespace(role="viewer")),
        TestClient(app) as client,
    ):
        res = client.post(
            f"/api/v1/businesses/{biz_id}/helper/ask",
            json={
                "question": "zzqxy unknown feature frobnicate",
                "current_route": "/unmapped",
                "locale": "en",
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["mood"] == "confused"
        assert body["grounded"] is False


def test_helper_surfaces_hosted_note_for_supplier_portal_sync() -> None:
    helper_router._RATE_BUCKETS.clear()
    app = _make_test_app(app_env="test")
    biz_id = uuid4()

    with (
        patch.object(helper_router, "authorize", return_value=SimpleNamespace(role="owner")),
        patch.object(helper_router, "is_hosted", return_value=True),
        patch.object(helper_router, "operation_allowed", return_value=False),
        TestClient(app) as client,
    ):
        res = client.post(
            f"/api/v1/businesses/{biz_id}/helper/ask",
            json={
                "question": "How do I fetch invoices from a supplier portal?",
                "current_route": "/supplier-portals",
                "locale": "en",
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert "self-hosted" in body["answer"].lower() or "hosted" in body["answer"].lower()


def test_helper_rate_limit_blocks_excess_requests() -> None:
    helper_router._RATE_BUCKETS.clear()
    app = _make_test_app(app_env="test")
    biz_id = uuid4()

    with (
        patch.object(helper_router, "authorize", return_value=SimpleNamespace(role="owner")),
        patch.object(helper_router, "_RATE_LIMIT_MAX", 2),
        TestClient(app) as client,
    ):
        for _ in range(2):
            ok = client.post(
                f"/api/v1/businesses/{biz_id}/helper/ask",
                json={"question": "How do I create an invoice?", "current_route": "/sales"},
            )
            assert ok.status_code == 200

        blocked = client.post(
            f"/api/v1/businesses/{biz_id}/helper/ask",
            json={"question": "How do I create an invoice?", "current_route": "/sales"},
        )
        assert blocked.status_code == 429
