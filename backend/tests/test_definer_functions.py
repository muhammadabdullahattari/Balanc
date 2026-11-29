"""Lookups that run before a business is selected, called as the restricted runtime role.

Each uses a SECURITY DEFINER function over tables with forced row-level security,
owned by the non-privileged migration role, as in a correctly separated deployment.
"""

import os
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import text
from test_phase2_integration import accountant_context, client, database_settings  # noqa: F401

from ledgerpilot.jobs import service as jobs
from ledgerpilot.local_setup import FileSettings

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)


async def test_a_developer_token_reads_its_own_business(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, accountant):
        created = await client.post(
            f"/api/v1/businesses/{bid}/developer/api-keys",
            json={"name": "reader", "scopes": ["read:accounts"]},
        )
        assert created.status_code == 201, created.text
        reply = await accountant.get(
            "/public/v1/accounts",
            headers={"Authorization": f"Bearer {created.json()['token']}"},
        )
        assert reply.status_code == 200, reply.text
        assert reply.json()["business_id"] == bid


async def test_an_inbound_address_resolves_to_its_business(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, accountant):
        app = accountant._transport.app
        with app.state.sessions.begin() as db:
            found = db.scalar(
                text("SELECT app.resolve_inbound_email_business(:s)"),
                {"s": bid.split("-")[0]},
            )
        assert found == UUID(bid)


async def test_a_worker_can_claim_a_business_job(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, accountant):
        app = accountant._transport.app
        queue = "probe-" + uuid4().hex[:8]
        user = UUID((await accountant.get("/api/v1/auth/me")).json()["id"])
        with app.state.sessions.begin() as db:
            db.execute(
                text(
                    "SELECT set_config('app.user_id', :u, true), "
                    "set_config('app.business_id', :b, true)"
                ),
                {"u": str(user), "b": bid},
            )
            job_id = jobs.enqueue(db, UUID(bid), user, "report_export", {}, queue=queue).id
        with app.state.sessions.begin() as db:  # a worker has no business selected
            claimed = jobs.claim_job(db, queue, uuid4())
        assert claimed is not None and claimed["id"] == job_id


async def test_replaying_a_job_requires_access_to_its_business(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, accountant):
        app = accountant._transport.app
        user = UUID((await accountant.get("/api/v1/auth/me")).json()["id"])
        queue = "probe-" + uuid4().hex[:8]
        with app.state.sessions.begin() as db:
            db.execute(
                text(
                    "SELECT set_config('app.user_id', :u, true), "
                    "set_config('app.business_id', :b, true)"
                ),
                {"u": str(user), "b": bid},
            )
            job = jobs.enqueue(db, UUID(bid), user, "report_export", {}, queue=queue)
            job.state = "failed"
            job_id = job.id
        with app.state.sessions.begin() as db:  # no user, no business
            assert not jobs.replay_job(db, job_id), "replayed without any tenant context"
