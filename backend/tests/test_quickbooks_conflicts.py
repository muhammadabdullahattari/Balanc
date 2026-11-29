"""A QuickBooks entry changed after import is reported as a conflict, never skipped silently."""

import json
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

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
