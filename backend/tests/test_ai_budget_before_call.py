"""A paused or exhausted AI workspace must not reach the model provider at all."""

import os
from typing import Any

import httpx
import pytest
from test_phase2_integration import accountant_context, client, database_settings  # noqa: F401

from ledgerpilot.ai import router as ai_router
from ledgerpilot.local_setup import FileSettings

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)

CONTROLS = {
    "ai_enabled": True,
    "operator_paused": False,
    "pause_reason": "",
    "monthly_budget_usd": "25.000000",
    "max_concurrent_runs": 4,
}


@pytest.mark.parametrize(
    ("override", "status", "code"),
    [
        ({"monthly_token_budget": 0}, 429, "ERR_AI_BUDGET_EXCEEDED"),
        ({"monthly_token_budget": 500000, "operator_paused": True}, 409, "ERR_AI_PAUSED"),
    ],
)
async def test_blocked_workspace_never_calls_the_model(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    override: dict[str, Any],
    status: int,
    code: str,
) -> None:
    calls: list[str] = []

    def record(self: object, *args: object, **kwargs: Any) -> object:
        calls.append(str(kwargs.get("feature_id")))
        raise AssertionError("the model was called for a blocked workspace")

    monkeypatch.setattr(ai_router.GroqModelAdapter, "generate_structured", record)
    async with accountant_context(client, database_settings) as (bid, _):
        base = f"/api/v1/businesses/{bid}/ai"
        saved = await client.post(f"{base}/controls", json={**CONTROLS, **override})
        assert saved.status_code == 200, saved.text
        reply = await client.post(
            f"{base}/close-assistant",
            json={
                "period_label": "2026-11",
                "materiality_threshold": "500.00",
                "check_recurring_omissions": True,
            },
        )
        assert reply.status_code == status, reply.text
        assert reply.json()["error"]["code"] == code
        assert calls == []
