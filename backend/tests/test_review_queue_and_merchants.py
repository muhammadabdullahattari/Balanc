"""The review queue must list real bank rows, and a decision must be saved."""

import os
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import text
from test_phase2_integration import accountant_context, client, database_settings  # noqa: F401
from test_phase3_integration import setup

from ledgerpilot.banking.merchants import normalize_merchant
from ledgerpilot.local_setup import FileSettings

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)
DAY = "2026-10-01"


async def import_rows(api: httpx.AsyncClient, base: str, account_id: str) -> None:
    content = (
        "date,amount,description,id\n"
        f"{DAY},-42.50,AMZN MKTPLACE PMTS AMZN.COM/BILL,row-a-{uuid4().hex[:6]}\n"
        f"{DAY},-18.00,SQ *BLUE BOTTLE COFFEE 4821,row-b-{uuid4().hex[:6]}\n"
    )
    request = {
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
    done = await api.post(
        base + "/bank-imports", json={**request, "expected_hash": preview.json()["file_hash"]}
    )
    assert done.status_code in (200, 201), done.text


async def test_review_queue_lists_transactions_waiting_for_review(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, accounts, _ = await setup(api, bid)
        await import_rows(api, base, accounts["bank"])

        reply = await api.get(base + "/review-queue")
        assert reply.status_code == 200, reply.text
        body = reply.json()
        assert body["count"] == 2, body
        item = body["items"][0]
        assert item["posted_date"] == DAY
        assert item["currency"] == "USD"
        assert Decimal(item["amount"]) in (Decimal("-42.50"), Decimal("-18.00"))
        assert item["merchant_name"]


async def test_a_review_decision_is_saved_and_never_claims_a_posting(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, accounts, _ = await setup(api, bid)
        await import_rows(api, base, accounts["bank"])
        queue = (await api.get(base + "/review-queue")).json()["items"]
        row = queue[0]

        reply = await api.post(
            base + f"/review-queue/{row['bank_row_id']}/decision",
            json={"action": "reclassify", "category": "Office Supplies", "note": "stationery"},
        )
        assert reply.status_code == 200, reply.text
        body = reply.json()
        assert body["categorized"] is False, "no journal was posted, so this must not claim one"
        assert body["bank_row_state"] == "for_review"

        # A decided transaction leaves the queue, even on a fresh read.
        again = (await api.get(base + "/review-queue")).json()
        assert row["bank_row_id"] not in [i["bank_row_id"] for i in again["items"]]
        assert again["count"] == 1

        events = await api.get(base + "/audit-events")
        assert events.status_code == 200, events.text
        decisions = [e for e in events.json()["items"] if e["action"] == "review_queue.decision"]
        assert len(decisions) == 1, decisions
        assert decisions[0]["resource_id"] == row["bank_row_id"]


async def test_a_skipped_transaction_comes_back_at_the_end(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, accounts, _ = await setup(api, bid)
        await import_rows(api, base, accounts["bank"])
        first, second = (await api.get(base + "/review-queue")).json()["items"]

        skipped = await api.post(
            base + f"/review-queue/{first['bank_row_id']}/decision", json={"action": "skip"}
        )
        assert skipped.status_code == 200, skipped.text
        body = (await api.get(base + "/review-queue")).json()
        assert [i["bank_row_id"] for i in body["items"]] == [
            second["bank_row_id"],
            first["bank_row_id"],
        ]
        assert body["items"][1]["skipped"] is True and body["count"] == 2

        approved = await api.post(
            base + f"/review-queue/{first['bank_row_id']}/decision", json={"action": "approve"}
        )
        assert approved.status_code == 200, approved.text
        left = (await api.get(base + "/review-queue")).json()
        assert [i["bank_row_id"] for i in left["items"]] == [second["bank_row_id"]]


async def test_a_decision_on_another_businesss_row_is_refused(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, _, _ = await setup(api, bid)
        reply = await api.post(
            base + f"/review-queue/{uuid4()}/decision",
            json={"action": "approve", "category": "Software", "note": ""},
        )
        assert reply.status_code == 404, reply.text


async def test_merchant_normalization_remembers_what_it_learned(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, _, _ = await setup(api, bid)
        descriptor = "SQ *BLUE BOTTLE COFFEE 4821"
        first = await api.post(
            base + "/banking/merchants/normalize",
            json={"raw_descriptor": descriptor, "amount": "-18.00", "use_llm": False},
        )
        assert first.status_code == 200, first.text
        assert first.json()["merchant_profile_id"], first.json()

        app = api._transport.app
        user = (await api.get("/api/v1/auth/me")).json()["id"]
        with app.state.sessions.begin() as db:
            db.execute(
                text(
                    "SELECT set_config('app.user_id', :u, true), "
                    "set_config('app.business_id', :b, true)"
                ),
                {"u": user, "b": bid},
            )
            cached: dict[str, Any] = normalize_merchant(
                db, UUID(bid), descriptor, amount=Decimal("-18.00"), use_llm=False
            )
        assert cached["source"] == "alias_cache", cached
        assert cached["normalized_name"] == first.json()["normalized_name"]


async def test_an_automatic_match_never_overwrites_a_category_a_person_chose(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    from ledgerpilot.banking.merchants import learn_merchant_category

    # Different descriptors that clean to the same merchant name.
    taught, seen_later = "POS BLUE BOTTLE COFFEE", "BLUE BOTTLE COFFEE #12"
    async with accountant_context(client, database_settings) as (bid, api):
        app = api._transport.app
        user = (await api.get("/api/v1/auth/me")).json()["id"]
        with app.state.sessions.begin() as db:
            db.execute(
                text(
                    "SELECT set_config('app.user_id', :u, true), "
                    "set_config('app.business_id', :b, true)"
                ),
                {"u": user, "b": bid},
            )
            learn_merchant_category(db, UUID(bid), taught, "Client entertainment")
            normalize_merchant(db, UUID(bid), seen_later, use_llm=False)
            kept = db.execute(
                text(
                    "SELECT business_category, source FROM app.merchant_profiles "
                    "WHERE business_id = :b AND normalized_name = 'Blue Bottle Coffee'"
                ),
                {"b": bid},
            ).one()
        assert tuple(kept) == ("Client entertainment", "user")
