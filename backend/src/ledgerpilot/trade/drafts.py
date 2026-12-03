"""Sales and bill preparation stays separate from authorized financial posting."""

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from pydantic import Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from ledgerpilot.audit.service import record
from ledgerpilot.config import Settings
from ledgerpilot.identity.dependencies import Principal
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.operations import fingerprint
from ledgerpilot.shared.schemas import Schema
from ledgerpilot.tenancy.service import authorize, get_business
from ledgerpilot.trade.models import SourceDraft
from ledgerpilot.trade.schemas import DocumentCreate
from ledgerpilot.trade.service import create_document, document_impact
from ledgerpilot.workspace import projects

_ZERO_UUID = UUID(int=0)
_VALID_KINDS = {"invoice", "bill", "sales_receipt", "customer_credit", "vendor_credit"}


class DraftEdit(Schema):
    expected_version: int = Field(ge=0)
    payload: DocumentCreate


class DraftAction(Schema):
    expected_version: int = Field(ge=0)
    expected_business_version: int = Field(ge=0)


def _safe_uuid(value: Any) -> UUID:
    if isinstance(value, UUID):
        return value
    if isinstance(value, str):
        try:
            return UUID(value)
        except ValueError:
            pass
    return _ZERO_UUID


def _safe_date(value: Any, default: date) -> date:
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            pass
    return default


def _safe_money(value: Any, default: str = "0.00") -> str:
    if value is None:
        return default
    cleaned = str(value).strip().replace(",", "")
    try:
        dec = Decimal(cleaned)
    except InvalidOperation:
        return default
    if dec < 0:
        dec = abs(dec)
    return f"{dec.quantize(Decimal('0.01')):.2f}"


def _normalize_read_payload(item: SourceDraft) -> dict[str, Any]:
    raw = item.payload if isinstance(item.payload, dict) else {}
    try:
        DocumentCreate.model_validate(raw)
        return raw
    except ValidationError:
        pass

    raw_key = str(raw.get("idempotency_key") or item.key or "")
    safe_key = re.sub(r"[^A-Za-z0-9_.-]", "-", raw_key).strip("-")
    if len(safe_key) < 16:
        safe_key = f"draft-{item.id}"
    safe_key = safe_key[:100]

    try:
        expected_version = max(0, int(raw.get("expected_version") or 0))
    except (TypeError, ValueError):
        expected_version = 0

    raw_kind = str(raw.get("kind") or "").strip().lower()
    if raw_kind in _VALID_KINDS:
        kind = raw_kind
    elif raw.get("provider"):
        kind = "invoice"
    else:
        kind = "bill"
    if kind == "sales_receipt" and _safe_uuid(raw.get("bank_account_id")) == _ZERO_UUID:
        kind = "invoice"
    if kind in {"customer_credit", "vendor_credit"} and (
        _safe_uuid(raw.get("original_id")) == _ZERO_UUID
    ):
        kind = "invoice" if kind == "customer_credit" else "bill"

    number_candidate = (
        raw.get("number")
        or raw.get("document_number")
        or (
            f"{raw['provider']}-{raw.get('payout_date', '')}".strip("-")
            if raw.get("provider")
            else ""
        )
        or f"DRAFT-{str(item.id)[:8].upper()}"
    )
    number = str(number_candidate).strip()[:80] or f"DRAFT-{str(item.id)[:8].upper()}"

    today = date.today()
    accounting_dt = _safe_date(
        raw.get("accounting_date") or raw.get("issue_date") or raw.get("payout_date"),
        default=today,
    )
    due_dt = _safe_date(raw.get("due_date"), default=accounting_dt)
    if due_dt < accounting_dt:
        due_dt = accounting_dt

    ccy_raw = str(raw.get("document_currency") or raw.get("currency") or "").strip().upper()
    doc_currency = ccy_raw if len(ccy_raw) == 3 and ccy_raw.isalpha() else None

    amount = _safe_money(
        raw.get("subtotal")
        or raw.get("total")
        or raw.get("amount")
        or raw.get("gross_sales")
        or raw.get("net_payout_clearing"),
        default="0.00",
    )
    tax_amount = _safe_money(raw.get("tax_amount"), default="0.00")

    desc_parts = [
        str(raw.get(k)).strip()
        for k in (
            "vendor_name",
            "party_name",
            "vendor_or_customer",
            "provider",
            "memo",
            "transcript",
            "channel",
            "source",
        )
        if raw.get(k)
    ]
    description = (" — ".join(desc_parts) if desc_parts else "Captured source draft")[:300]

    synthesized: dict[str, Any] = {
        "idempotency_key": safe_key,
        "expected_version": expected_version,
        "kind": kind,
        "number": number,
        "party_id": str(_safe_uuid(raw.get("party_id"))),
        "accounting_date": accounting_dt.isoformat(),
        "due_date": due_dt.isoformat(),
        "control_account_id": str(_safe_uuid(raw.get("control_account_id"))),
        "document_currency": doc_currency,
        "lines": [
            {
                "account_id": str(_ZERO_UUID),
                "description": description,
                "amount": amount,
                "tax_amount": tax_amount,
            }
        ],
    }
    return DocumentCreate.model_validate(synthesized).model_dump(mode="json")


