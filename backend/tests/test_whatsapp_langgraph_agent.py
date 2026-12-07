"""Unit & LangGraph execution tests for the 2-Way WhatsApp Finance Agent."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from ledgerpilot.ai.adapter import GroqModelAdapter, ModelGenerationResult, _text_only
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


def test_fallback_classifier_routes_questions_focus_docs_drafts_notes_and_approvals() -> None:
    known = ["Balanc Test Customer LLC", "K-Electric", "Hall Properties"]

    q1 = wag._fallback_classify("What was the net profit in last month.", known)
    assert q1["intent"] == "workspace_query"
    assert "profit_loss" in q1["tools"]

    q2 = wag._fallback_classify("Who owes me the most?", known)
    assert q2["intent"] == "workspace_query"
    assert "receivables" in q2["tools"]
    assert q2["query_focus"] == "highest"

    q_high_bill = wag._fallback_classify("Which is the highest bill due", known)
    assert q_high_bill["intent"] == "workspace_query"
    assert q_high_bill["tools"] == ["payables"]
    assert q_high_bill["query_focus"] == "highest"

    q_doc = wag._fallback_classify("What is the status of #BILL-QB-24?", known)
    assert "document_lookup" in q_doc["tools"]
    assert q_doc["document_query"] == "BILL-QB-24"

    q_followup = wag._fallback_classify(
        "What about the second highest?",
        known,
        history=[
            {
                "user": "Which is the highest bill due",
                "assistant": "Highest open bill is #BILL-QB-1 from Brosnahan Insurance Agency.",
            }
        ],
    )
    assert q_followup["tools"] == ["payables"]
    assert q_followup["query_focus"] == "second_highest"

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
    """Enforces the same `text_fields` contract as `GroqModelAdapter.generate_structured`."""

    def __init__(
        self,
        replies: str | list[str],
        *,
        fallback_used: bool = False,
    ) -> None:
        self._replies = [replies] if isinstance(replies, str) else list(replies)
        self._fallback = fallback_used
        self.calls: list[dict[str, Any]] = []

    def draft_json(self, **_kwargs: Any) -> tuple[dict[str, Any], ModelGenerationResult]:
        raise wag.AIModelError("ERR_TEST", "Force deterministic router in test")

    def generate_structured(
        self,
        *,
        feature_id: str,
        system_prompt: str,
        user_prompt: str,
        fallback_payload: dict[str, Any],
        text_fields: frozenset[str] = frozenset(),
    ) -> ModelGenerationResult:
        idx = min(len(self.calls), max(0, len(self._replies) - 1))
        reply = self._replies[idx] if self._replies else ""
        self.calls.append(
            {
                "feature_id": feature_id,
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "text_fields": text_fields,
            }
        )
        if self._fallback:
            structured = dict(fallback_payload)
        else:
            structured = {**fallback_payload, **_text_only({"reply": reply}, text_fields)}
        return ModelGenerationResult(
            provider="fake",
            model_name="fake-model",
            content=json.dumps(structured),
            structured=structured,
            prompt_tokens=10,
            completion_tokens=10,
            total_tokens=20,
            latency_ms=5,
            estimated_cost_usd=Decimal("0"),
            fallback_used=self._fallback,
        )


def _sample_payables() -> dict[str, Any]:
    bill1 = {
        "number": "BILL-QB-1",
        "party_name": "Brosnahan Insurance Agency",
        "outstanding": "2000.00",
        "due_date": "2026-11-03",
        "days_overdue": 35,
        "days_until_due": 0,
        "is_overdue": True,
        "bucket": "31-60",
    }
    bill2 = {
        "number": "BILL-QB-24",
        "party_name": "Hall Properties",
        "outstanding": "900.00",
        "due_date": "2026-11-24",
        "days_overdue": 14,
        "days_until_due": 0,
        "is_overdue": True,
        "bucket": "1-30",
    }
    bill3 = {
        "number": "BT2-BILL-002",
        "party_name": "Balanc Test Fiber & Office Supply",
        "outstanding": "640.00",
        "due_date": "2026-12-16",
        "days_overdue": 0,
        "days_until_due": 8,
        "is_overdue": False,
        "bucket": "current",
    }
    return {
        "as_of": "2026-12-08",
        "total_open": "7207.17",
        "open_count": 17,
        "overdue_count": 14,
        "not_overdue_count": 3,
        "overdue_total": "6100.00",
        "upcoming_total": "1107.17",
        "highest_item": bill1,
        "second_highest_item": bill2,
        "lowest_item": bill3,
        "most_overdue_item": bill1,
        "next_due_item": bill3,
        "due_within_7_days_count": 0,
        "due_within_7_days": [],
        "highest_party": {
            "party_name": "Brosnahan Insurance Agency",
            "total_open": "2000.00",
            "overdue_total": "2000.00",
            "doc_count": 1,
            "overdue_count": 1,
        },
        "by_party": [
            {
                "party_name": "Brosnahan Insurance Agency",
                "total_open": "2000.00",
                "overdue_total": "2000.00",
                "doc_count": 1,
                "overdue_count": 1,
            },
            {
                "party_name": "Hall Properties",
                "total_open": "900.00",
                "overdue_total": "900.00",
                "doc_count": 1,
                "overdue_count": 1,
            },
        ],
        "top_items": [bill1, bill2, bill3],
        "items": [bill1, bill2, bill3],
    }


def _patch_common(
    monkeypatch: pytest.MonkeyPatch,
    bid: UUID,
    *,
    history: list[dict[str, str]] | None = None,
) -> None:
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
        wag, "_load_conversation_history", lambda _db, _bid, _fp: list(history or [])
    )
    monkeypatch.setattr(
        wag,
        "_load_known_party_names",
        lambda _db, _bid: [
            "Balanc Test Customer LLC",
            "Brosnahan Insurance Agency",
            "Hall Properties",
        ],
    )
    monkeypatch.setattr(wag, "authorize", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(wag, "record", lambda *_args, **_kwargs: None)


def test_real_groq_adapter_returns_direct_highest_bill_answer_and_parses_think_fences(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifies real GroqModelAdapter keeps `reply` via text_fields and parses think/fenced JSON."""
    bid, uid = uuid4(), uuid4()
    _patch_common(monkeypatch, bid)
    monkeypatch.setattr(wag, "_query_aging_summary", lambda *_a, **_kw: _sample_payables())

    call_count = 0

    def fake_groq_http(req: Any, _timeout: float) -> tuple[int, dict[str, str], bytes]:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            # Router call (draft_json)
            router_json = json.dumps(
                {
                    "intent": "workspace_query",
                    "tools": ["payables"],
                    "query_focus": "highest",
                    "period": "this_month",
                    "party_query": "",
                    "document_query": "",
                    "draft": None,
                }
            )
            body = {"choices": [{"message": {"content": router_json}}], "usage": {}}
            return 200, {}, json.dumps(body).encode("utf-8")
        # Composer call (generate_structured) wrapped in <think> + ```json fence
        fenced = (
            "<think>Pick highest_item directly.</think>\n"
            "```json\n"
            '{"reply": "Your highest bill due is *#BILL-QB-1* from *Brosnahan Insurance Agency* '
            'for *PKR 2,000.00* (due 2026-11-03, 35 days overdue)."}\n'
            "```"
        )
        body = {"choices": [{"message": {"content": fenced}}], "usage": {}}
        return 200, {}, json.dumps(body).encode("utf-8")

    live_settings = Settings(
        _env_file=None,
        app_env="local",
        groq_api_key=SecretStr("gsk_test_whatsapp_langgraph"),
        ai_max_retries=0,
    )
    real_adapter = GroqModelAdapter(
        live_settings,
        http_sender=fake_groq_http,
        sleep_fn=lambda _d: None,
        force_live_in_test=True,
    )
    principal = SimpleNamespace(user=SimpleNamespace(id=uid))

    res = wag.run_whatsapp_langgraph_agent(
        None,  # type: ignore[arg-type]
        live_settings,
        business_id=bid,
        user_id=uid,
        from_phone="+923412685261",
        locale="en",
        message_text="Which is the highest bill due",
        actor_principal=principal,  # type: ignore[arg-type]
        adapter=real_adapter,
    )
    assert res["intent"] == "ai_workspace_query"
    assert res["extra_meta"]["llm_formatted"] is True
    assert res["extra_meta"]["query_focus"] == "highest"
    assert res["extra_meta"]["compose_attempts"] == 1
    assert "BILL-QB-1" in res["reply_text"]
    assert "Brosnahan Insurance Agency" in res["reply_text"]
    assert "2,000.00" in res["reply_text"]
    assert "35 days overdue" in res["reply_text"]
    # Must NOT dump the unrelated 5-bill generic list
    assert "Hall Properties" not in res["reply_text"]
    assert "BT2-BILL-002" not in res["reply_text"]


