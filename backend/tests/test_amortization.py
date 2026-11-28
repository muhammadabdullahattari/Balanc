"""Amortization schedules are plans. Recognition needs a journal, so it is not claimed."""

import os
from decimal import Decimal

import httpx
import pytest
from test_phase2_integration import accountant_context, client, database_settings  # noqa: F401
from test_phase3_integration import setup

from ledgerpilot.local_setup import FileSettings

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)
SCHEDULE = {
    "schedule_type": "prepaid_expense",
    "total_amount": "1200.00",
    "start_date": "2026-01-01",
    "end_date": "2026-12-31",
    "currency": "USD",
}


async def test_a_schedule_is_created_and_listed(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, _, _ = await setup(api, bid)
        created = await api.post(base + "/autonomous/amortization", json=SCHEDULE)
        assert created.status_code == 200, created.text
        body = created.json()
        assert body["installment_count"] == 12
        assert Decimal(body["recognized_amount"]) == Decimal("0.00")

        listed = await api.get(base + "/autonomous/amortization")
        assert listed.status_code == 200, listed.text
        items = listed.json()["items"]
        assert len(items) == 1, items
        assert items[0]["id"] == body["id"]
        assert items[0]["schedule_type"] == "prepaid_expense"
        assert Decimal(items[0]["total_amount"]) == Decimal("1200.00")
        assert Decimal(items[0]["recognized_amount"]) == Decimal("0.00")
        assert Decimal(items[0]["remaining_amount"]) == Decimal("1200.00")
        assert items[0]["status"] == "ACTIVE"
        assert items[0]["periods_total"] == 12


async def test_running_recognition_does_not_claim_an_unposted_entry(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, _, _ = await setup(api, bid)
        assert (await api.post(base + "/autonomous/amortization", json=SCHEDULE)).status_code == 200

        reply = await api.post(base + "/autonomous/amortization/run", json={"as_of": "2026-06-30"})
        assert reply.status_code == 409, reply.text
        assert reply.json()["error"]["code"] == "ERR_FEATURE_UNAVAILABLE"

        after = (await api.get(base + "/autonomous/amortization")).json()["items"]
        assert Decimal(after[0]["recognized_amount"]) == Decimal("0.00")
        assert after[0]["status"] == "ACTIVE"
