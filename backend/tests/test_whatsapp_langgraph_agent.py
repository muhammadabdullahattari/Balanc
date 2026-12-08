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
from ledgerpilot.workspace import p3_automation
from ledgerpilot.workspace import whatsapp_agent_actions as wa_actions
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
    assert q5["intent"] == "propose_action"
    assert q5["action"]["action_type"] == "create_draft"
    assert q5["action"]["kind"] == "invoice"
    assert q5["action"]["party_name"] == "Balanc Test Customer LLC"
    assert q5["action"]["amount"] == "25000"

    q6 = wag._fallback_classify("Create draft bill for K-Electric for 18500 electricity", known)
    assert q6["intent"] == "propose_action"
    assert q6["action"]["action_type"] == "create_draft"
    assert q6["action"]["kind"] == "bill"
    assert q6["action"]["party_name"] == "K-Electric"
    assert q6["action"]["amount"] == "18500"

    q_accts = wag._fallback_classify("Can you create 2 accounts for the loan recieveable", known)
    assert q_accts["intent"] == "propose_action"
    assert q_accts["action"]["action_type"] == "create_accounts"
    assert len(q_accts["action"]["accounts"]) == 2
    assert q_accts["action"]["accounts"][0]["control"] == "loan_receivable"

    q_rep = wag._fallback_classify("Can you send me the report", known)
    assert q_rep["intent"] == "propose_action"
    assert q_rep["action"]["action_type"] == "send_report"
    assert q_rep["action"]["delivery"] == "whatsapp"

    q_block = wag._fallback_classify("Delete all bills", known)
    assert q_block["intent"] == "propose_action"
    assert q_block["action"]["action_type"] == "unsupported_action"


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


def _sample_accounts() -> list[dict[str, Any]]:
    return [
        {
            "id": str(uuid4()),
            "code": "1000",
            "name": "Cash on Hand",
            "kind": "asset",
            "control": None,
        },
        {
            "id": str(uuid4()),
            "code": "1100",
            "name": "Accounts Receivable",
            "kind": "asset",
            "control": "ar",
        },
        {
            "id": str(uuid4()),
            "code": "1250",
            "name": "Existing Loan Receivable",
            "kind": "asset",
            "control": "loan_receivable",
        },
        {
            "id": str(uuid4()),
            "code": "2000",
            "name": "Accounts Payable",
            "kind": "liability",
            "control": "ap",
        },
        {
            "id": str(uuid4()),
            "code": "2250",
            "name": "Bank Loan Payable",
            "kind": "liability",
            "control": "loan_payable",
        },
    ]


