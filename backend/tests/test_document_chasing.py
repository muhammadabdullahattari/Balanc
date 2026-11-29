"""Chasing a missing receipt must name a real transaction and only claim what it did."""

import os
from typing import Any
from uuid import uuid4

import httpx
import pytest
from test_phase2_integration import accountant_context, client, database_settings  # noqa: F401
from test_phase3_integration import setup

from ledgerpilot.local_setup import FileSettings

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)


async def bank_row(api: httpx.AsyncClient, base: str, account_id: str) -> str:
    content = (
        "date,amount,description,id\n"
        f"2026-10-01,-64.00,UNKNOWN CARD CHARGE,chase-{uuid4().hex[:8]}\n"
    )
    request: dict[str, Any] = {
        "account_id": account_id,
        "content": content,
        "mapping": {
            "date_column": "date",
            "amount_column": "amount",
            "description_column": "description",
            "external_id_column": "id",
        },
    }
    preview = await api.post(base + "/bank-imports/preview", json=request)
    assert preview.status_code in (200, 201), preview.text
    imported = await api.post(
        base + "/bank-imports", json={**request, "expected_hash": preview.json()["file_hash"]}
    )
    assert imported.status_code in (200, 201), imported.text
    rows = await api.get(base + "/bank-transactions", params={"account_id": account_id})
    return str(rows.json()["items"][0]["id"])


async def test_a_chase_records_the_transaction_it_belongs_to(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, accounts, _ = await setup(api, bid)
        row_id = await bank_row(api, base, accounts["bank"])

        reply = await api.post(
            base + "/autonomous/chasing",
            json={
                "recipient_email": "owner@example.test",
                "target_entity_id": row_id,
                "channel": "email",
                "transaction_summary": "Unknown card charge",
            },
        )
        assert reply.status_code == 200, reply.text
        body = reply.json()
        assert body["status"] == "SENT"
        assert body["bank_transaction_id"] == row_id
        assert body["attempt_number"] == 1

        listed = await api.get(base + "/autonomous/chasing")
        assert listed.status_code == 200, listed.text
        items = listed.json()["items"]
        assert len(items) == 1, items
        assert items[0]["bank_transaction_id"] == row_id
        assert items[0]["channel_used"] == "EMAIL"

        again = await api.post(
            base + "/autonomous/chasing",
            json={"recipient_email": "owner@example.test", "target_entity_id": row_id},
        )
        assert again.status_code == 200, again.text
        assert again.json()["attempt_number"] == 2


async def test_a_chase_without_a_real_transaction_is_refused(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, _, _ = await setup(api, bid)
        missing = await api.post(
            base + "/autonomous/chasing",
            json={"recipient_email": "owner@example.test", "target_entity_id": str(uuid4())},
        )
        assert missing.status_code == 404, missing.text

        without = await api.post(
            base + "/autonomous/chasing", json={"recipient_email": "owner@example.test"}
        )
        assert without.status_code in (404, 422), without.text


async def test_unsupported_channels_are_refused_rather_than_sending_email(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, accounts, _ = await setup(api, bid)
        row_id = await bank_row(api, base, accounts["bank"])
        reply = await api.post(
            base + "/autonomous/chasing",
            json={
                "recipient_email": "owner@example.test",
                "target_entity_id": row_id,
                "channel": "slack",
            },
        )
        assert reply.status_code in (409, 422), reply.text
        assert (await api.get(base + "/autonomous/chasing")).json()["items"] == []
