"""Every request returns its database connections, whether it succeeds or fails."""

import asyncio
import os
from uuid import uuid4

import httpx
import pytest
from test_phase2_integration import accountant_context, client, database_settings  # noqa: F401

from ledgerpilot.local_setup import FileSettings

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)


def checked_out(app: object) -> dict[str, int]:
    state = app.state  # type: ignore[attr-defined]
    pools = {"api": state.engine, "readiness": state.readiness_engine}
    rate = getattr(state.rate_sessions, "kw", {}).get("bind")
    if rate is not None:
        pools["rate"] = rate
    return {name: engine.pool.checkedout() for name, engine in pools.items()}


async def test_requests_return_every_connection(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    roomy = database_settings.model_copy(
        update={
            "rate_user_budget": 1_000_000,
            "rate_workspace_budget": 1_000_000,
            "rate_workspace_member_budget": 1_000_000,
        }
    )
    async with accountant_context(client, roomy) as (bid, api):
        app = api._transport.app
        base = f"/api/v1/businesses/{bid}"

        def calls() -> list:  # type: ignore[type-arg]
            return [
                api.get(base),  # snapshot read: authenticates on a second connection first
                api.get(base + "/accounts"),
                api.get(base + f"/trade-documents/{uuid4()}", params={"as_of": "2026-01-01"}),
                api.post(base + "/accounts", json={"code": ""}),  # rejected body
                api.post(base + f"/p3/supplier-payments/{uuid4()}/confirm-sent", json={}),
                api.get("/health/ready"),
            ]

        # More concurrent requests than the pool holds, so some wait for a slot.
        replies = await asyncio.gather(*(call for _ in range(3) for call in calls()))
        assert {r.status_code for r in replies} >= {200, 422}
        for _ in range(20):
            await api.get(base)
        assert checked_out(app) == {name: 0 for name in checked_out(app)}
