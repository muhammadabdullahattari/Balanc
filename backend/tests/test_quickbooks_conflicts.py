"""A QuickBooks entry changed after import is reported as a conflict, never skipped silently."""

import json
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr

from ledgerpilot import provider_integrations as qb
from ledgerpilot.config import Settings

INVOICE = {
    "Id": "inv1",
    "DocNumber": "INV-1001",
    "TotalAmt": 500.0,
    "TxnDate": "2026-11-16",
    "CustomerRef": {"name": "Client"},
    "Line": [{"Amount": 500.0, "Description": "Advisory"}],
    "SyncToken": "0",
    "MetaData": {"LastUpdatedTime": "2026-11-16T10:00:00Z"},
}


def test_the_fingerprint_ignores_bookkeeping_fields_but_not_content() -> None:
    touched = {**INVOICE, "SyncToken": "3", "MetaData": {"LastUpdatedTime": "later"}}
    assert qb._qb_source_hash(touched) == qb._qb_source_hash(INVOICE)
    changed = {**INVOICE, "Line": [{"Amount": 450.0, "Description": "Advisory"}]}
    assert qb._qb_source_hash(changed) != qb._qb_source_hash(INVOICE)


@pytest.mark.parametrize(
    ("stored", "expected"),
    [(None, "new"), ("same-hash", "same"), ("other-hash", "changed")],
)
def test_seen_compares_the_stored_fingerprint(stored: str | None, expected: str) -> None:
    db = MagicMock()
    db.execute.return_value.scalar_one_or_none.return_value = stored
    assert qb._qb_seen(db, uuid4(), "qb:1:invoice:inv1", "same-hash") == expected


def test_a_changed_entry_is_listed_as_a_conflict_and_not_posted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = Fernet.generate_key()
    settings = Settings(app_env="test").model_copy(
        update={"mfa_encryption_key": SecretStr(key.decode())}
    )
    current = {
        "realm_id": "123",
        "tokens": Fernet(key).encrypt(json.dumps({"access_token": "t"}).encode()).decode(),
    }

    def pages(provider_fn: Any, realm: str, token: str, entity: str, **_: Any) -> list[Any]:
        return [dict(INVOICE)] if entity == "Invoice" else []

    monkeypatch.setattr(qb, "fetch_qb_pages", pages)
    monkeypatch.setattr(qb, "_qb_seen", lambda *a: "changed")
    db = MagicMock()
    result = qb.execute_quickbooks_import(
        db, settings, uuid4(), current, entities=["invoice"], user_id=uuid4()
    )
    assert result["conflicts"] == [{"entity": "invoice", "quickbooks_id": "inv1"}]
    assert result["imported_invoices"] == 0
    posted = [c for c in db.execute.call_args_list if "post_journal" in str(c.args[0])]
    assert posted == []


