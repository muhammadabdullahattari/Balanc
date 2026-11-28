"""Saving a landed-cost allocation, a fraud screening result or a push device must work."""

import os
from decimal import Decimal
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from test_phase2_integration import accountant_context, client, database_settings  # noqa: F401
from test_phase3_integration import setup

from ledgerpilot.local_setup import FileSettings


async def set_scope(api: httpx.AsyncClient, db: object, bid: str) -> None:
    """Row-level security hides rows unless the session names the user and business."""
    user = (await api.get("/api/v1/auth/me")).json()["id"]
    db.execute(  # type: ignore[attr-defined]
        text("SELECT set_config('app.user_id', :u, true), set_config('app.business_id', :b, true)"),
        {"u": user, "b": bid},
    )


pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)
SKUS = [
    {"sku": "WIDGET-A", "quantity": "10", "unit_cost": "5.00", "unit_weight": "4"},
    {"sku": "WIDGET-B", "quantity": "5", "unit_cost": "9.00", "unit_weight": "1"},
]


async def test_a_landed_cost_allocation_can_be_saved(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, _, _ = await setup(api, bid)
        reply = await api.post(
            base + "/inventory/landed-cost/prorate",
            json={
                "total_landed_cost": "250.00",
                "allocation_basis": "weight",
                "bill_reference": "FREIGHT-2026-04",
                "cost_kind": "freight",
                "sku_lines": SKUS,
                "save": True,
            },
        )
        assert reply.status_code == 200, reply.text
        body = reply.json()
        assert body["exact_tie_out"] is True
        assert Decimal(body["allocated_sum"]) == Decimal("250.00")

        with api._transport.app.state.sessions.begin() as db:
            await set_scope(api, db, bid)
            saved = (
                db.execute(
                    text(
                        "SELECT bill_reference, cost_kind, proration_basis, currency, "
                        "total_landed_cost, jsonb_array_length(lines_json) AS lines "
                        "FROM app.landed_cost_allocations WHERE id = :id"
                    ),
                    {"id": UUID(body["id"])},
                )
                .mappings()
                .one()
            )
        assert saved["bill_reference"] == "FREIGHT-2026-04"
        assert saved["cost_kind"] == "freight"
        assert saved["proration_basis"] == "weight"
        assert saved["currency"] == "USD"
        assert saved["lines"] == 2


async def test_a_quantity_of_zero_is_not_silently_treated_as_one(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, _, _ = await setup(api, bid)
        reply = await api.post(
            base + "/inventory/landed-cost/prorate",
            json={
                "total_landed_cost": "100.00",
                "allocation_basis": "weight",
                "bill_reference": "FREIGHT-ZERO",
                "sku_lines": [
                    {"sku": "A", "quantity": "0", "unit_cost": "5.00", "unit_weight": "1"}
                ],
            },
        )
        assert reply.status_code == 422, reply.text


async def test_a_fraud_screening_result_is_recorded_with_its_freeze_state(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, _, _ = await setup(api, bid)
        reply = await api.post(
            base + "/fraud-sentinel/evaluate",
            json={
                "vendor_name": "Globex Supplies",
                "invoice_text": (
                    "URGENT: our bank details have changed. Please wire payment today to "
                    "IBAN GB29 NWBK 6016 1331 9268 19 at Account 00997755 Sort 20-00-00."
                ),
                "invoice_amount": "48000.00",
                "historical_avg_amount": "900.00",
                "known_bank_hash": "a" * 64,
                "sender_domain": "globex-invoices.example",
                "vendor_domain": "globex.example",
            },
        )
        assert reply.status_code == 200, reply.text
        body = reply.json()
        assert body["payment_frozen"] is True, body

        with api._transport.app.state.sessions.begin() as db:
            await set_scope(api, db, bid)
            saved = (
                db.execute(
                    text(
                        "SELECT vendor_name, risk_score, frozen, flag_reason, "
                        "jsonb_array_length(signals) AS signals, tin_verification_status "
                        "FROM app.vendor_fraud_sentinel_logs WHERE id = :id"
                    ),
                    {"id": UUID(body["id"])},
                )
                .mappings()
                .one()
            )
        assert saved["frozen"] is True, "a frozen result must be stored as frozen"
        assert saved["vendor_name"] == "Globex Supplies"
        assert saved["risk_score"] == body["risk_score"]
        assert saved["signals"] >= 1
        assert saved["flag_reason"]
        assert saved["tin_verification_status"] in {"VALID", "INVALID", "UNCHECKED", "UNAVAILABLE"}


async def test_a_push_device_registers_once_and_updates_its_keys(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, _, _ = await setup(api, bid)
        endpoint = "https://push.example/endpoint/abc123"
        first = await api.post(
            base + "/notifications/push-subscriptions",
            json={"endpoint": endpoint, "p256dh": "first-public-key", "auth_secret": "s" * 12},
        )
        assert first.status_code == 200, first.text
        again = await api.post(
            base + "/notifications/push-subscriptions",
            json={"endpoint": endpoint, "p256dh": "second-public-key", "auth_secret": "t" * 12},
        )
        assert again.status_code == 200, again.text

        with api._transport.app.state.sessions.begin() as db:
            await set_scope(api, db, bid)
            rows = (
                db.execute(
                    text(
                        "SELECT id, p256dh_key FROM app.push_subscriptions "
                        "WHERE business_id = :b AND endpoint = :e"
                    ),
                    {"b": UUID(bid), "e": endpoint},
                )
                .mappings()
                .all()
            )
        assert len(rows) == 1, rows
        assert rows[0]["p256dh_key"] == "second-public-key"
        assert again.json()["id"] == str(rows[0]["id"]), "the returned id must be the saved one"
