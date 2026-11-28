"""Payout reconciliation posts to the ledger only for a member who passed MFA."""

import os
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.engine import make_url
from test_phase2_integration import (  # noqa: F401
    ORIGIN,
    accountant_context,
    client,
    database_settings,
    mail_token,
    new_identity,
)

from ledgerpilot.local_setup import ROOT, FileSettings, connect, credential_url, read_values
from ledgerpilot.main import create_app

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)


def payout(reference: str) -> dict[str, str]:
    return {
        "payout_reference": reference,
        "provider": "stripe_financial_connections",
        "currency": "USD",
        "gross_sales_amount": "200.00",
        "processing_fee_amount": "6.00",
        "refund_dispute_amount": "0.00",
        "tax_withheld_amount": "0.00",
        "idempotency_key": uuid4().hex,
    }


async def test_a_bookkeeper_without_mfa_gets_a_draft_not_a_journal(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, accountant):
        for code, name, kind in [
            ("1000", "Bank", "asset"),
            ("4000", "Sales", "income"),
            ("6000", "Fees", "expense"),
        ]:
            made = await accountant.post(
                f"/api/v1/businesses/{bid}/accounts",
                json={"code": code, "name": name, "kind": kind},
            )
            assert made.status_code == 201, made.text
        period = await accountant.post(
            f"/api/v1/businesses/{bid}/periods",
            json={"start_date": "2026-01-01", "end_date": "2026-12-31"},
        )
        assert period.status_code == 201, period.text

        # With MFA the payout posts, so the check below is not vacuous.
        posted = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/payout-reconciliation/reconcile",
            json=payout("po_mfa"),
        )
        assert posted.status_code == 200, posted.text
        assert posted.json()["status"] == "reconciled_posted"
        assert posted.json()["posting_blocked"] is None

        app = create_app(database_settings)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=("127.0.0.251", 12345)),
                base_url="https://api.ledgerpilot.test",
                headers={"Origin": ORIGIN},
            ) as bookkeeper,
        ):
            bookkeeper.headers["X-CSRF-Token"] = (await bookkeeper.get("/api/v1/auth/csrf")).json()[
                "csrf_token"
            ]
            email, _, _ = await new_identity(bookkeeper)
            invited = await client.post(
                f"/api/v1/businesses/{bid}/invitations",
                json={"email": email, "role": "bookkeeper"},
            )
            assert invited.status_code == 202, invited.text
            accepted = await bookkeeper.post(
                "/api/v1/invitations/accept",
                json={"token": await mail_token(email, subject_contains="invitation")},
            )
            assert accepted.status_code == 200, accepted.text

            dbname = make_url(database_settings.database_url.get_secret_value()).database
            assert dbname and dbname.startswith("ledgerpilot_test_")
            admin = make_url(
                credential_url(read_values(ROOT / ".env"), "POSTGRES_USER", "POSTGRES_PASSWORD")
            ).set(database=dbname)
            with connect(admin) as conn:
                conn.execute(
                    "UPDATE app.memberships SET can_post = true "
                    "WHERE business_id = %s AND role = 'bookkeeper'",
                    (bid,),
                )
                # A session that did not pass MFA (no route produces one for a member today).
                conn.execute(
                    "UPDATE app.sessions SET mfa = false WHERE user_id = "
                    "(SELECT id FROM app.users WHERE email = %s)",
                    (email,),
                )

            reply = await bookkeeper.post(
                f"/api/v1/businesses/{bid}/p3/payout-reconciliation/reconcile",
                json=payout("po_no_mfa"),
            )
            assert reply.status_code == 200, reply.text
            assert reply.json()["status"] == "draft_created"
            assert reply.json()["journal_id"] is None
            assert reply.json()["posting_blocked"] == "ERR_MFA_REQUIRED"