def test_quickbooks_dry_run_counts_accounts_parties_and_skips_zero_payments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import date

    key = Fernet.generate_key()
    settings = Settings(app_env="test").model_copy(
        update={"mfa_encryption_key": SecretStr(key.decode())}
    )
    current = {
        "realm_id": "9341458840889269",
        "environment": "sandbox",
        "tokens": Fernet(key).encrypt(json.dumps({"access_token": "t"}).encode()).decode(),
    }
    sample_data: dict[str, list[dict[str, Any]]] = {
        "Account": [
            {
                "Id": "1",
                "Name": "Accounts Receivable (A/R)",
                "Classification": "Asset",
                "AccountType": "Accounts Receivable",
            },
            {
                "Id": "2",
                "Name": "Accounts Payable (A/P)",
                "Classification": "Liability",
                "AccountType": "Accounts Payable",
            },
            {
                "Id": "3",
                "Name": "Checking",
                "Classification": "Asset",
                "AccountType": "Bank",
            },
            {
                "Id": "4",
                "Name": "Services",
                "Classification": "Revenue",
                "AccountType": "Income",
            },
            {
                "Id": "5",
                "Name": "Sales of Product Income",
                "Classification": "Revenue",
                "AccountType": "Income",
            },
            {
                "Id": "6",
                "Name": "Balanc Test Cloud Hosting",
                "Classification": "Expense",
                "AccountType": "Expense",
            },
            {
                "Id": "7",
                "Name": "Balanc Test Software Subscriptions",
                "Classification": "Expense",
                "AccountType": "Expense",
            },
        ],
        "Customer": [
            {
                "Id": "58",
                "DisplayName": "Balanc Test Customer LLC",
                "PrimaryEmailAddr": {"Address": "billing@balanctestcustomer.example"},
            },
        ],
        "Vendor": [
            {
                "Id": "59",
                "DisplayName": "Balanc Test Supplier Co",
                "PrimaryEmailAddr": {"Address": "ap@balanctestsupplier.example"},
            },
        ],
        "JournalEntry": [
            {
                "Id": "10",
                "DocNumber": "BT-JE-001",
                "TxnDate": "2026-12-06",
                "Line": [
                    {
                        "Amount": 150.0,
                        "DetailType": "JournalEntryLineDetail",
                        "JournalEntryLineDetail": {
                            "PostingType": "Debit",
                            "AccountRef": {"value": "6", "name": "Balanc Test Cloud Hosting"},
                        },
                    },
                    {
                        "Amount": 150.0,
                        "DetailType": "JournalEntryLineDetail",
                        "JournalEntryLineDetail": {
                            "PostingType": "Credit",
                            "AccountRef": {"value": "3", "name": "Checking"},
                        },
                    },
                    {"DetailType": "DescriptionOnly", "Description": "Header note"},
                ],
            }
        ],
        "Invoice": [
            {
                "Id": "1038",
                "DocNumber": "1038",
                "TxnDate": "2026-12-06",
                "DueDate": "2026-12-20",
                "TotalAmt": 1296.0,
                "CustomerRef": {"name": "Balanc Test Customer LLC"},
                "Line": [
                    {
                        "Amount": 1200.0,
                        "SalesItemLineDetail": {
                            "ItemAccountRef": {"value": "4", "name": "Services"}
                        },
                    }
                ],
            }
        ],
        "Bill": [
            {
                "Id": "201",
                "DocNumber": "BT-BILL-001",
                "TxnDate": "2026-12-06",
                "DueDate": "2026-12-20",
                "TotalAmt": 500.0,
                "VendorRef": {"name": "Balanc Test Supplier Co"},
                "Line": [
                    {
                        "Amount": 500.0,
                        "AccountBasedExpenseLineDetail": {
                            "AccountRef": {"value": "6", "name": "Balanc Test Cloud Hosting"}
                        },
                    }
                ],
            }
        ],
        "Payment": [
            # Auto-applied $0 credit-memo payment from QuickBooks must be skipped cleanly
            {
                "Id": "900",
                "TxnDate": "2026-12-06",
                "TotalAmt": 0.0,
                "CustomerRef": {"name": "Balanc Test Customer LLC"},
            },
            {
                "Id": "901",
                "TxnDate": "2026-12-06",
                "TotalAmt": 700.0,
                "CustomerRef": {"name": "Balanc Test Customer LLC"},
                "DepositToAccountRef": {"value": "3", "name": "Checking"},
            },
        ],
    }

    class EmptyResult:
        def scalars(self) -> "EmptyResult":
            return self

        def mappings(self) -> "EmptyResult":
            return self

        def first(self) -> None:
            return None

        def all(self) -> list[Any]:
            return []

        def scalar_one_or_none(self) -> None:
            return None

    class EmptyDB:
        def execute(self, *_args: Any, **_kwargs: Any) -> EmptyResult:
            return EmptyResult()

    monkeypatch.setattr(
        qb,
        "fetch_qb_pages",
        lambda provider_fn, realm, token, entity, **_: list(sample_data.get(entity, [])),
    )
    res = qb.execute_quickbooks_import(
        EmptyDB(),  # type: ignore[arg-type]
        settings,
        uuid4(),
        current,
        cutover_date=date(2026, 12, 6),
        entities=["Account", "Customer", "Vendor", "JournalEntry", "Invoice", "Bill", "Payment"],
        dry_run=True,
        user_id=uuid4(),
    )
    assert res["reconciled"] is True
    assert res["unmapped_accounts"] == []
    assert res["imported_accounts"] == 7
    assert res["imported_parties"] == 2
    assert res["imported_journals"] == 1
    assert res["imported_invoices"] == 1
    assert res["imported_bills"] == 1
    assert res["imported_payments"] == 1
    assert res["total_debit"] == "2646.00"
    assert res["total_credit"] == "2646.00"


