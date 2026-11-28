"""Bank feed rows come only from the business's own provider connection."""

import os
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr, ValidationError
from test_phase2_integration import accountant_context, client, database_settings  # noqa: F401

from ledgerpilot.banking import feed
from ledgerpilot.config import Settings
from ledgerpilot.local_setup import FileSettings
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.workspace import p3_automation as p3

# 2026-03-01 23:30 UTC is already 2 March in Karachi.
LATE_UTC = 1772407800


def business(currency: str = "USD", precision: int = 2, zone: str = "UTC") -> Any:
    return SimpleNamespace(currency=currency, currency_precision=precision, timezone=zone)


def txn(**changes: Any) -> dict[str, Any]:
    return {
        "id": "txn_1",
        "net": -42500,
        "currency": "usd",
        "created": LATE_UTC,
        "description": "Hosting",
        "type": "charge",
        **changes,
    }


def provider_returns(
    monkeypatch: pytest.MonkeyPatch, *pages: dict[str, Any]
) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    remaining = list(pages)

    def fake(method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        calls.append({"method": method, "url": url, **kwargs})
        return remaining.pop(0)

    monkeypatch.setattr(feed, "provider", fake)
    return calls


def test_uses_the_providers_id_date_and_exact_amount(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = provider_returns(monkeypatch, {"data": [txn()], "has_more": False})
    result = feed.fetch_stripe("own-key", business(zone="Asia/Karachi"))
    assert result.items == [feed.FeedItem("txn_1", date(2026, 3, 2), "Hosting", Decimal("-425.00"))]
    assert calls[0]["auth"] == ("own-key", "")


@pytest.mark.parametrize(
    ("currency", "precision", "expected"), [("JPY", 0, "500"), ("KWD", 3, "0.500")]
)
def test_amounts_follow_the_currency_precision(
    currency: str, precision: int, expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider_returns(monkeypatch, {"data": [txn(net=500, currency=currency.lower())]})
    result = feed.fetch_stripe("k", business(currency, precision))
    assert result.items[0].amount == Decimal(expected)


@pytest.mark.parametrize(
    "bad",
    [
        {"id": None},
        {"id": ""},
        {"id": "x" * 161},
        {"net": 0},
        {"net": "100"},
        {"net": 1.5},
        {"net": True},
        {"created": None},
        {"currency": "eur"},
    ],
)
def test_unusable_transactions_are_counted_and_never_filled_in(
    bad: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    provider_returns(monkeypatch, {"data": [txn(**bad)], "has_more": False})
    result = feed.fetch_stripe("k", business())
    assert (result.items, result.received, result.ignored) == ([], 1, 1)


def test_an_empty_answer_stays_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    provider_returns(monkeypatch, {"data": [], "has_more": False})
    assert feed.fetch_stripe("k", business()).items == []


def test_pages_are_followed_and_the_cap_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = [
        {"data": [txn(id=f"txn_{page}_{n}") for n in range(100)], "has_more": True}
        for page in range(5)
    ]
    calls = provider_returns(monkeypatch, *pages)
    result = feed.fetch_stripe("k", business())
    assert len(result.items) == 500 and result.more_available
    assert calls[1]["params"] == {"limit": 100, "starting_after": "txn_0_99"}


@pytest.mark.parametrize("body", [{}, {"data": None}, {"data": "nope"}])
def test_an_unexpected_answer_is_an_error(
    body: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    provider_returns(monkeypatch, body)
    with pytest.raises(DomainError) as error:
        feed.fetch_stripe("k", business())
    assert error.value.code == "ERR_PROVIDER"


def test_deployment_wide_stripe_keys_are_never_used(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_platform_key_not_for_feeds")
    db = MagicMock()
    db.execute.return_value.mappings.return_value.all.return_value = []
    with pytest.raises(DomainError) as error:
        feed.stripe_credential(db, Settings(app_env="test"), uuid4())
    assert error.value.code == "ERR_FEED_NOT_CONNECTED"


def test_only_the_stored_business_credential_is_returned() -> None:
    key = Fernet.generate_key()
    settings = Settings(app_env="test").model_copy(
        update={"evidence_encryption_key": SecretStr(key.decode())}
    )
    row = {"id": uuid4(), "encrypted_credentials": Fernet(key).encrypt(b"own-key").decode()}
    db = MagicMock()
    db.execute.return_value.mappings.return_value.all.return_value = [row]
    assert feed.stripe_credential(db, settings, uuid4()) == (row["id"], "own-key")
    db.execute.return_value.mappings.return_value.all.return_value = [row, row]
    with pytest.raises(DomainError) as error:
        feed.stripe_credential(db, settings, uuid4())
    assert error.value.code == "ERR_FEED_AMBIGUOUS"


def test_the_bank_account_must_be_chosen() -> None:
    with pytest.raises(ValidationError):
        p3.BankFeedSyncInput()


def run_sync(monkeypatch: pytest.MonkeyPatch, provider_name: str = "stripe_financial_connections"):
    monkeypatch.setattr(p3, "require_role", lambda *_a: None)
    db = MagicMock()
    db.execute.return_value.mappings.return_value.all.return_value = []
    p3.sync_live_bank_feed(
        business_id=uuid4(),
        payload=p3.BankFeedSyncInput(bank_account_id=uuid4(), provider=provider_name),
        user=MagicMock(),
        db=db,
        settings=Settings(app_env="test"),
    )


@pytest.mark.parametrize(
    ("provider_name", "code"),
    [
        ("stripe_financial_connections", "ERR_FEED_NOT_CONNECTED"),
        ("shopify_payouts", "ERR_FEED_UNSUPPORTED"),
        ("amazon_settlement", "ERR_FEED_UNSUPPORTED"),
    ],
)
def test_without_a_real_source_the_sync_fails(
    provider_name: str, code: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(DomainError) as error:
        run_sync(monkeypatch, provider_name)
    assert error.value.code == code


@pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL RLS database"
)
async def test_feed_import_under_real_postgres(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with accountant_context(client, database_settings) as (bid, accountant):
        base = f"/api/v1/businesses/{bid}"
        account = await accountant.post(
            f"{base}/accounts", json={"code": "1010", "name": "Feed bank", "kind": "asset"}
        )
        assert account.status_code == 201, account.text
        account_id = account.json()["id"]
        sync = f"{base}/p3/payout-reconciliation/sync-bank-feed"

        async def rows() -> list[dict[str, Any]]:
            reply = await accountant.get(
                f"{base}/bank-transactions", params={"account_id": account_id}
            )
            assert reply.status_code == 200, reply.text
            return reply.json()["items"]

        missing = await accountant.post(sync, json={"bank_account_id": account_id})
        assert missing.json()["error"]["code"] == "ERR_FEED_NOT_CONNECTED", missing.text

        connected = await accountant.post(
            f"{base}/connectors/accounts",
            json={
                "connector_kind": "stripe_fc",
                "display_name": "Own Stripe",
                "access_token": "rk_test_business_owned_value",
            },
        )
        assert connected.status_code in (200, 201), connected.text
        connector_id = connected.json()["id"]

        def down(*_a: Any, **_k: Any) -> dict[str, Any]:
            raise DomainError("ERR_PROVIDER", "The provider request could not be completed.", 502)

        monkeypatch.setattr(feed, "provider", down)
        assert (
            await accountant.post(sync, json={"bank_account_id": account_id})
        ).status_code == 502
        assert await rows() == []

        monkeypatch.setattr(
            feed, "provider", lambda *_a, **_k: {"data": [txn()], "has_more": False}
        )
        first = await accountant.post(sync, json={"bank_account_id": account_id})
        assert first.status_code == 200, first.text
        assert first.json()["imported_count"] == 1

        again = await accountant.post(
            f"{base}/connectors/bank-feeds/{connector_id}/sync",
            json={"ledger_account_id": account_id},
        )
        assert again.status_code == 200, again.text
        assert (again.json()["records_created"], again.json()["records_deduplicated"]) == (0, 1)
        saved = await rows()
        assert [(r["description"], Decimal(r["amount"])) for r in saved] == [
            ("Hosting", Decimal("-425"))
        ]
