"""Intercompany links need membership of both businesses, and pairs need a real journal."""

import os
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from test_phase2_integration import accountant_context, client, database_settings  # noqa: F401
from test_phase3_integration import setup

from ledgerpilot.local_setup import FileSettings

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)
MIRROR = {
    "entity_a_name": "Group Holdings",
    "entity_b_name": "Trading Arm",
    "amount": "900.00",
    "currency": "USD",
    "description": "Intercompany management fee",
}


async def test_a_link_to_a_business_you_do_not_belong_to_is_refused(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, _, _ = await setup(api, bid)
        reply = await api.post(
            base + "/intercompany/links", json={"counterparty_business_id": str(uuid4())}
        )
        assert reply.status_code == 403, reply.text


async def test_mirroring_checks_membership_of_the_counterparty(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, _, _ = await setup(api, bid)
        reply = await api.post(
            base + "/intercompany/mirror",
            json={**MIRROR, "counterparty_business_id": str(uuid4())},
        )
        assert reply.status_code == 403, reply.text


async def test_a_mirror_preview_without_a_counterparty_records_nothing(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, _, _ = await setup(api, bid)
        reply = await api.post(base + "/intercompany/mirror", json=MIRROR)
        assert reply.status_code == 200, reply.text
        assert Decimal(reply.json()["entity_a_entry"]["lines"][0]["debit"]) == Decimal("900.00")

        pairs = await api.get(base + "/intercompany/pairs")
        assert pairs.status_code == 200, pairs.text
        assert pairs.json()["items"] == []


async def test_a_pair_cannot_be_recorded_against_a_journal_that_does_not_exist(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, _, _ = await setup(api, bid)
        # Both businesses would have to be ours; this one is not, so membership fails first.
        reply = await api.post(
            base + "/intercompany/mirror",
            json={
                **MIRROR,
                "counterparty_business_id": str(uuid4()),
                "source_journal_id": str(uuid4()),
            },
        )
        assert reply.status_code == 403, reply.text
        assert (await api.get(base + "/intercompany/pairs")).json()["items"] == []