def _patch_common(
    monkeypatch: pytest.MonkeyPatch,
    bid: UUID,
    *,
    history: list[dict[str, str]] | None = None,
    pending_proposal: dict[str, Any] | None = None,
    accounts: list[dict[str, Any]] | None = None,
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
    monkeypatch.setattr(wa_actions, "_verify_rls_scope", lambda _db, _bid: None)
    monkeypatch.setattr(wa_actions, "authorize", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(wa_actions, "record", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(wa_actions, "get_business", lambda _db, _bid, **_kw: biz)
    monkeypatch.setattr(
        wa_actions,
        "load_pending_proposal",
        lambda _db, _bid, _fp: (
            dict(pending_proposal) if isinstance(pending_proposal, dict) else None
        ),
    )
    monkeypatch.setattr(
        wa_actions,
        "load_workspace_accounts",
        lambda _db, _bid: list(accounts if accounts is not None else _sample_accounts()),
    )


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

    monkeypatch.setattr(
        wa_actions,
        "_match_party_record",
        lambda _db, _bid, raw, _role=None: {
            "id": str(uuid4()),
            "name": raw,
            "email": "",
            "roles": ["customer"],
        },
    )
    monkeypatch.setattr(wa_actions, "_insert_document_create_draft", fake_insert)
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
    principal = SimpleNamespace(user=SimpleNamespace(id=uid, email="owner@carshop.pk"))

    # 1a. Text-to-draft invoice first shows Preview -> YES confirmation (never mutates unconfirmed)
    res_preview = wag.run_whatsapp_langgraph_agent(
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
    assert res_preview["intent"] == "action_confirmation_pending"
    assert res_preview["status"] == "awaiting_confirmation"
    assert len(created_calls) == 0
    proposal = res_preview["extra_meta"]["pending_proposal"]
    assert proposal["action_type"] == "create_draft"
    assert "Reply *YES* to confirm" in res_preview["reply_text"]

    # 1b. Replying YES creates the reviewable draft (never auto-posted)
    monkeypatch.setattr(wa_actions, "load_pending_proposal", lambda _db, _bid, _fp: proposal)
    res_draft = wag.run_whatsapp_langgraph_agent(
        None,  # type: ignore[arg-type]
        settings,
        business_id=bid,
        user_id=uid,
        from_phone="+923412685261",
        locale="en",
        message_text="YES",
        actor_principal=principal,  # type: ignore[arg-type]
        adapter=_FakeAdapter("", fallback_used=True),  # type: ignore[arg-type]
    )
    assert res_draft["intent"] == "draft_invoice_created"
    assert res_draft["linked_entity_id"] == draft_uuid
    assert res_draft["extra_meta"]["resolved_proposal_id"] == proposal["proposal_id"]
    assert len(created_calls) == 1
    assert created_calls[0]["kind"] == "invoice"
    assert created_calls[0]["party_name"] == "Balanc Test Customer LLC"
    assert created_calls[0]["total_amount"] == Decimal("25000.00")
    assert "Draft review" in res_draft["reply_text"]

    # 2. Bare "APPROVE" lists pending runs instead of saving a comment
    monkeypatch.setattr(wa_actions, "load_pending_proposal", lambda _db, _bid, _fp: None)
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

    # 3. Unauthorized role (e.g. reviewer) gets a polite denial upfront at preview stage
    def deny(*_args: Any, **_kwargs: Any) -> None:
        raise DomainError("ERR_FORBIDDEN", "Only owner, accountant, or bookkeeper can draft.", 403)

    monkeypatch.setattr(wa_actions, "authorize", deny)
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
    assert res_denied["intent"] == "action_denied"
    assert res_denied["status"] == "rejected_policy"
    assert "pending_proposal" not in res_denied["extra_meta"]


def test_whatsapp_create_2_loan_receivable_accounts_preview_confirm_and_cancel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """E2E 2-step Preview -> YES/NO flow for 'create 2 accounts for the loan recieveable'."""
    bid, uid = uuid4(), uuid4()
    _patch_common(monkeypatch, bid)

    class _FakeDB:
        def __init__(self) -> None:
            self.added: list[Any] = []

        def scalars(self, _stmt: Any) -> list[str]:
            return []

        def add(self, obj: Any) -> None:
            if getattr(obj, "id", None) is None:
                obj.id = uuid4()
            self.added.append(obj)

        def flush(self) -> None:
            return None

    fake_db = _FakeDB()
    settings = Settings(_env_file=None, app_env="test")
    principal = SimpleNamespace(user=SimpleNamespace(id=uid, email="owner@carshop.pk"))

    # Turn 1: Preview allocates next free codes after existing 1250 -> 1251 & 1252
    res_preview = wag.run_whatsapp_langgraph_agent(
        fake_db,  # type: ignore[arg-type]
        settings,
        business_id=bid,
        user_id=uid,
        from_phone="+923412685261",
        locale="en",
        message_text="Can you create 2 accounts for the loan recieveable",
        actor_principal=principal,  # type: ignore[arg-type]
        adapter=_FakeAdapter("", fallback_used=True),  # type: ignore[arg-type]
    )
    assert res_preview["intent"] == "action_confirmation_pending"
    assert len(fake_db.added) == 0
    prop = res_preview["extra_meta"]["pending_proposal"]
    accts = prop["payload"]["accounts"]
    assert len(accts) == 2
    assert [a["code"] for a in accts] == ["1251", "1252"]
    assert all(a["kind"] == "asset" and a["control"] == "loan_receivable" for a in accts)
    assert "1251" in res_preview["reply_text"] and "1252" in res_preview["reply_text"]

    # Turn 2a: Reply NO cancels cleanly without creating anything
    monkeypatch.setattr(wa_actions, "load_pending_proposal", lambda _db, _bid, _fp: prop)
    res_cancel = wag.run_whatsapp_langgraph_agent(
        fake_db,  # type: ignore[arg-type]
        settings,
        business_id=bid,
        user_id=uid,
        from_phone="+923412685261",
        locale="en",
        message_text="NO",
        actor_principal=principal,  # type: ignore[arg-type]
        adapter=_FakeAdapter("", fallback_used=True),  # type: ignore[arg-type]
    )
    assert res_cancel["intent"] == "action_cancelled"
    assert res_cancel["extra_meta"]["resolved_proposal_id"] == prop["proposal_id"]
    assert len(fake_db.added) == 0

    # Turn 2b: Reply YES creates both accounts atomically in app.accounts
    res_yes = wag.run_whatsapp_langgraph_agent(
        fake_db,  # type: ignore[arg-type]
        settings,
        business_id=bid,
        user_id=uid,
        from_phone="+923412685261",
        locale="en",
        message_text="YES",
        actor_principal=principal,  # type: ignore[arg-type]
        adapter=_FakeAdapter("", fallback_used=True),  # type: ignore[arg-type]
    )
    assert res_yes["intent"] == "accounts_created"
    assert res_yes["status"] == "processed"
    assert res_yes["extra_meta"]["resolved_proposal_id"] == prop["proposal_id"]
    assert len(fake_db.added) == 2
    assert [a.code for a in fake_db.added] == ["1251", "1252"]
    assert all(a.control == "loan_receivable" for a in fake_db.added)


def test_whatsapp_send_report_pdf_on_whatsapp_and_email_restores_redacted_email(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bid, uid = uuid4(), uuid4()
    _patch_common(monkeypatch, bid)
    wa_docs: list[dict[str, Any]] = []
    emailed: list[dict[str, Any]] = []

    monkeypatch.setattr(
        wa_actions.report_visuals,
        "build_financial_visual_export",
        lambda _db, _s, _bid, **kw: {
            "bytes": b"%PDF-1.4 fake"
            if kw["fmt"] == "pdf"
            else b"<html><body>Report</body></html>",
            "filename": f"balanc-{kw['report_type']}.{kw['fmt']}",
        },
    )
    monkeypatch.setattr(wa_actions, "_load_workspace_channel_config", lambda *_a, **_kw: {})
    monkeypatch.setattr(
        wa_actions,
        "_send_whatsapp_cloud_document",
        lambda _s, phone, **kw: (
            wa_docs.append({"phone": phone, **kw})
            or ("wamid.doc.1", {"mode": "meta_cloud_document_live"})
        ),
    )
    monkeypatch.setattr(wa_actions, "is_email_suppressed", lambda _db, _e: False)
    monkeypatch.setattr(
        wa_actions,
        "deliver_workspace_email",
        lambda _s, to, subj, body, **kw: (
            emailed.append({"to": to, "subj": subj, **kw}) or (True, "brevo", [])
        ),
    )

    settings = Settings(_env_file=None, app_env="test")
    principal = SimpleNamespace(user=SimpleNamespace(id=uid, email="owner@carshop.pk"))

    # 1. "Can you send me the report" -> Preview -> YES delivers PDF on WhatsApp
    r1 = wag.run_whatsapp_langgraph_agent(
        None,  # type: ignore[arg-type]
        settings,
        business_id=bid,
        user_id=uid,
        from_phone="+923412685261",
        locale="en",
        message_text="Can you send me the report",
        actor_principal=principal,  # type: ignore[arg-type]
        adapter=_FakeAdapter("", fallback_used=True),  # type: ignore[arg-type]
    )
    assert r1["intent"] == "action_confirmation_pending"
    prop1 = r1["extra_meta"]["pending_proposal"]
    assert prop1["action_type"] == "send_report"
    assert prop1["payload"]["delivery"] == "whatsapp"

    monkeypatch.setattr(wa_actions, "load_pending_proposal", lambda _db, _bid, _fp: prop1)
    r1_yes = wag.run_whatsapp_langgraph_agent(
        None,  # type: ignore[arg-type]
        settings,
        business_id=bid,
        user_id=uid,
        from_phone="+923412685261",
        locale="en",
        message_text="YES",
        actor_principal=principal,  # type: ignore[arg-type]
        adapter=_FakeAdapter("", fallback_used=True),  # type: ignore[arg-type]
    )
    assert r1_yes["intent"] == "report_sent"
    assert len(wa_docs) == 1
    assert wa_docs[0]["filename"] == "balanc-monthly-summary.pdf"
    assert wa_docs[0]["phone"] == "+923412685261"

    # 2. Email report through real GroqModelAdapter: PII redactor turns email into [EMAIL],
    #    router returns [EMAIL], and local restorer recovers real email safely!
    monkeypatch.setattr(wa_actions, "load_pending_proposal", lambda _db, _bid, _fp: None)

    def fake_groq_email_router(req: Any, _timeout: float) -> tuple[int, dict[str, str], bytes]:
        sent_body = json.loads(req.data.decode("utf-8"))
        # Verify real email was redacted before reaching Groq
        assert "gamehalludba@gmail.com" not in json.dumps(sent_body)
        router_json = json.dumps(
            {
                "intent": "propose_action",
                "action": {
                    "action_type": "send_report",
                    "report_type": "profit-loss",
                    "delivery": "email",
                    "recipient_email": "[EMAIL]",
                },
            }
        )
        return (
            200,
            {},
            json.dumps({"choices": [{"message": {"content": router_json}}], "usage": {}}).encode(
                "utf-8"
            ),
        )

    live_settings = Settings(
        _env_file=None,
        app_env="local",
        groq_api_key=SecretStr("gsk_test_whatsapp_email_restore"),
        ai_max_retries=0,
    )
    real_adapter = GroqModelAdapter(
        live_settings,
        http_sender=fake_groq_email_router,
        sleep_fn=lambda _d: None,
        force_live_in_test=True,
    )
    r2 = wag.run_whatsapp_langgraph_agent(
        None,  # type: ignore[arg-type]
        live_settings,
        business_id=bid,
        user_id=uid,
        from_phone="+923412685261",
        locale="en",
        message_text="Send Profit & Loss report to gamehalludba@gmail.com",
        actor_principal=principal,  # type: ignore[arg-type]
        adapter=real_adapter,
    )
    assert r2["intent"] == "action_confirmation_pending"
    prop2 = r2["extra_meta"]["pending_proposal"]
    assert prop2["payload"]["recipient_email"] == "gamehalludba@gmail.com"
    assert prop2["payload"]["report_type"] == "profit-loss"
    assert prop2["payload"]["delivery"] == "email"

    monkeypatch.setattr(wa_actions, "load_pending_proposal", lambda _db, _bid, _fp: prop2)
    r2_yes = wag.run_whatsapp_langgraph_agent(
        None,  # type: ignore[arg-type]
        live_settings,
        business_id=bid,
        user_id=uid,
        from_phone="+923412685261",
        locale="en",
        message_text="YES",
        actor_principal=principal,  # type: ignore[arg-type]
        adapter=real_adapter,
    )
    assert r2_yes["intent"] == "report_sent"
    assert len(emailed) == 1
    assert emailed[0]["to"] == "gamehalludba@gmail.com"
    assert emailed[0]["attachments"][0][0] == "balanc-profit-loss.pdf"


def test_whatsapp_contact_journal_reminder_and_project_actions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bid, uid = uuid4(), uuid4()
    _patch_common(monkeypatch, bid)
    settings = Settings(_env_file=None, app_env="test")
    principal = SimpleNamespace(user=SimpleNamespace(id=uid, email="owner@carshop.pk"))

    # 1. Create Contact
    created_parties: list[Any] = []
    party_id = uuid4()
    monkeypatch.setattr(wa_actions, "_match_party_record", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        wa_actions.trade_service,
        "create_party",
        lambda _db, _p, _bid, data: (
            created_parties.append(data)
            or SimpleNamespace(id=party_id, name=data.name, roles=data.roles, email=data.email)
        ),
    )
    c_prev = wag.run_whatsapp_langgraph_agent(
        None,  # type: ignore[arg-type]
        settings,
        business_id=bid,
        user_id=uid,
        from_phone="+923412685261",
        locale="en",
        message_text="Add customer Acme Motors (billing@acme.com)",
        actor_principal=principal,  # type: ignore[arg-type]
        adapter=_FakeAdapter("", fallback_used=True),  # type: ignore[arg-type]
    )
    assert c_prev["intent"] == "action_confirmation_pending"
    c_prop = c_prev["extra_meta"]["pending_proposal"]
    assert c_prop["payload"]["name"] == "Acme Motors"
    assert c_prop["payload"]["email"] == "billing@acme.com"
    monkeypatch.setattr(wa_actions, "load_pending_proposal", lambda _db, _bid, _fp: c_prop)
    c_yes = wag.run_whatsapp_langgraph_agent(
        None,  # type: ignore[arg-type]
        settings,
        business_id=bid,
        user_id=uid,
        from_phone="+923412685261",
        locale="en",
        message_text="YES",
        actor_principal=principal,  # type: ignore[arg-type]
        adapter=_FakeAdapter("", fallback_used=True),  # type: ignore[arg-type]
    )
    assert c_yes["intent"] == "contact_created"
    assert len(created_parties) == 1

    # 2. Balanced Draft Journal ("Record 50,000 loan given to Ali") — never auto-posted
    monkeypatch.setattr(wa_actions, "load_pending_proposal", lambda _db, _bid, _fp: None)
    draft_journals: list[Any] = []
    j_id = uuid4()
    monkeypatch.setattr(
        wa_actions.accounting_drafts,
        "create",
        lambda _db, _p, _bid, data: draft_journals.append(data) or SimpleNamespace(id=j_id),
    )
    j_prev = wag.run_whatsapp_langgraph_agent(
        None,  # type: ignore[arg-type]
        settings,
        business_id=bid,
        user_id=uid,
        from_phone="+923412685261",
        locale="en",
        message_text="Record 50,000 loan given to Ali",
        actor_principal=principal,  # type: ignore[arg-type]
        adapter=_FakeAdapter("", fallback_used=True),  # type: ignore[arg-type]
    )
    assert j_prev["intent"] == "action_confirmation_pending"
    j_prop = j_prev["extra_meta"]["pending_proposal"]
    assert j_prop["action_type"] == "create_journal_draft"
    assert j_prop["payload"]["debit_account"]["control"] == "loan_receivable"
    assert j_prop["payload"]["credit_account"]["name"] == "Cash on Hand"
    monkeypatch.setattr(wa_actions, "load_pending_proposal", lambda _db, _bid, _fp: j_prop)
    j_yes = wag.run_whatsapp_langgraph_agent(
        None,  # type: ignore[arg-type]
        settings,
        business_id=bid,
        user_id=uid,
        from_phone="+923412685261",
        locale="en",
        message_text="YES",
        actor_principal=principal,  # type: ignore[arg-type]
        adapter=_FakeAdapter("", fallback_used=True),  # type: ignore[arg-type]
    )
    assert j_yes["intent"] == "journal_draft_created"
    assert len(draft_journals) == 1
    lines = draft_journals[0].lines
    assert sum(Decimal(str(ln.debit)) for ln in lines) == Decimal("50000.00")
    assert sum(Decimal(str(ln.credit)) for ln in lines) == Decimal("50000.00")

    # 3. Send Slack Reminder
    monkeypatch.setattr(wa_actions, "load_pending_proposal", lambda _db, _bid, _fp: None)
    rem_calls: list[Any] = []
    monkeypatch.setattr(
        wa_actions,
        "dispatch_multichannel_reminder",
        lambda **kw: (
            rem_calls.append(kw["payload"])
            or {"id": str(uuid4()), "channel": "slack", "destination": "#alerts", "status": "sent"}
        ),
    )
    rm_prev = wag.run_whatsapp_langgraph_agent(
        None,  # type: ignore[arg-type]
        settings,
        business_id=bid,
        user_id=uid,
        from_phone="+923412685261",
        locale="en",
        message_text="Send Slack reminder for overdue supplier bills",
        actor_principal=principal,  # type: ignore[arg-type]
        adapter=_FakeAdapter("", fallback_used=True),  # type: ignore[arg-type]
    )
    assert rm_prev["intent"] == "action_confirmation_pending"
    rm_prop = rm_prev["extra_meta"]["pending_proposal"]
    assert rm_prop["payload"]["channel"] == "slack"
    monkeypatch.setattr(wa_actions, "load_pending_proposal", lambda _db, _bid, _fp: rm_prop)
    rm_yes = wag.run_whatsapp_langgraph_agent(
        None,  # type: ignore[arg-type]
        settings,
        business_id=bid,
        user_id=uid,
        from_phone="+923412685261",
        locale="en",
        message_text="YES",
        actor_principal=principal,  # type: ignore[arg-type]
        adapter=_FakeAdapter("", fallback_used=True),  # type: ignore[arg-type]
    )
    assert rm_yes["intent"] == "reminder_sent"
    assert len(rem_calls) == 1
    assert rem_calls[0].channel == "slack"

    # 4. Create Project
    cust_id = uuid4()
    monkeypatch.setattr(wa_actions, "load_pending_proposal", lambda _db, _bid, _fp: None)
    monkeypatch.setattr(
        wa_actions,
        "_match_party_record",
        lambda _db, _bid, raw, _role=None: {
            "id": str(cust_id),
            "name": "Balanc Test Customer LLC",
            "email": "",
            "roles": ["customer"],
        },
    )
    proj_id = uuid4()
    proj_calls: list[Any] = []
    monkeypatch.setattr(
        wa_actions.projects_service,
        "create_project",
        lambda _db, _p, _bid, data: (
            proj_calls.append(data) or {"id": str(proj_id), "name": data.name}
        ),
    )
    pr_prev = wag.run_whatsapp_langgraph_agent(
        None,  # type: ignore[arg-type]
        settings,
        business_id=bid,
        user_id=uid,
        from_phone="+923412685261",
        locale="en",
        message_text="Create project Engine Overhaul for Balanc Test Customer LLC",
        actor_principal=principal,  # type: ignore[arg-type]
        adapter=_FakeAdapter("", fallback_used=True),  # type: ignore[arg-type]
    )
    assert pr_prev["intent"] == "action_confirmation_pending"
    pr_prop = pr_prev["extra_meta"]["pending_proposal"]
    assert pr_prop["payload"]["project_name"] == "Engine Overhaul"
    monkeypatch.setattr(wa_actions, "load_pending_proposal", lambda _db, _bid, _fp: pr_prop)
    pr_yes = wag.run_whatsapp_langgraph_agent(
        None,  # type: ignore[arg-type]
        settings,
        business_id=bid,
        user_id=uid,
        from_phone="+923412685261",
        locale="en",
        message_text="YES",
        actor_principal=principal,  # type: ignore[arg-type]
        adapter=_FakeAdapter("", fallback_used=True),  # type: ignore[arg-type]
    )
    assert pr_yes["intent"] == "project_created"
    assert len(proj_calls) == 1
    assert proj_calls[0].customer_id == cust_id


def test_whatsapp_policy_blocks_unsafe_actions_and_prevents_double_confirm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_load_pending = wa_actions.load_pending_proposal
    bid, uid = uuid4(), uuid4()
    _patch_common(monkeypatch, bid)
    settings = Settings(_env_file=None, app_env="test")
    principal = SimpleNamespace(user=SimpleNamespace(id=uid, email="owner@carshop.pk"))

    for unsafe_msg in (
        "Delete all bills",
        "Auto-post invoice #1041 without review",
        "Close the accounting period for November",
    ):
        res = wag.run_whatsapp_langgraph_agent(
            None,  # type: ignore[arg-type]
            settings,
            business_id=bid,
            user_id=uid,
            from_phone="+923412685261",
            locale="en",
            message_text=unsafe_msg,
            actor_principal=principal,  # type: ignore[arg-type]
            adapter=_FakeAdapter("", fallback_used=True),  # type: ignore[arg-type]
        )
        assert res["intent"] == "action_blocked_policy"
        assert res["status"] == "rejected_policy"
        assert "pending_proposal" not in res["extra_meta"]

    # Replay / idempotency: once a newer DB row contains resolved_proposal_id,
    # load_pending_proposal returns None so a second YES cannot double-execute.
    class _MockResult:
        def __init__(self, rows: list[dict[str, Any]]) -> None:
            self._rows = rows

        def mappings(self) -> _MockResult:
            return self

        def all(self) -> list[dict[str, Any]]:
            return self._rows

    class _MockDB:
        def __init__(self, rows: list[dict[str, Any]]) -> None:
            self._rows = rows

        def execute(self, *_a: Any, **_kw: Any) -> _MockResult:
            return _MockResult(self._rows)

    prop = {
        "proposal_id": "abc123def456",
        "action_type": "create_accounts",
        "payload": {"accounts": []},
        "expires_at": "2099-01-01T00:00:00+00:00",
    }
    unresolved_db = _MockDB([{"metadata_json": {"pending_proposal": prop}, "created_at": None}])
    assert real_load_pending(unresolved_db, bid, "+923412685261") == prop  # type: ignore[arg-type]

    resolved_db = _MockDB(
        [
            {"metadata_json": {"resolved_proposal_id": "abc123def456"}, "created_at": None},
            {"metadata_json": {"pending_proposal": prop}, "created_at": None},
        ]
    )
    assert real_load_pending(resolved_db, bid, "+923412685261") is None  # type: ignore[arg-type]


def test_send_whatsapp_cloud_document_uploads_media_and_sends_attachment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    class _FakeResp:
        def __init__(self, payload: dict[str, Any], status: int = 200) -> None:
            self._raw = json.dumps(payload).encode("utf-8")
            self.status = status

        def read(self) -> bytes:
            return self._raw

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

    def fake_urlopen(req: Any, timeout: float = 0) -> _FakeResp:
        calls.append(
            {
                "url": req.full_url,
                "content_type": req.get_header("Content-type"),
                "data": req.data,
                "timeout": timeout,
            }
        )
        if req.full_url.endswith("/media"):
            return _FakeResp({"id": "media_998877"})
        return _FakeResp({"messages": [{"id": "wamid.doc.live123"}]})

    monkeypatch.setattr(p3_automation.urllib.request, "urlopen", fake_urlopen)
    live_settings = Settings(
        _env_file=None,
        app_env="local",
        whatsapp_access_token=SecretStr("EAAG_fake_token"),
        whatsapp_phone_number_id="1421331371072846",
    )
    msg_id, meta = p3_automation._send_whatsapp_cloud_document(
        live_settings,
        "+923412685261",
        filename="balanc-profit-loss.pdf",
        file_bytes=b"%PDF-1.4\nhello",
        caption="The car shop — Profit & Loss",
    )
    assert msg_id == "wamid.doc.live123"
    assert meta["mode"] == "meta_cloud_document_live"
    assert meta["media_id"] == "media_998877"
    assert len(calls) == 2
    assert calls[0]["url"] == "https://graph.facebook.com/v22.0/1421331371072846/media"
    assert "multipart/form-data" in str(calls[0]["content_type"])
    assert b"%PDF-1.4\nhello" in calls[0]["data"]
    assert calls[1]["url"] == "https://graph.facebook.com/v22.0/1421331371072846/messages"
    msg_body = json.loads(calls[1]["data"].decode("utf-8"))
    assert msg_body["type"] == "document"
    assert msg_body["to"] == "923412685261"
    assert msg_body["document"]["id"] == "media_998877"
    assert msg_body["document"]["filename"] == "balanc-profit-loss.pdf"
