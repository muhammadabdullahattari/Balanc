"""Accounts stay editable until used; AI drafts are checked and never saved on their own."""

import json
import os
from uuid import uuid4

import httpx
import pytest
from test_phase2_integration import (  # noqa: F401
    FileSettings,
    accountant_context,
    accounting_setup,
    client,
    database_settings,
    journal_request,
    new_business,
    new_identity,
)

from ledgerpilot.accounting.models import Account
from ledgerpilot.ai import form_drafts
from ledgerpilot.ai.adapter import GroqModelAdapter
from ledgerpilot.trade.models import Party

REAL = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)


def account(code: str, name: str, kind: str, control: str | None = None) -> Account:
    return Account(id=uuid4(), code=code, name=name, kind=kind, control=control, active=True)


# --- Checking what the AI returns ---------------------------------------------------------


def test_drafted_accounts_are_validated_and_never_reuse_a_code() -> None:
    existing = [account("1000", "Cash", "asset")]
    draft, notes = form_drafts.clean_accounts(
        {
            "accounts": [
                {"code": "1000", "name": "Petty cash", "kind": "asset"},
                {"code": "1100", "name": "Receivables", "kind": "asset", "control": "ar"},
                {"code": "1100", "name": "Second 1100", "kind": "asset"},
                {"code": "2100", "name": "Sales tax", "kind": "liability", "control": "tax"},
                {"code": "4000", "name": "Sales", "kind": "income", "control": "ap"},
                {"code": "x y!", "name": "Odd code", "kind": "expense"},
                {"code": "9000", "name": "Unknown type", "kind": "something"},
            ]
        },
        existing,
    )
    assert draft["accounts"] == [
        {"code": "1100", "name": "Receivables", "kind": "asset", "control": "ar"},
        {"code": "2100", "name": "Sales tax", "kind": "liability", "control": "tax"},
        # A purpose that does not fit the type is dropped rather than kept.
        {"code": "4000", "name": "Sales", "kind": "income", "control": None},
        {"code": "xy", "name": "Odd code", "kind": "expense", "control": None},
    ]
    assert any("already used by Cash" in n for n in notes)
    assert any("second account with code 1100" in n for n in notes)
    assert any("Unknown type" in n for n in notes)


def test_a_drafted_bill_only_uses_known_accounts_and_suppliers() -> None:
    supplies = account("5100", "Office supplies", "expense")
    sales = account("4000", "Sales", "income")
    payable = account("2000", "Accounts payable", "liability", "ap")
    supplier = Party(id=uuid4(), name="Acme Paper", roles=["supplier"], active=True)
    from datetime import date

    draft, notes = form_drafts.clean_document(
        {
            "party_name": "acme paper",
            "number": "INV-77",
            "accounting_date": "2026-11-20",
            "due_date": "2026-11-01",
            "lines": [
                {"description": "Paper", "amount": "1,250.5", "account_code": "5100"},
                {"description": "Wrong side", "amount": "10", "account_code": "4000"},
                {"description": "Nothing", "amount": "0"},
                {"description": "Bad", "amount": "-4"},
            ],
        },
        "bill",
        [supplies, sales, payable],
        [supplier],
        2,
        date(2026, 11, 30),
    )
    assert draft["party_id"] == str(supplier.id)
    assert draft["control_account_id"] == str(payable.id)
    # A due date before the bill date falls back to the bill date.
    assert draft["accounting_date"] == draft["due_date"] == "2026-11-20"
    assert draft["lines"] == [
        {
            "description": "Paper",
            "amount": "1250.50",
            "tax_amount": "0",
            "account_id": str(supplies.id),
        },
        {"description": "Wrong side", "amount": "10.00", "tax_amount": "0", "account_id": ""},
    ]
    assert any("Choose an account" in n for n in notes)


