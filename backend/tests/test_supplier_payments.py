"""Supplier payments are bank instructions: approval exports, confirmation posts once."""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any
from uuid import uuid4

import httpx
import pyotp
import pytest
from sqlalchemy.engine import make_url
from test_phase2_integration import (  # noqa: F401
    ORIGIN,
    client,
    database_settings,
    mail_token,
    new_business,
)
from test_phase3_integration import command, setup

from ledgerpilot.local_setup import ROOT, FileSettings, connect, credential_url, read_values
from ledgerpilot.main import create_app

# ruff: noqa: F811 -- shared real-service fixtures
pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)


async def member(browser: httpx.AsyncClient) -> tuple[str, str]:
    """Register, verify, sign in and enroll MFA; return the email and TOTP secret."""
    email = uuid4().hex + "@example.com"
    password = "Private phrase 7! " + uuid4().hex
    assert (
        await browser.post("/api/v1/auth/register", json={"email": email, "password": password})
    ).status_code == 202
    verified = await browser.post("/api/v1/auth/verify", json={"token": await mail_token(email)})
    assert verified.status_code == 200, verified.text
    login = await browser.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200, login.text
    browser.headers["X-CSRF-Token"] = (await browser.get("/api/v1/auth/csrf")).json()["csrf_token"]
    enrolled = await browser.post("/api/v1/auth/mfa/enroll")
    secret = enrolled.json()["secret"]
    confirmed = await browser.post(
        "/api/v1/auth/mfa/confirm", json={"code": pyotp.TOTP(secret).now()}
    )
    assert confirmed.status_code == 200, confirmed.text
    return email, secret


class People:
    def __init__(self, settings: FileSettings, bid: str, secrets: dict[str, tuple[str, str]]):
        self.bid = bid
        self.secrets = secrets
        dbname = make_url(settings.database_url.get_secret_value()).database
        assert dbname and dbname.startswith("ledgerpilot_test_")
        self.admin = make_url(
            credential_url(read_values(ROOT / ".env"), "POSTGRES_USER", "POSTGRES_PASSWORD")
        ).set(database=dbname)

    def sql(self, statement: str, *args: object) -> list[tuple[Any, ...]]:
        with connect(self.admin) as conn:
            cursor = conn.execute(statement, args)
            return cursor.fetchall() if cursor.description else []

    def code(self, who: str) -> str:
        """A fresh code: clear the one-use counter so tests need not wait 30 seconds."""
        email, secret = self.secrets[who]
        self.sql(
            "UPDATE app.mfa_factors SET last_counter = 0 WHERE user_id = "
            "(SELECT id FROM app.users WHERE email = %s)",
            email,
        )
        return pyotp.TOTP(secret).now()


@asynccontextmanager
async def two_people(
    owner: httpx.AsyncClient, settings: FileSettings
) -> AsyncIterator[tuple[People, httpx.AsyncClient, httpx.AsyncClient]]:
    owner_identity = await member(owner)
    bid = await new_business(owner)
    app = create_app(settings)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.252", 12345)),
            base_url="https://api.ledgerpilot.test",
            headers={"Origin": ORIGIN},
        ) as accountant,
    ):
        accountant.headers["X-CSRF-Token"] = (await accountant.get("/api/v1/auth/csrf")).json()[
            "csrf_token"
        ]
        accountant_identity = await member(accountant)
        invited = await owner.post(
            f"/api/v1/businesses/{bid}/invitations",
            json={"email": accountant_identity[0], "role": "accountant"},
        )
        assert invited.status_code == 202, invited.text
        accepted = await accountant.post(
            "/api/v1/invitations/accept",
            json={"token": await mail_token(accountant_identity[0], subject_contains="invitation")},
        )
        assert accepted.status_code == 200, accepted.text
        yield (
            People(settings, bid, {"owner": owner_identity, "accountant": accountant_identity}),
            owner,
            accountant,
        )


async def bill(api: httpx.AsyncClient, base: str, a: dict[str, str], party: str) -> str:
    issued = await api.post(
        base + "/trade-documents",
        json={
            **await command(api, base),
            "kind": "bill",
            "number": "BILL-" + uuid4().hex[:8],
            "party_id": party,
            "accounting_date": "2026-10-01",
            "due_date": "2026-10-31",
            "control_account_id": a["ap"],
            "lines": [{"account_id": a["cost"], "description": "Hosting", "amount": "300"}],
        },
    )
    assert issued.status_code == 201, issued.text
    return str(issued.json()["id"])