def test_langgraph_verify_reply_self_corrects_on_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Attempt 1 hallucinates -> verify_reply routes back to compose_reply -> Attempt 2 passes."""
    bid, uid = uuid4(), uuid4()
    _patch_common(monkeypatch, bid)
    monkeypatch.setattr(wag, "_query_aging_summary", lambda *_a, **_kw: _sample_payables())

    settings = Settings(_env_file=None, app_env="test")
    principal = SimpleNamespace(user=SimpleNamespace(id=uid))
    retrying_adapter = _FakeAdapter(
        [
            "Your highest bill due is #BILL-QB-1 for PKR 999,999.00!",
            "Your highest bill due is *#BILL-QB-1* from *Brosnahan Insurance Agency* "
            "for *PKR 2,000.00* (due 2026-11-03, 35 days overdue).",
        ]
    )

    res = wag.run_whatsapp_langgraph_agent(
        None,  # type: ignore[arg-type]
        settings,
        business_id=bid,
        user_id=uid,
        from_phone="+923412685261",
        locale="en",
        message_text="Which is the highest bill due",
        actor_principal=principal,  # type: ignore[arg-type]
        adapter=retrying_adapter,  # type: ignore[arg-type]
    )
    assert len(retrying_adapter.calls) == 2
    assert "CORRECTION REQUIRED" in retrying_adapter.calls[1]["system_prompt"]
    assert "999,999.00" in retrying_adapter.calls[1]["system_prompt"]
    assert res["extra_meta"]["llm_formatted"] is True
    assert res["extra_meta"]["compose_attempts"] == 2
    assert "2,000.00" in res["reply_text"]
    assert "999,999" not in res["reply_text"]


def test_langgraph_followup_uses_conversation_memory_and_focused_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bid, uid = uuid4(), uuid4()
    _patch_common(
        monkeypatch,
        bid,
        history=[
            {
                "user": "Which is the highest bill due",
                "assistant": (
                    "Your highest open bill is #BILL-QB-1 from Brosnahan Insurance Agency."
                ),
            }
        ],
    )
    monkeypatch.setattr(wag, "_query_aging_summary", lambda *_a, **_kw: _sample_payables())
    settings = Settings(_env_file=None, app_env="test")
    principal = SimpleNamespace(user=SimpleNamespace(id=uid))

    # Even with LLM offline (fallback_used=True), question-aware fallback answers directly!
    res = wag.run_whatsapp_langgraph_agent(
        None,  # type: ignore[arg-type]
        settings,
        business_id=bid,
        user_id=uid,
        from_phone="+923412685261",
        locale="en",
        message_text="What about the second highest?",
        actor_principal=principal,  # type: ignore[arg-type]
        adapter=_FakeAdapter("", fallback_used=True),  # type: ignore[arg-type]
    )
    assert res["extra_meta"]["query_focus"] == "second_highest"
    assert "BILL-QB-24" in res["reply_text"]
    assert "Hall Properties" in res["reply_text"]
    assert "900.00" in res["reply_text"]


def test_langgraph_profit_loss_query_and_persistent_hallucination_fallback(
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
            "profit_margin_pct": None,
            "highest_income": None,
            "highest_expense": None,
            "top_income": [],
            "top_expenses": [],
            "alternate_period": {
                "period_label": "2026 YTD",
                "income": "45000.00",
                "expense": "12000.00",
                "net_profit": "33000.00",
                "profit_margin_pct": "73.3",
            },
        },
    )
    settings = Settings(_env_file=None, app_env="test")
    principal = SimpleNamespace(user=SimpleNamespace(id=uid))

    # 1. Valid LLM wording using verified numbers + profit_margin_pct passes
    good_adapter = _FakeAdapter(
        "In November 2026, net profit was PKR 0.00 (no entries posted). "
        "For 2026 YTD, revenue is PKR 45,000.00, expenses PKR 12,000.00, "
        "and net profit PKR 33,000.00 (73.3% margin)."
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
    assert "73.3%" in res_good["reply_text"]

    # 2. Persistent hallucination on both attempts falls back to exact deterministic reply
    bad_adapter = _FakeAdapter(
        [
            "Your net profit last month was PKR 999,999.00!",
            "Still PKR 888,888.00!",
        ]
    )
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
    assert res_bad["extra_meta"]["compose_attempts"] == 2
    assert "999,999" not in res_bad["reply_text"]
    assert "888,888" not in res_bad["reply_text"]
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
