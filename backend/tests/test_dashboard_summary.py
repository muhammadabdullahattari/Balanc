"""The executive summary must load, count what is waiting, and not hide query errors."""

import os
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import text
from test_phase2_integration import accountant_context, client, database_settings  # noqa: F401
from test_phase3_integration import invoice, setup

from ledgerpilot.local_setup import FileSettings

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)


async def test_executive_summary_loads_and_counts_pending_ai_suggestions(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, accounts, party = await setup(api, bid)
        assert (await invoice(api, base, accounts, party)).status_code == 201
        user = (await api.get("/api/v1/auth/me")).json()["id"]
        with api._transport.app.state.sessions.begin() as db:
            db.execute(
                text(
                    "SELECT set_config('app.user_id', :u, true), "
                    "set_config('app.business_id', :b, true)"
                ),
                {"u": user, "b": bid},
            )
            db.execute(
                text(
                    "INSERT INTO app.ai_runs (id, business_id, feature_id, input_summary, "
                    "snapshot_hash, approval_content_hash, actor) "
                    "VALUES (:id, :b, 'AI-02', 'test', :h, :h, :u)"
                ),
                {"id": uuid4(), "b": UUID(bid), "h": "0" * 64, "u": UUID(user)},
            )

        reply = await api.get(base + "/dashboard/executive-summary", params={"as_of": "2026-12-01"})
        assert reply.status_code == 200, reply.text
        body = reply.json()
        waiting = {item["key"]: item["count"] for item in body["pending_decisions"]}
        assert waiting["ai_suggestions"] == 1, waiting
        assert body["forecast_summary"]["available"], body["forecast_summary"]