def test_quickbooks_party_role_merge_increments_version_for_edit_guard() -> None:
    executed: list[str] = []
    existing_id = uuid4()

    class FakeRes:
        def mappings(self) -> "FakeRes":
            return self

        def first(self) -> dict[str, Any]:
            return {"id": existing_id, "roles": ["customer"], "active": True}

    class FakeDB:
        def execute(self, stmt: Any, *_args: Any, **_kwargs: Any) -> FakeRes:
            executed.append(str(stmt))
            return FakeRes()

    pid, is_new = qb._qb_ensure_party(
        FakeDB(),  # type: ignore[arg-type]
        uuid4(),
        name="Dual Contact",
        email=None,
        role="supplier",
        dry_run=False,
        seen_parties={},
    )
    assert pid == existing_id and is_new is False
    assert any("version = version + 1" in sql for sql in executed)


def test_quickbooks_subledger_journal_links_app_source_id_and_operations() -> None:
    from datetime import date
    from decimal import Decimal

    calls: list[tuple[str, dict[str, Any]]] = []
    jid = uuid4()
    doc_id = uuid4()

    class FakeRes:
        def __init__(self, sql: str) -> None:
            self._sql = sql

        def mappings(self) -> "FakeRes":
            return self

        def one(self) -> dict[str, Any]:
            return {"version": 3, "currency": "PKR"}

        def scalar_one(self) -> UUID:
            return jid

    class FakeDB:
        def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> FakeRes:
            sql = str(stmt)
            calls.append((sql, dict(params or {})))
            return FakeRes(sql)

    out_jid = qb._qb_post_journal(
        FakeDB(),  # type: ignore[arg-type]
        uuid4(),
        accounting_date=date(2026, 12, 6),
        memo="QuickBooks invoice 1038",
        idempotency_key="qb:123:invoice:1038",
        fingerprint="a" * 64,
        lines=[
            {"account_id": str(uuid4()), "position": 1, "debit": "1296.00", "credit": "0.00"},
            {"account_id": str(uuid4()), "position": 2, "debit": "0.00", "credit": "1296.00"},
        ],
        operation_action="trade.issued",
        entity_id=doc_id,
        entity_total=Decimal("1296.00"),
    )
    assert out_jid == jid
    set_calls = [p for sql, p in calls if "set_config('app.source_id'" in sql]
    assert len(set_calls) == 2 and set_calls[0]["sid"] != ""
    op_calls = [(sql, p) for sql, p in calls if "INSERT INTO app.operations" in sql]
    assert len(op_calls) == 1
    assert op_calls[0][1]["id"] == UUID(set_calls[0]["sid"])
    assert op_calls[0][1]["action"] == "trade.issued"
    assert op_calls[0][1]["jid"] == jid
    assert json.loads(op_calls[0][1]["result"])["id"] == str(doc_id)


def test_quickbooks_posting_date_keeps_open_period_and_clamps_pre_cutover() -> None:
    from datetime import date

    periods = [(date(2026, 12, 1), date(2026, 12, 31))]
    exact, adjusted = qb._qb_resolve_posting_date(
        date(2026, 12, 4), periods, date(2026, 12, 6), dry_run=False
    )
    assert exact == date(2026, 12, 4) and adjusted is False

    clamped, adjusted2 = qb._qb_resolve_posting_date(
        date(2025, 8, 15), periods, date(2026, 12, 6), dry_run=False
    )
    assert clamped == date(2026, 12, 6) and adjusted2 is True
