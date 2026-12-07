"""Unit & LangGraph execution tests for the 2-Way WhatsApp Finance Agent."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from ledgerpilot.ai.adapter import ModelGenerationResult
from ledgerpilot.config import Settings
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.workspace import whatsapp_agent_graph as wag


def test_resolve_date_range_handles_natural_periods() -> None:
    today = date(2026, 12, 8)
    s, e, lbl = wag.resolve_date_range(
        today=today, message_text="What was the net profit in last month."
    )
    assert (s, e, lbl) == (date(2026, 11, 1), date(2026, 11, 30), "November 2026")

    s2, e2, lbl2 = wag.resolve_date_range(today=today, message_text="Show revenue this year")
    assert (s2, e2, lbl2) == (date(2026, 1, 1), today, "2026 YTD")

    s3, e3, lbl3 = wag.resolve_date_range(today=today, message_text="How were expenses in October?")
    assert (s3, e3, lbl3) == (date(2026, 10, 1), date(2026, 10, 31), "October 2026")

    s4, e4, lbl4 = wag.resolve_date_range(today=today, period_key="last_quarter")
    assert (s4, e4, lbl4) == (date(2026, 7, 1), date(2026, 9, 30), "Q3 2026")


def test_fallback_classifier_routes_questions_drafts_notes_and_approvals() -> None:
    known = ["Balanc Test Customer LLC", "K-Electric"]

    q1 = wag._fallback_classify("What was the net profit in last month.", known)
    assert q1["intent"] == "workspace_query"
    assert "profit_loss" in q1["tools"]

    q2 = wag._fallback_classify("Who owes me money?", known)
    assert q2["intent"] == "workspace_query"
    assert "receivables" in q2["tools"]

    q3 = wag._fallback_classify("APPROVE", known)
    assert q3["intent"] == "approval_prompt"

    q4 = wag._fallback_classify("NOTE Paid for March electricity bill", known)
    assert q4["intent"] == "clarification_note"

    q5 = wag._fallback_classify(
        "Create draft invoice for Balanc Test Customer LLC for PKR 25,000 consulting", known
    )
    assert q5["intent"] == "create_draft"
    assert q5["draft"]["kind"] == "invoice"
    assert q5["draft"]["party_name"] == "Balanc Test Customer LLC"
    assert q5["draft"]["amount"] == "25000"

    q6 = wag._fallback_classify("Create draft bill for K-Electric for 18500 electricity", known)
    assert q6["intent"] == "create_draft"
    assert q6["draft"]["kind"] == "bill"
    assert q6["draft"]["party_name"] == "K-Electric"
    assert q6["draft"]["amount"] == "18500"


class _FakeAdapter:
    def __init__(self, reply_text: str, *, fallback_used: bool = False) -> None:
        self._reply = reply_text
        self._fallback = fallback_used

    def draft_json(self, **_kwargs: Any) -> tuple[dict[str, Any], ModelGenerationResult]:
        raise wag.AIModelError("ERR_TEST", "Force deterministic router in test")

    def generate_structured(
        self,
        *,
        feature_id: str,
        system_prompt: str,
        user_prompt: str,
        fallback_payload: dict[str, Any],
    ) -> ModelGenerationResult:
        structured = fallback_payload if self._fallback else {"reply": self._reply}
        return ModelGenerationResult(
            provider="fake",
            model_name="fake-model",
            content="{}",
            structured=structured,
            prompt_tokens=10,
            completion_tokens=10,
            total_tokens=20,
            latency_ms=5,
            estimated_cost_usd=Decimal("0"),
            fallback_used=self._fallback,
        )


def _patch_common(monkeypatch: pytest.MonkeyPatch, bid: UUID) -> None:
    biz = SimpleNamespace(
        id=bid,
        name="The car shop",
        currency="PKR",
        basis="accrual",
        timezone="Asia/Karachi",
    )
    monkeypatch.setattr(wag, "get_business", lambda _db, _bid: biz)
    monkeypatch.setattr(wag, "business_today", lambda _biz: date(2026, 12, 8))
    monkeypatch.setattr(wag, "_verify_rls_scope", lambda _db, _bid: None)
    monkeypatch.setattr(
        wag, "_load_known_party_names", lambda _db, _bid: ["Balanc Test Customer LLC"]
    )
    monkeypatch.setattr(wag, "authorize", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(wag, "record", lambda *_args, **_kwargs: None)


def test_langgraph_profit_loss_query_and_numeric_hallucination_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bid, uid = uuid4(), uuid4()
    _patch_common(monkeypatch, bid)
    monkeypatch.setattr(
        wag,
        "_query_profit_loss_summary",
        lambda *_args, **_kwargs: {
            "period_label": "November 2026",
            "start_date": "2026-11-01",
            "end_date": "2026-11-30",
            "basis": "accrual",
            "income": "0.00",
            "expense": "0.00",
            "net_profit": "0.00",
            "top_income": [],
            "top_expenses": [],
            "alternate_period": {
                "period_label": "2026 YTD",
                "income": "45000.00",
                "expense": "12000.00",
                "net_profit": "33000.00",
            },
        },
    )
    settings = Settings(_env_file=None, app_env="test")
    principal = SimpleNamespace(user=SimpleNamespace(id=uid))

    # 1. Valid LLM wording using only verified numbers passes the guard
    good_adapter = _FakeAdapter(
        "In November 2026, net profit was PKR 0.00 (no entries posted). "
        "For 2026 YTD, revenue is PKR 45,000.00, expenses PKR 12,000.00, "
        "and net profit PKR 33,000.00."
    )
    res_good = wag.run_whatsapp_langgraph_agent(
        None,  # type: ignore[arg-type]
        settings,
        business_id=bid,
        user_id=uid,
        from_phone="+923412685261",
        locale="en",
        message_text="What was the net profit in last month.",
        actor_principal=principal,  # type: ignore[arg-type]
        adapter=good_adapter,  # type: ignore[arg-type]
    )
    assert res_good["intent"] == "ai_workspace_query"
    assert res_good["extra_meta"]["llm_formatted"] is True
    assert "33,000.00" in res_good["reply_text"]

    # 2. Hallucinated LLM figure (999,999.00) is rejected and falls back to exact ledger reply
    bad_adapter = _FakeAdapter("Your net profit last month was PKR 999,999.00!")
    res_bad = wag.run_whatsapp_langgraph_agent(
        None,  # type: ignore[arg-type]
        settings,
        business_id=bid,
        user_id=uid,
        from_phone="+923412685261",
        locale="en",
        message_text="What was the net profit in last month.",
        actor_principal=principal,  # type: ignore[arg-type]
        adapter=bad_adapter,  # type: ignore[arg-type]
    )
    assert res_bad["extra_meta"]["llm_formatted"] is False
    assert "999,999" not in res_bad["reply_text"]
    assert "33,000.00" in res_bad["reply_text"]


def test_langgraph_draft_creation_and_approve_prompt_and_role_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bid, uid = uuid4(), uuid4()
    _patch_common(monkeypatch, bid)
    created_calls: list[dict[str, Any]] = []
    draft_uuid = uuid4()

    def fake_insert(**kwargs: Any) -> UUID:
        created_calls.append(kwargs)
        return draft_uuid

    monkeypatch.setattr(wag, "_match_existing_party", lambda _db, _bid, raw, _role: raw)
    monkeypatch.setattr(wag, "_insert_document_create_draft", fake_insert)
    monkeypatch.setattr(
        wag,
        "_query_pending_work",
        lambda _db, _bid: {
            "pending_drafts": 1,
            "unmatched_bank_rows": 0,
            "pending_payment_runs": 1,
            "payment_runs": [
                {
                    "id_prefix": "a1b2c3d4",
                    "name": "Weekly Vendor Batch",
                    "amount": "15000.00",
                    "currency": "PKR",
                }
            ],
        },
    )
    settings = Settings(_env_file=None, app_env="test")
    principal = SimpleNamespace(user=SimpleNamespace(id=uid))

    # 1. Text-to-draft invoice creates a reviewable draft (never auto-posted)
    res_draft = wag.run_whatsapp_langgraph_agent(
        None,  # type: ignore[arg-type]
        settings,
        business_id=bid,
        user_id=uid,
        from_phone="+923412685261",
        locale="en",
        message_text="Create draft invoice for Balanc Test Customer LLC for PKR 25,000 consulting",
        actor_principal=principal,  # type: ignore[arg-type]
        adapter=_FakeAdapter("", fallback_used=True),  # type: ignore[arg-type]
    )
    assert res_draft["intent"] == "draft_invoice_created"
    assert res_draft["linked_entity_id"] == draft_uuid
    assert len(created_calls) == 1
    assert created_calls[0]["kind"] == "invoice"
    assert created_calls[0]["party_name"] == "Balanc Test Customer LLC"
    assert created_calls[0]["total_amount"] == Decimal("25000.00")
    assert "Draft review" in res_draft["reply_text"]

    # 2. Bare "APPROVE" lists pending runs instead of saving a comment
    res_app = wag.run_whatsapp_langgraph_agent(
        None,  # type: ignore[arg-type]
        settings,
        business_id=bid,
        user_id=uid,
        from_phone="+923412685261",
        locale="en",
        message_text="APPROVE",
        actor_principal=principal,  # type: ignore[arg-type]
        adapter=_FakeAdapter("", fallback_used=True),  # type: ignore[arg-type]
    )
    assert res_app["intent"] == "payment_approval_2fa"
    assert "Weekly Vendor Batch" in res_app["reply_text"]
    assert "APPROVE <6-digit" in res_app["reply_text"]

    # 3. Unauthorized role (e.g. reviewer) gets a polite denial instead of an exception
    def deny(*_args: Any, **_kwargs: Any) -> None:
        raise DomainError("ERR_FORBIDDEN", "Only owner, accountant, or bookkeeper can draft.", 403)

    monkeypatch.setattr(wag, "authorize", deny)
    res_denied = wag.run_whatsapp_langgraph_agent(
        None,  # type: ignore[arg-type]
        settings,
        business_id=bid,
        user_id=uid,
        from_phone="+923412685261",
        locale="en",
        message_text="Create draft invoice for Balanc Test Customer LLC for 5000",
        actor_principal=principal,  # type: ignore[arg-type]
        adapter=_FakeAdapter("", fallback_used=True),  # type: ignore[arg-type]
    )
    assert res_denied["intent"] == "draft_create_denied"
    assert res_denied["status"] == "rejected_policy"