def read(item: SourceDraft) -> dict[str, Any]:
    return {
        "id": str(item.id),
        "payload": _normalize_read_payload(item),
        "status": item.status,
        "version": item.version,
        "document_id": str(item.document_id) if item.document_id else None,
        "prepared_by": str(item.prepared_by),
    }


def get(db: Session, bid: UUID, did: UUID) -> SourceDraft:
    item = db.scalar(
        select(SourceDraft).where(SourceDraft.business_id == bid, SourceDraft.id == did)
    )
    if item is None:
        raise DomainError("ERR_NOT_FOUND", "Source draft not found.", 404)
    return item


def create(db: Session, who: Principal, bid: UUID, data: DocumentCreate) -> dict[str, Any]:
    authorize(db, who, bid, {"owner", "accountant", "bookkeeper"})
    business = get_business(db, bid, lock=True)
    previous = db.scalar(
        select(SourceDraft).where(
            SourceDraft.business_id == bid, SourceDraft.key == data.idempotency_key
        )
    )
    if previous is not None:
        old = DocumentCreate.model_validate(previous.payload)
        if fingerprint(old, "source.draft") != fingerprint(data, "source.draft"):
            raise DomainError("ERR_IDEMPOTENCY_CONFLICT", "Draft key was already used.", 409)
        return read(previous)
    document_impact(db, business, data)
    item = SourceDraft(
        business_id=bid,
        key=data.idempotency_key,
        payload=data.model_dump(mode="json"),
        prepared_by=who.user.id,
    )
    db.add(item)
    db.flush()
    record(db, who.user.id, "source.drafted", bid, item.id)
    return read(item)


def update(db: Session, who: Principal, bid: UUID, did: UUID, data: DraftEdit) -> dict[str, Any]:
    authorize(db, who, bid, {"owner", "accountant", "bookkeeper"})
    business = get_business(db, bid, lock=True)
    item = get(db, bid, did)
    if item.status != "draft" or item.version != data.expected_version:
        raise DomainError("ERR_VERSION", "Draft changed or is no longer editable.", 409)
    if data.payload.idempotency_key != item.key:
        raise DomainError("ERR_DRAFT_KEY", "The source operation key cannot change.")
    if projects.allocation(db, bid, did) is not None:
        raise DomainError(
            "ERR_BILLABLE_DRAFT", "Void and recreate the billable draft to change it.", 409
        )
    document_impact(db, business, data.payload)
    item.payload, item.version = data.payload.model_dump(mode="json"), item.version + 1
    record(db, who.user.id, "source.draft_updated", bid, did)
    return read(item)


def publish(
    db: Session,
    who: Principal,
    bid: UUID,
    did: UUID,
    data: DraftAction,
    settings: Settings,
) -> dict[str, Any]:
    authorize(db, who, bid, posting=True)
    get_business(db, bid, lock=True)
    item = get(db, bid, did)
    if item.status == "issued":
        return {"id": str(item.document_id), "draft_id": str(item.id), "status": "issued"}
    if item.status != "draft" or item.version != data.expected_version:
        raise DomainError("ERR_VERSION", "Draft changed or was voided.", 409)
    reserved = projects.allocation(db, bid, did)
    source = None
    if reserved is not None:
        projects.gate(settings, bid, db)
        source = projects.check_reserved_source(db, bid, reserved)
    try:
        payload = DocumentCreate.model_validate(
            {**item.payload, "expected_version": data.expected_business_version}
        )
    except ValidationError as exc:
        raise DomainError(
            "ERR_DRAFT_INCOMPLETE",
            "This captured draft requires a party and ledger accounts before issuing.",
            422,
        ) from exc
    if payload.party_id == _ZERO_UUID or payload.control_account_id == _ZERO_UUID:
        raise DomainError(
            "ERR_DRAFT_INCOMPLETE",
            "This captured draft requires a party and ledger accounts before issuing.",
            422,
        )
    posted = create_document(db, who, bid, payload)
    item.status, item.document_id = "issued", UUID(str(posted["id"]))
    item.version += 1
    if source is not None:
        db.flush()
        projects.complete(db, bid, did, UUID(str(posted["journal_id"])), source)
    record(db, who.user.id, "source.draft_issued", bid, did)
    return {"id": str(item.document_id), "draft_id": str(item.id), "status": "issued"}


def void(db: Session, who: Principal, bid: UUID, did: UUID, data: DraftAction) -> dict[str, Any]:
    authorize(db, who, bid, {"owner", "accountant", "bookkeeper"})
    get_business(db, bid, lock=True)
    item = get(db, bid, did)
    if item.status != "draft" or item.version != data.expected_version:
        raise DomainError("ERR_VERSION", "Only a current draft may be voided.", 409)
    item.status, item.version = "void", item.version + 1
    if projects.allocation(db, bid, did) is not None:
        db.flush()
        projects.release(db, bid, did)
    record(db, who.user.id, "source.draft_voided", bid, did)
    return read(item)
