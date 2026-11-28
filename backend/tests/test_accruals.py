"""Accrual candidates are suggestions. Nothing may be called posted without a journal."""

import os
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from test_phase2_integration import accountant_context, client, database_settings  # noqa: F401
from test_phase3_integration import command, setup

from ledgerpilot.local_setup import FileSettings

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)
PERIOD_END = "2026-10-31"


async def purchase_order(api: httpx.AsyncClient, base: str, total: str) -> str:
    reply = await api.post(
        base + "/purchase-orders",
        json={
            "number": f"PO-{uuid4().hex[:8]}",
            "supplier_name": "Globex Supplies",
            "issue_date": "2026-10-02",
            "currency": "USD",
            "tax_total": "0.00",
            "lines": [{"description": "Parts", "quantity": "1", "unit_price": total}],
        },
    )
    assert reply.status_code in (200, 201), reply.text
    return str(reply.json()["id"])


async def test_scanning_stages_candidates_from_open_purchase_orders(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, _, _ = await setup(api, bid)
        await purchase_order(api, base, "1200.00")

        scan = await api.post(base + "/autonomous/accruals/scan", json={"period_end": PERIOD_END})
        assert scan.status_code == 200, scan.text
        staged = scan.json()["items"]
        assert len(staged) == 1, staged
        assert staged[0]["status"] == "candidate"
        assert Decimal(staged[0]["amount"]) == Decimal("1200.00")

        # Scanning twice must not stage the same source again.
        repeat = await api.post(base + "/autonomous/accruals/scan", json={"period_end": PERIOD_END})
        assert repeat.status_code == 200, repeat.text
        assert repeat.json()["items"] == []

        listed = await api.get(base + "/autonomous/accruals")
        assert listed.status_code == 200, listed.text
        items = listed.json()["items"]
        assert len(items) == 1
        assert items[0]["status"] == "candidate"
        assert items[0]["accrual_journal_id"] is None
        assert items[0]["journal_preview"], "the suggested entry should be visible"


async def test_approving_an_accrual_does_not_claim_a_posting_that_did_not_happen(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, _, _ = await setup(api, bid)
        await purchase_order(api, base, "800.00")
        staged = (
            await api.post(base + "/autonomous/accruals/scan", json={"period_end": PERIOD_END})
        ).json()["items"]
        candidate = staged[0]["id"]

        approve = await api.post(base + f"/autonomous/accruals/{candidate}/approve", json={})
        assert approve.status_code == 409, approve.text
        assert approve.json()["error"]["code"] == "ERR_FEATURE_UNAVAILABLE"

        after = (await api.get(base + "/autonomous/accruals")).json()["items"]
        assert after[0]["status"] == "candidate", "the candidate must not be marked posted"


async def test_day_one_reversal_does_not_mark_accruals_reversed_without_a_journal(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, _, _ = await setup(api, bid)
        await purchase_order(api, base, "500.00")
        await api.post(base + "/autonomous/accruals/scan", json={"period_end": PERIOD_END})

        reply = await api.post(
            base + "/autonomous/accruals/reverse-due", json={"as_of": "2026-11-01"}
        )
        assert reply.status_code == 409, reply.text
        assert reply.json()["error"]["code"] == "ERR_FEATURE_UNAVAILABLE"
        assert await command(api, base)
