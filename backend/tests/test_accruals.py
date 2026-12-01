"""Month-end accrual staging, real double-entry GL posting, and Day-1 auto-reversals."""

import os
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from test_phase2_integration import accountant_context, client, database_settings  # noqa: F401
from test_phase3_integration import create_account, setup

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


async def test_approving_and_reversing_accruals_posts_real_balanced_journals(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, _, _ = await setup(api, bid)
        accrued_liab = await create_account(api, base, "accrued-liab", "liability")
        await purchase_order(api, base, "800.00")
        staged = (
            await api.post(base + "/autonomous/accruals/scan", json={"period_end": PERIOD_END})
        ).json()["items"]
        candidate = staged[0]["id"]

        approve = await api.post(
            base + f"/autonomous/accruals/{candidate}/approve",
            json={"accrued_liability_account_id": accrued_liab},
        )
        assert approve.status_code == 200, approve.text
        approved = approve.json()
        assert approved["status"] == "posted"
        assert approved["accrual_journal_id"] is not None
        assert approved["idempotent_replay"] is False

        # Replaying approval is idempotent and returns the same journal.
        replay = await api.post(base + f"/autonomous/accruals/{candidate}/approve", json={})
        assert replay.status_code == 200, replay.text
        assert replay.json()["idempotent_replay"] is True
        assert replay.json()["accrual_journal_id"] == approved["accrual_journal_id"]

        # Day-1 reversal posts a real balancing reversal journal.
        rev = await api.post(
            base + "/autonomous/accruals/reverse-due", json={"as_of": "2026-11-01"}
        )
        assert rev.status_code == 200, rev.text
        assert rev.json()["reversed_count"] == 1
        assert len(rev.json()["journal_ids"]) == 1

        after = (await api.get(base + "/autonomous/accruals")).json()["items"]
        assert after[0]["status"] == "reversed"
        assert after[0]["reversal_journal_id"] == rev.json()["journal_ids"][0]

        controls = await api.get(base + "/reports/controls", params={"as_of": "2026-11-30"})
        assert controls.status_code == 200 and controls.json()["balanced"], controls.text