def test_typed_personal_details_stay_on_the_server() -> None:
    masked, found = form_drafts.mask_private(
        "Add Sara, sara@example.com, +92 300 1234567, supplier, code 1000, owes 2500.00"
    )
    assert "sara@example.com" not in masked and "1234567" not in masked
    assert "1000" in masked and "2500.00" in masked
    restored = form_drafts.unmask({"email": "[PRIVATE_1]", "x": ["[PRIVATE_2]"]}, found)
    assert restored == {"email": "sara@example.com", "x": ["+92 300 1234567"]}


def test_a_contact_draft_keeps_only_known_relationships() -> None:
    draft, _ = form_drafts.clean_contact(
        {"name": "  Acme   Cloud ", "email": "not-an-email", "roles": ["supplier", "friend"]}
    )
    assert draft == {"name": "Acme Cloud", "email": "", "roles": ["supplier"]}


# --- Through the API ------------------------------------------------------------------------


def fake_groq(answer: dict[str, object], seen: list[dict[str, object]]) -> GroqModelAdapter:
    def send(request, timeout):  # type: ignore[no-untyped-def]
        seen.append(json.loads(request.data))
        body = {
            "model": "test-model",
            "choices": [{"message": {"content": json.dumps(answer)}}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70},
        }
        return 200, {}, json.dumps(body).encode()

    def build(settings):  # type: ignore[no-untyped-def]
        return GroqModelAdapter(settings, http_sender=send, force_live_in_test=True)

    return build  # type: ignore[return-value]


