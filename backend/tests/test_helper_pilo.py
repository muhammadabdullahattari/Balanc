"""Tests for Pilo — LedgerPilot's read-only whole-app guide."""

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


def test_knowledge_covers_whole_app_and_never_lets_overview_hijack_features() -> None:
    assert len(HELP_ARTICLES) >= 35

    # Asking about adding a bank account while on Overview ("/") MUST return Chart of Accounts,
    # never Overview's generic navigation steps.
    bank_acct_hits = search_help("How do I add a bank account?", current_route="/")
    assert bank_acct_hits
    assert bank_acct_hits[0][0].id == "accounts"

    stmt_hits = search_help("How do I import a bank statement?", current_route="/")
    assert stmt_hits
    assert stmt_hits[0][0].id == "banking"

    loan_hits = search_help("How do I record a loan receivable?", current_route="/")
    assert loan_hits and loan_hits[0][0].id == "loans"

    po_hits = search_help("How do I check a bill against a purchase order?", current_route="/")
    assert po_hits and po_hits[0][0].id == "purchase-orders"

    project_hits = search_help("How do I track job profitability per project?", current_route="/")
    assert project_hits and project_hits[0][0].id == "projects"

    prepaid_hits = search_help(
        "How do I spread an annual insurance prepaid expense?", current_route="/"
    )
    assert prepaid_hits and prepaid_hits[0][0].id == "prepaids"

    supplier_hits = search_help("How do I approve a supplier payment?", current_route="/")
    assert supplier_hits and supplier_hits[0][0].id == "supplier-payments"

    roman_urdu_hits = search_help("bhasha ya urdu language kaise badlein?", current_route="/")
    assert roman_urdu_hits and roman_urdu_hits[0][0].id == "settings-team-billing-language"

    # Explicit "this page" asks still boost the active page.
    route_hits = search_help("what can I do on this page", current_route="/banking")
    assert route_hits and route_hits[0][0].route == "/banking"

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
        assert sugg_body["quick_tour_title"] == "Supplier Payments"
        assert len(sugg_body["suggestions"]) >= 2
        assert len(sugg_body["quick_tour"]) >= 3

        # Asking about adding a bank account from "/" returns Accounts steps + tour (NOT Overview!)
        ask_bank = client.post(
            f"/api/v1/businesses/{biz_id}/helper/ask",
            json={
                "question": "How do I add a bank account?",
                "current_route": "/",
                "locale": "en",
            },
        )
        assert ask_bank.status_code == 200
        bank_body = ask_bank.json()
        assert bank_body["tour_title"] == "Chart of Accounts"
        assert any(t["target"] == "accounts-new-btn" for t in bank_body["tour"])
        assert all(t["target"] != "nav-language-select" for t in bank_body["tour"])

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
        assert body["mood"] == "happy"
        assert body["tour_title"] == "Supplier Payments"
        assert any("Supplier Payments" in s for s in body["sources"])
        assert len(body["steps"]) >= 3
        assert any(link["route"] == "/supplier-payments" for link in body["links"])
        assert len(body["tour"]) >= 3


def test_helper_uses_llm_selected_primary_article_for_steps_and_tour() -> None:
    helper_router._RATE_BUCKETS.clear()
    app = _make_test_app(app_env="test")
    biz_id = uuid4()

    fake_gen = SimpleNamespace(
        structured={
            "answer": "Go to Accounts and click New account, then pick Asset → Bank.",
            "primary_article_id": "accounts",
        },
        fallback_used=False,
    )

    with (
        patch.object(helper_router, "authorize", return_value=SimpleNamespace(role="owner")),
        patch.object(helper_router.GroqModelAdapter, "generate_structured", return_value=fake_gen),
        TestClient(app) as client,
    ):
        res = client.post(
            f"/api/v1/businesses/{biz_id}/helper/ask",
            json={
                "question": "Where do I set up my bank?",
                "current_route": "/",
                "locale": "en",
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["used_llm"] is True
        assert body["tour_title"] == "Chart of Accounts"
        assert any(link["route"] == "/accounts" for link in body["links"])
        assert any(step["target"] == "accounts-new-btn" for step in body["tour"])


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
