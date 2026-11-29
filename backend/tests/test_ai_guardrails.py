"""Model output cannot change computed values, prompts carry no personal data, and the
workspace AI budget covers every model call and resets monthly."""

import json
import os
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import text
from test_financial_audit_langgraph import _build_clean_dataset, _StubBusiness, _StubSession
from test_phase2_integration import accountant_context, client, database_settings  # noqa: F401

from ledgerpilot.ai import router as ai_router
from ledgerpilot.ai.adapter import GroqModelAdapter, redact_personal_data
from ledgerpilot.audit.graph import execute_financial_audit
from ledgerpilot.config import Settings
from ledgerpilot.local_setup import FileSettings
from ledgerpilot.shared.errors import DomainError


def live_settings() -> Settings:
    return Settings(
        _env_file=None,
        app_env="local",
        groq_api_key=SecretStr("gsk_test_guardrail_key"),
        ai_max_retries=0,
    )


def test_the_model_can_only_reword_and_never_sees_personal_data() -> None:
    sent: list[dict[str, Any]] = []

    def sender(req: Any, timeout: float) -> tuple[int, dict[str, str], bytes]:
        sent.append(json.loads(req.data))
        reply = {"narrative": "Done.", "total_debit": "999999.00", "approved": True}
        body = {"choices": [{"message": {"content": json.dumps(reply)}}], "usage": {}}
        return 200, {}, json.dumps(body).encode()

    adapter = GroqModelAdapter(live_settings(), http_sender=sender, sleep_fn=lambda _d: None)
    result = adapter.generate_structured(
        feature_id="AI-02",
        system_prompt="Explain the entry.",
        user_prompt="Memo: refund jane@example.com, card 4111 1111 1111 1111, call +1 555 010 0002",
        fallback_payload={"narrative": "Fallback", "total_debit": "100.00"},
        text_fields=frozenset({"narrative"}),
    )
    assert result.structured == {"narrative": "Done.", "total_debit": "100.00"}
    outgoing = json.dumps(sent)
    for private in ("jane@example.com", "4111 1111 1111 1111", "555 010 0002"):
        assert private not in outgoing
    assert redact_personal_data("Total 1,842.50 USD on 2026-10-01") == (
        "Total 1,842.50 USD on 2026-10-01"
    )


def test_a_narrative_with_numbers_not_in_the_data_is_replaced() -> None:
    data = {"total_debit": "1842.50", "cash_delta": "-62.50"}
    honest = "Cash falls by 62.50 against a 1,842.50 entry."
    assert ai_router._checked_text(honest, data, "fallback") == honest
    assert ai_router._checked_text("Cash falls by 999,000.", data, "fallback") == "fallback"
    assert ai_router._checked_text("", data, "fallback") == "fallback"


def test_a_paused_workspace_gets_the_template_and_no_model_call() -> None:
    calls: list[Any] = []

    def sender(req: Any, timeout: float) -> tuple[int, dict[str, str], bytes]:
        calls.append(req)
        raise AssertionError("the model was called for a paused workspace")

    def paused(_db: Any, _bid: UUID) -> None:
        raise DomainError("ERR_AI_PAUSED", "paused", 409)

    bid, actor = uuid4(), uuid4()
    adapter = GroqModelAdapter(live_settings(), http_sender=sender, sleep_fn=lambda _d: None)
    with (
        patch.object(ai_router, "_enforce_ai_tenant_controls", paused),
        patch("ledgerpilot.audit.nodes.get_business", return_value=_StubBusiness(id=bid)),
        patch(
            "ledgerpilot.audit.nodes.load_audit_dataset",
            side_effect=lambda _db, **kw: _build_clean_dataset(
                kw["run_id"], str(kw["business_id"]), kw["period_start"], kw["period_end"]
            ),
        ),
    ):
        res = execute_financial_audit(
            _StubSession(),  # type: ignore[arg-type]
            business_id=bid,
            actor_id=actor,
            audit_type="monthly",
            request_params={"month": "2026-10"},
            settings=live_settings(),
            adapter=adapter,
            persist=False,
        )
    assert calls == []
    assert res["metadata"]["fallback_reason"] == "err_ai_paused"


@pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)
async def test_the_monthly_budget_counts_this_month_and_audits(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        app = api._transport.app
        user = (await api.get("/api/v1/auth/me")).json()["id"]
        with app.state.sessions.begin() as db:
            db.execute(
                text(
                    "SELECT set_config('app.user_id', :u, true), "
                    "set_config('app.business_id', :b, true)"
                ),
                {"u": user, "b": bid},
            )
            for months_ago, tokens in ((1, 900_000), (0, 1_000)):
                db.execute(
                    text(
                        """
                        INSERT INTO app.ai_runs (id, business_id, feature_id, wave,
                          input_summary, snapshot_hash, total_tokens, estimated_cost_usd,
                          approval_content_hash, actor, created_at)
                        VALUES (:id, :b, 'AI-02', 'W1', 'synthetic', 'h', :t, 0.5, 'h', :u,
                          now() - make_interval(months => :m))
                        """
                    ),
                    {"id": uuid4(), "b": bid, "t": tokens, "u": user, "m": months_ago},
                )
            db.execute(
                text(
                    """
                    INSERT INTO app.financial_audit_runs (id, business_id, audit_type,
                      trigger_source, period_start, period_end, thread_id, metadata_json,
                      created_by)
                    VALUES (:id, :b, 'monthly', 'manual', '2026-10-01', '2026-10-31', 't',
                      '{"total_tokens": 250, "estimated_cost_usd": "0.010000"}', :u)
                    """
                ),
                {"id": uuid4(), "b": bid, "u": user},
            )
            controls = ai_router._get_or_default_ai_controls(db, UUID(bid))
        assert controls["used_tokens"] == 1_250
        assert controls["used_cost_usd"] == "0.510000"