@REAL
async def test_accounts_drafted_from_a_sentence_are_created_only_on_confirmation(
    client: httpx.AsyncClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await new_identity(client)
    bid = await new_business(client)
    seen: list[dict[str, object]] = []
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setattr(
        form_drafts,
        "_adapter",
        fake_groq(
            {
                "accounts": [
                    {"code": "1000", "name": "Cash", "kind": "asset"},
                    {"code": "4000", "name": "Sales", "kind": "income"},
                ],
                "notes": ["Numbered from 1000."],
            },
            seen,
        ),
    )
    drafted = await client.post(
        f"/api/v1/businesses/{bid}/ai/form-drafts",
        json={"form": "accounts", "instruction": "Cash and sales accounts, email me@example.com"},
    )
    assert drafted.status_code == 200, drafted.text
    body = drafted.json()
    assert [a["code"] for a in body["draft"]["accounts"]] == ["1000", "4000"]
    assert body["notes"] == ["Numbered from 1000."]
    assert "me@example.com" not in json.dumps(seen)
    # Nothing exists until the person confirms.
    listed = await client.get(f"/api/v1/businesses/{bid}/accounts")
    assert listed.json()["items"] == []

    created = await client.post(
        f"/api/v1/businesses/{bid}/accounts/batch", json={"accounts": body["draft"]["accounts"]}
    )
    assert created.status_code == 201, created.text
    assert len(created.json()["ids"]) == 2
    again = await client.post(
        f"/api/v1/businesses/{bid}/accounts/batch",
        json={"accounts": [{"code": "4000", "name": "Other", "kind": "income"}]},
    )
    assert again.status_code == 409 and again.json()["error"]["code"] == "ERR_ACCOUNT_CODE_TAKEN"
    assert len((await client.get(f"/api/v1/businesses/{bid}/accounts")).json()["items"]) == 2


@REAL
async def test_a_picture_goes_to_the_vision_model(
    client: httpx.AsyncClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await new_identity(client)
    bid = await new_business(client)
    seen: list[dict[str, object]] = []
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setattr(
        form_drafts,
        "_adapter",
        fake_groq({"name": "Acme Cloud", "email": "", "roles": ["supplier"]}, seen),
    )
    drafted = await client.post(
        f"/api/v1/businesses/{bid}/ai/form-drafts",
        json={"form": "contact", "image_base64": "iVBORw0KGgo=", "media_type": "image/png"},
    )
    assert drafted.status_code == 200, drafted.text
    assert drafted.json()["draft"] == {"name": "Acme Cloud", "email": "", "roles": ["supplier"]}
    content = seen[0]["messages"][1]["content"]  # type: ignore[index]
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert seen[0]["model"] != "llama-3.3-70b-versatile"


@REAL
async def test_without_an_ai_key_drafting_says_so(
    client: httpx.AsyncClient,  # noqa: F811
) -> None:
    await new_identity(client)
    bid = await new_business(client)
    response = await client.post(
        f"/api/v1/businesses/{bid}/ai/form-drafts",
        json={"form": "contact", "instruction": "Acme, a supplier"},
    )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "ERR_AI_UNAVAILABLE"


@REAL
async def test_an_account_can_be_corrected_until_it_is_used(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, accountant):
        bank, income, _period = await accounting_setup(accountant, bid)
        url = f"/api/v1/businesses/{bid}/accounts"
        items = {a["id"]: a for a in (await accountant.get(url)).json()["items"]}
        assert not items[income]["in_use"]

        fixed = await accountant.patch(
            f"{url}/{income}",
            json={"name": "Product sales", "code": "4010", "expected_version": 0},
        )
        assert fixed.status_code == 200, fixed.text
        assert fixed.json()["name"] == "Product sales" and fixed.json()["code"] == "4010"
        taken = await accountant.patch(
            f"{url}/{income}", json={"code": "1000", "expected_version": 1}
        )
        assert taken.status_code == 409
        assert taken.json()["error"]["code"] == "ERR_ACCOUNT_CODE_TAKEN"
        # Changing the type drops a purpose that no longer fits.
        loan = next(a for a in items.values() if a["code"] == "2000")
        purpose = await accountant.patch(
            f"{url}/{loan['id']}", json={"control": "ap", "expected_version": 0}
        )
        assert purpose.status_code == 200 and purpose.json()["control"] == "ap"
        retyped = await accountant.patch(
            f"{url}/{loan['id']}", json={"kind": "expense", "expected_version": 1}
        )
        assert retyped.status_code == 200 and retyped.json()["control"] is None

        version = (await accountant.get(f"/api/v1/businesses/{bid}")).json()["version"]
        posted = await accountant.post(
            f"/api/v1/businesses/{bid}/journals", json=journal_request(bank, income, version)
        )
        assert posted.status_code == 201, posted.text

        items = {a["id"]: a for a in (await accountant.get(url)).json()["items"]}
        assert items[income]["in_use"] and items[bank]["in_use"]
        assert not items[loan["id"]]["in_use"]
        locked = await accountant.patch(
            f"{url}/{income}", json={"name": "Renamed", "expected_version": 1}
        )
        assert locked.status_code == 409
        assert locked.json()["error"]["code"] == "ERR_ACCOUNT_IN_USE"
        # Making a used account inactive is still allowed.
        inactive = await accountant.patch(
            f"{url}/{income}", json={"active": False, "expected_version": 1}
        )
        assert inactive.status_code == 200 and inactive.json()["active"] is False


@REAL
async def test_an_empty_draft_still_counts_against_the_ai_budget(
    client: httpx.AsyncClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uuid import UUID

    from sqlalchemy import text

    from ledgerpilot.database import set_context

    await new_identity(client)
    bid = await new_business(client)
    user = UUID((await client.get("/api/v1/auth/me")).json()["id"])
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setattr(form_drafts, "_adapter", fake_groq({"accounts": []}, []))
    reply = await client.post(
        f"/api/v1/businesses/{bid}/ai/form-drafts",
        json={"form": "accounts", "instruction": "nothing useful"},
    )
    assert reply.status_code == 422
    assert reply.json()["error"]["code"] == "ERR_AI_DRAFT_EMPTY"
    app = client._transport.app  # type: ignore[attr-defined]
    with app.state.sessions.begin() as db:
        set_context(db, user, UUID(bid))
        runs = db.execute(
            text("SELECT count(*) FROM app.ai_runs WHERE business_id = :b"), {"b": bid}
        ).scalar_one()
    assert runs == 1, "the model was used, so the run must be recorded"
