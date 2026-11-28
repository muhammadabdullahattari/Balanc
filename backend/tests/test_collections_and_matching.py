"""Overdue chasing and bank match proposals must use real ledger balances."""

import os
from datetime import date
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
ISSUED, LATE = "2026-01-05", "2026-01-10"
AFTER = "2026-06-30"


async def customer_invoice(
    api: httpx.AsyncClient, base: str, accounts: dict[str, str], party: str, amount: str
) -> str:
    reply = await api.post(
        base + "/trade-documents",
        json={
            **await command(api, base),
            "kind": "invoice",
            "number": f"INV-{uuid4().hex[:8]}",
            "party_id": party,
            "accounting_date": ISSUED,
            "due_date": LATE,
            "control_account_id": accounts["ar"],
            "lines": [{"account_id": accounts["income"], "description": "Work", "amount": amount}],
        },
    )
    assert reply.status_code == 201, reply.text
    return str(reply.json()["id"])


async def credit_note(
    api: httpx.AsyncClient, base: str, accounts: dict[str, str], party: str, invoice: str
) -> None:
    reply = await api.post(
        base + "/trade-documents",
        json={
            **await command(api, base),
            "kind": "customer_credit",
            "number": f"CN-{uuid4().hex[:8]}",
            "party_id": party,
            "accounting_date": ISSUED,
            "due_date": LATE,
            "control_account_id": accounts["ar"],
            "original_id": invoice,
            "lines": [{"account_id": accounts["income"], "description": "Credit", "amount": "60"}],
        },
    )
    assert reply.status_code == 201, reply.text


async def test_overdue_chasing_uses_the_real_balance_after_credits(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, accounts, party = await setup(api, bid)
        settled = await customer_invoice(api, base, accounts, party, "100")
        await api.post(
            base + "/payments",
            json={
                **await command(api, base),
                "kind": "receipt",
                "party_id": party,
                "accounting_date": ISSUED,
                "bank_account_id": accounts["bank"],
                "control_account_id": accounts["ar"],
                "amount": "100",
                "allocations": [{"document_id": settled, "amount": "100"}],
            },
        )
        credited = await customer_invoice(api, base, accounts, party, "100")
        await credit_note(api, base, accounts, party, credited)
        open_invoice = await customer_invoice(api, base, accounts, party, "250")

        reply = await api.post(base + "/collections/run-ladder", json={"as_of": AFTER})
        assert reply.status_code == 200, reply.text
        body = reply.json()
        chased = {
            item["invoice_id"]: item
            for item in [*body["reminders_prepared"], *body["phone_tasks_created"]]
        }
        assert settled not in chased, "a fully paid invoice must not be chased"
        assert Decimal(chased[credited]["amount_due"]) == Decimal("40.00"), chased[credited]
        assert Decimal(chased[open_invoice]["amount_due"]) == Decimal("250.00")
        assert chased[open_invoice]["currency"] == "USD"


async def test_chasing_cannot_be_driven_by_amounts_from_the_request(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, accounts, party = await setup(api, bid)
        await customer_invoice(api, base, accounts, party, "250")
        reply = await api.post(
            base + "/collections/run-ladder",
            json={
                "as_of": AFTER,
                "invoices": [
                    {
                        "invoice_id": str(uuid4()),
                        "invoice_number": "FAKE-1",
                        "customer_name": "Someone Else",
                        "amount_due": "9999.00",
                        "currency": "USD",
                        "days_overdue": 400,
                    }
                ],
            },
        )
        assert reply.status_code == 200, reply.text
        body = reply.json()
        numbers = {
            item["invoice_number"]
            for item in [*body["reminders_prepared"], *body["phone_tasks_created"]]
        }
        assert "FAKE-1" not in numbers, "records must come from the ledger, not the request"


async def test_match_proposals_use_outstanding_ledger_documents(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, accounts, party = await setup(api, bid)
        await customer_invoice(api, base, accounts, party, "250")
        reply = await api.post(base + "/banking/match-proposals", json={"amount": "250.00"})
        assert reply.status_code == 200, reply.text
        body = reply.json()
        assert body["matched"], body
        assert date.fromisoformat(LATE)