async def verified_beneficiary(
    entered_by: httpx.AsyncClient, checked_by: httpx.AsyncClient, pay: str
) -> str:
    created = await entered_by.post(
        pay + "/beneficiaries",
        json={
            "supplier_name": "Synthetic supplier",
            "account_holder_name": "Synthetic supplier",
            "bank_name": "Synthetic bank",
            "routing_or_swift": "000000000",
            "account_number": "TEST00001234",
            "rail": "ach_nacha",
        },
    )
    assert created.status_code == 200, created.text
    assert created.json()["out_of_band_verified"] is False
    ben = created.json()["id"]
    check = {"verification_reference": "Called back on the number in our files"}
    own = await entered_by.post(
        pay + f"/beneficiaries/{ben}/verify", json={**check, "expected_version": 1}
    )
    assert own.status_code == 403 and "ERR_SAME_PERSON" in own.text
    other = await checked_by.post(
        pay + f"/beneficiaries/{ben}/verify", json={**check, "expected_version": 1}
    )
    assert other.status_code == 200, other.text
    return str(ben)


async def prepare(api: httpx.AsyncClient, pay: str, ben: str, bill_id: str, amount: str) -> str:
    made = await api.post(
        pay + "/prepare",
        json={
            "bill_id": bill_id,
            "bill_reference": "ref-" + uuid4().hex[:6],
            "supplier_name": "Synthetic supplier",
            "beneficiary_id": ben,
            "amount": amount,
            "rail": "ach_nacha",
        },
    )
    assert made.status_code == 200, made.text
    return str(made.json()["id"])


async def open_balance(api: httpx.AsyncClient, base: str, bill_id: str) -> Decimal:
    found = await api.get(base + f"/trade-documents/{bill_id}", params={"as_of": "2026-12-31"})
    assert found.status_code == 200, found.text
    return Decimal(found.json()["outstanding"] or "0")


async def test_supplier_payment_controls(
    client: httpx.AsyncClient, database_settings: FileSettings
) -> None:
    async with two_people(client, database_settings) as (people, owner, accountant):
        base, a, party = await setup(accountant, people.bid)
        pay = base + "/p3/supplier-payments"
        bill_id = await bill(accountant, base, a, party)
        ben = await verified_beneficiary(accountant, owner, pay)

        stripe = await accountant.post(
            pay + "/prepare",
            json={
                "bill_reference": "x",
                "supplier_name": "x",
                "beneficiary_id": ben,
                "amount": "1.00",
                "rail": "stripe_live",
            },
        )
        assert stripe.status_code == 422

        single = await prepare(accountant, pay, ben, bill_id, "100.00")

        # Codes are checked for real: a wrong one and a reused one are both refused.
        wrong = await owner.post(pay + f"/{single}/approve", json={"step_up_code": "000000"})
        assert wrong.status_code == 403 and "ERR_STEP_UP" in wrong.text
        # The preparer cannot release their own payment.
        own = await accountant.post(
            pay + f"/{single}/approve", json={"step_up_code": people.code("accountant")}
        )
        assert own.status_code == 403 and "ERR_SAME_PERSON" in own.text
        reused = people.code("owner")
        approved = await owner.post(pay + f"/{single}/approve", json={"step_up_code": reused})
        assert approved.status_code == 200, approved.text
        assert approved.json()["state"] == "approved"
        assert approved.json()["settlement_journal_id"] is None
        assert "NACHA" in approved.json()["remittance_advice"]

        # Exporting alone posts nothing and leaves the bill open.
        assert await open_balance(accountant, base, bill_id) == Decimal("300")
        assert people.sql(
            "SELECT count(*) FROM app.payments WHERE business_id = %s", people.bid
        ) == [(0,)]

        # A second payment shows the code from the first approval cannot be replayed.
        dual_ready = await prepare(accountant, pay, ben, bill_id, "150.00")
        replay = await owner.post(pay + f"/{dual_ready}/approve", json={"step_up_code": reused})
        assert replay.status_code == 403 and "ERR_STEP_UP" in replay.text

        # Confirming the bank transfer posts once against the bill.
        confirm = {
            "bank_reference": "BANK-REF-1",
            "value_date": "2026-10-05",
            "bank_account_id": a["bank"],
        }
        sent = await accountant.post(pay + f"/{single}/confirm-sent", json=confirm)
        assert sent.status_code == 200, sent.text
        assert sent.json()["state"] == "settled_posted"
        assert sent.json()["bank_confirmation"]["bank_reference"] == "BANK-REF-1"
        again = await accountant.post(pay + f"/{single}/confirm-sent", json=confirm)
        assert again.status_code == 200 and again.json()["idempotent_replay"] is True
        assert again.json()["settlement_journal_id"] == sent.json()["settlement_journal_id"]
        assert await open_balance(accountant, base, bill_id) == Decimal("200")
        assert people.sql(
            "SELECT count(*) FROM app.payments WHERE business_id = %s", people.bid
        ) == [(1,)]


async def test_dual_approval_and_overpayment(
    client: httpx.AsyncClient, database_settings: FileSettings
) -> None:
    async with two_people(client, database_settings) as (people, owner, accountant):
        base, a, party = await setup(accountant, people.bid)
        pay = base + "/p3/supplier-payments"
        controls = await owner.post(
            pay + "/controls",
            json={
                "kill_switch_active": False,
                "kill_switch_reason": "",
                "single_payment_limit": "50000.00",
                "dual_approval_threshold": "200.00",
                "default_rail": "ach_nacha",
            },
        )
        assert controls.status_code == 200, controls.text
        bill_id = await bill(accountant, base, a, party)
        ben = await verified_beneficiary(owner, accountant, pay)

        # 250 needs two approvals, from two different people.
        big = await prepare(accountant, pay, ben, bill_id, "250.00")
        first = await accountant.post(
            pay + f"/{big}/approve", json={"step_up_code": people.code("accountant")}
        )
        assert first.status_code == 200 and first.json()["state"] == "first_approved"
        twice = await accountant.post(
            pay + f"/{big}/approve", json={"step_up_code": people.code("accountant")}
        )
        assert twice.status_code == 403 and "ERR_SAME_PERSON" in twice.text
        final = await owner.post(
            pay + f"/{big}/approve", json={"step_up_code": people.code("owner")}
        )
        assert final.status_code == 200 and final.json()["state"] == "approved"

        # A second approved payment would overpay the 300 bill: it fails and writes nothing.
        extra = await prepare(accountant, pay, ben, bill_id, "100.00")
        approved = await owner.post(
            pay + f"/{extra}/approve", json={"step_up_code": people.code("owner")}
        )
        assert approved.status_code == 200, approved.text
        confirm = {"value_date": "2026-10-05", "bank_account_id": a["bank"]}
        first_sent = await accountant.post(
            pay + f"/{big}/confirm-sent", json={**confirm, "bank_reference": "B1"}
        )
        assert first_sent.status_code == 200, first_sent.text
        over = await accountant.post(
            pay + f"/{extra}/confirm-sent", json={**confirm, "bank_reference": "B2"}
        )
        assert over.status_code == 409, over.text
        assert people.sql(
            "SELECT state, settlement_journal_id FROM app.supplier_payment_executions "
            "WHERE id = %s",
            extra,
        ) == [("approved", None)]
        assert people.sql(
            "SELECT count(*) FROM app.payments WHERE business_id = %s", people.bid
        ) == [(1,)]
        assert await open_balance(accountant, base, bill_id) == Decimal("50")

        # Changing the bank details makes them unverified and cancels unsent payments.
        changed = await owner.post(
            pay + f"/beneficiaries/{ben}/update-bank",
            json={"routing_or_swift": "000000000", "account_number": "TEST00009999"},
        )
        assert changed.status_code == 200, changed.text
        assert changed.json()["invalidated_pending_payments"] == 1
        refused = await accountant.post(
            pay + "/prepare",
            json={
                "bill_id": bill_id,
                "bill_reference": "after-change",
                "supplier_name": "Synthetic supplier",
                "beneficiary_id": ben,
                "amount": "10.00",
            },
        )
        assert refused.status_code == 409, refused.text
