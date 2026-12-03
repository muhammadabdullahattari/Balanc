"""Estimates / Quotes with 1-click atomic conversion into Invoice drafts or posted Invoices."""

from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import Field, field_validator, model_validator
from sqlalchemy import text
from sqlalchemy.orm import Session

from ledgerpilot.audit.service import record
from ledgerpilot.identity.dependencies import Principal
from ledgerpilot.shared import operations as ops
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.schemas import Schema
from ledgerpilot.tenancy.service import authorize, get_business
from ledgerpilot.trade import drafts as source_drafts
from ledgerpilot.trade import repository as repo
from ledgerpilot.trade import service as trade_service
from ledgerpilot.trade.schemas import DocumentCreate, SourceLine, exact_amount

EstimateStatus = Literal["draft", "sent", "accepted", "declined", "expired", "converted"]


class EstimateLineInput(Schema):
    account_id: UUID
    description: str = Field(min_length=1, max_length=300)
    amount: str
    tax_amount: str = "0"
    tax_account_id: UUID | None = None
    tax_code: str | None = Field(default=None, max_length=40)

    _money = field_validator("amount", "tax_amount")(exact_amount)


class EstimateCreate(Schema):
    number: str = Field(min_length=1, max_length=80)
    customer_id: UUID
    control_account_id: UUID | None = None
    issue_date: date
    expiry_date: date
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    notes: str = Field(default="", max_length=2000)
    lines: list[EstimateLineInput] = Field(min_length=1, max_length=90)

    @model_validator(mode="after")
    def validate_dates(self) -> EstimateCreate:
        if self.expiry_date < self.issue_date:
            raise ValueError("Expiry date cannot precede issue date")
        return self


class EstimateStatusUpdate(Schema):
    status: Literal["draft", "sent", "accepted", "declined", "expired"]
    expected_version: int = Field(ge=0)
    notes: str | None = Field(default=None, max_length=2000)


class EstimateConvertInput(Schema):
    control_account_id: UUID | None = None
    accounting_date: date | None = None
    due_date: date | None = None
    invoice_number: str | None = Field(default=None, max_length=80)
    post_immediately: bool = False
    idempotency_key: str | None = Field(default=None, max_length=100)


def _serialize_estimate(row: Any) -> dict[str, Any]:
    lines = row["lines"]
    if isinstance(lines, str):
        lines = json.loads(lines)
    return {
        "id": str(row["id"]),
        "number": str(row["number"]),
        "customer_id": str(row["customer_id"]),
        "customer_name": str(row.get("customer_name") or ""),
        "control_account_id": str(row["control_account_id"])
        if row.get("control_account_id")
        else None,
        "issue_date": row["issue_date"].isoformat()
        if hasattr(row["issue_date"], "isoformat")
        else str(row["issue_date"]),
        "expiry_date": row["expiry_date"].isoformat()
        if hasattr(row["expiry_date"], "isoformat")
        else str(row["expiry_date"]),
        "status": str(row["status"]),
        "currency": str(row["currency"]),
        "lines": lines or [],
        "subtotal": str(Decimal(str(row["subtotal"])).quantize(Decimal("0.01"))),
        "tax": str(Decimal(str(row["tax"])).quantize(Decimal("0.01"))),
        "total": str(Decimal(str(row["total"])).quantize(Decimal("0.01"))),
        "notes": str(row.get("notes") or ""),
        "converted_document_id": str(row["converted_document_id"])
        if row.get("converted_document_id")
        else None,
        "converted_draft_id": str(row["converted_draft_id"])
        if row.get("converted_draft_id")
        else None,
        "version": int(row["version"]),
        "created_at": row["created_at"].isoformat()
        if hasattr(row.get("created_at"), "isoformat")
        else None,
    }


def list_estimates(
    db: Session,
    bid: UUID,
    *,
    status: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    where_status = "AND e.status = :st" if status else ""
    params: dict[str, Any] = {"bid": bid, "lim": max(1, min(limit, 200))}
    if status:
        params["st"] = status
    rows = (
        db.execute(
            text(
                f"""
                SELECT e.id, e.number, e.customer_id, p.name AS customer_name,
                       e.control_account_id, e.issue_date, e.expiry_date, e.status,
                       e.currency, e.lines, e.subtotal, e.tax, e.total, e.notes,
                       e.converted_document_id, e.converted_draft_id, e.version, e.created_at
                FROM app.estimates e
                LEFT JOIN app.parties p
                  ON p.business_id = e.business_id AND p.id = e.customer_id
                WHERE e.business_id = :bid {where_status}
                ORDER BY e.issue_date DESC, e.created_at DESC
                LIMIT :lim
                """
            ),
            params,
        )
        .mappings()
        .all()
    )
    return [_serialize_estimate(r) for r in rows]


def create_estimate(
    db: Session,
    who: Principal,
    bid: UUID,
    data: EstimateCreate,
) -> dict[str, Any]:
    authorize(db, who, bid, {"owner", "accountant", "bookkeeper"})
    business = get_business(db, bid, lock=True)
    party = repo.party(db, bid, data.customer_id, "customer")
    account_ids = [ln.account_id for ln in data.lines] + [
        ln.tax_account_id for ln in data.lines if ln.tax_account_id
    ]
    if data.control_account_id:
        account_ids.append(data.control_account_id)
    accounts = ops.load_accounts(db, bid, account_ids)
    if data.control_account_id:
        ops.validate_account(accounts.get(data.control_account_id), {"asset"}, "ar")

    subtotal = Decimal("0")
    tax_total = Decimal("0")
    for ln in data.lines:
        amt = ops.money(ln.amount, business)
        tx = ops.money(ln.tax_amount, business, positive=False)
        ops.validate_account(accounts.get(ln.account_id), {"income"}, plain=True)
        if tx > 0:
            if not ln.tax_account_id or not ln.tax_code:
                raise DomainError("ERR_TAX", "Tax lines require tax account and tax code.")
            ops.validate_account(accounts.get(ln.tax_account_id), {"liability"}, "tax")
        subtotal += amt
        tax_total += tx
    total = subtotal + tax_total

    eid = uuid4()
    cur = (data.currency or business.currency).strip().upper()
    row = (
        db.execute(
            text(
                """
                INSERT INTO app.estimates (
                    id, business_id, number, customer_id, control_account_id,
                    issue_date, expiry_date, status, currency, lines,
                    subtotal, tax, total, notes, created_by
                ) VALUES (
                    :id, :bid, :num, :cid, :ctrl,
                    :idate, :edate, 'draft', :cur, CAST(:lines AS jsonb),
                    :sub, :tax, :tot, :notes, :uid
                )
                RETURNING id, number, customer_id, control_account_id, issue_date, expiry_date,
                          status, currency, lines, subtotal, tax, total, notes,
                          converted_document_id, converted_draft_id, version, created_at
                """
            ),
            {
                "id": eid,
                "bid": bid,
                "num": data.number.strip(),
                "cid": data.customer_id,
                "ctrl": data.control_account_id,
                "idate": data.issue_date,
                "edate": data.expiry_date,
                "cur": cur,
                "lines": json.dumps([ln.model_dump(mode="json") for ln in data.lines]),
                "sub": subtotal,
                "tax": tax_total,
                "tot": total,
                "notes": data.notes.strip(),
                "uid": who.user.id,
            },
        )
        .mappings()
        .one()
    )
    record(db, who.user.id, "estimate.created", bid, eid)
    out = dict(row)
    out["customer_name"] = party.name
    return _serialize_estimate(out)


def update_estimate_status(
    db: Session,
    who: Principal,
    bid: UUID,
    estimate_id: UUID,
    data: EstimateStatusUpdate,
) -> dict[str, Any]:
    authorize(db, who, bid, {"owner", "accountant", "bookkeeper"})
    existing = (
        db.execute(
            text(
                """
                SELECT id, status, version, notes
                FROM app.estimates
                WHERE business_id = :bid AND id = :eid
                FOR UPDATE
                """
            ),
            {"bid": bid, "eid": estimate_id},
        )
        .mappings()
        .one_or_none()
    )
    if existing is None:
        raise DomainError("ERR_NOT_FOUND", "Estimate not found.", 404)
    if existing["status"] == "converted":
        raise DomainError("ERR_CONFLICT", "Converted estimates are immutable.", 409)
    if int(existing["version"]) != data.expected_version:
        raise DomainError("ERR_VERSION", "Estimate changed. Reload before retrying.", 409)

    updated = (
        db.execute(
            text(
                """
                UPDATE app.estimates
                SET status = :st,
                    notes = COALESCE(:notes, notes),
                    version = version + 1,
                    updated_at = now()
                WHERE business_id = :bid AND id = :eid
                RETURNING id, number, customer_id, control_account_id, issue_date, expiry_date,
                          status, currency, lines, subtotal, tax, total, notes,
                          converted_document_id, converted_draft_id, version, created_at
                """
            ),
            {
                "bid": bid,
                "eid": estimate_id,
                "st": data.status,
                "notes": data.notes,
            },
        )
        .mappings()
        .one()
    )
    record(db, who.user.id, "estimate.status_updated", bid, estimate_id)
    return _serialize_estimate(updated)


def _resolve_ar_control_account(db: Session, bid: UUID, preferred: UUID | None) -> UUID:
    if preferred is not None:
        return preferred
    found = db.scalar(
        text(
            """
            SELECT id FROM app.accounts
            WHERE business_id = :bid AND active = true AND kind = 'asset' AND control = 'ar'
            ORDER BY code ASC
            LIMIT 1
            """
        ),
        {"bid": bid},
    )
    if found is None:
        raise DomainError(
            "ERR_CONTROL_ACCOUNT",
            "Select an Accounts Receivable control account before converting.",
            422,
        )
    return UUID(str(found))


def convert_estimate_to_invoice(
    db: Session,
    who: Principal,
    bid: UUID,
    estimate_id: UUID,
    data: EstimateConvertInput,
) -> dict[str, Any]:
    """Atomically convert an estimate into a SourceDraft (default) or posted Invoice."""
    authorize(db, who, bid, {"owner", "accountant", "bookkeeper"})
    business = get_business(db, bid, lock=True)
    row = (
        db.execute(
            text(
                """
                SELECT * FROM app.estimates
                WHERE business_id = :bid AND id = :eid
                FOR UPDATE
                """
            ),
            {"bid": bid, "eid": estimate_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise DomainError("ERR_NOT_FOUND", "Estimate not found.", 404)
    if row["status"] == "converted":
        return {
            "estimate_id": str(estimate_id),
            "status": "converted",
            "mode": "posted" if row["converted_document_id"] else "draft",
            "document_id": str(row["converted_document_id"])
            if row["converted_document_id"]
            else None,
            "draft_id": str(row["converted_draft_id"]) if row["converted_draft_id"] else None,
            "idempotent_replay": True,
        }
    if row["status"] in {"declined", "expired"}:
        raise DomainError(
            "ERR_ESTIMATE_STATE",
            f"Cannot convert a {row['status']} estimate.",
            409,
        )

    control_id = _resolve_ar_control_account(
        db,
        bid,
        data.control_account_id
        or (UUID(str(row["control_account_id"])) if row["control_account_id"] else None),
    )
    issue_dt = data.accounting_date or date.today()
    due_dt = data.due_date or (issue_dt + timedelta(days=14))
    if due_dt < issue_dt:
        due_dt = issue_dt
    inv_num = (data.invoice_number or f"INV-FROM-{row['number']}").strip()[:80]
    idem = (data.idempotency_key or f"estimate-convert-{estimate_id}").strip()[:100]
    raw_lines = row["lines"] if isinstance(row["lines"], list) else json.loads(row["lines"])
    source_lines = [SourceLine.model_validate(ln) for ln in raw_lines]

    doc_cmd = DocumentCreate(
        idempotency_key=idem,
        expected_version=business.version,
        kind="invoice",
        number=inv_num,
        party_id=UUID(str(row["customer_id"])),
        accounting_date=issue_dt,
        due_date=due_dt,
        control_account_id=control_id,
        lines=source_lines,
    )

    doc_id: UUID | None = None
    draft_id: UUID | None = None
    if data.post_immediately:
        authorize(db, who, bid, posting=True)
        posted = trade_service.create_document(db, who, bid, doc_cmd)
        doc_id = UUID(str(posted["id"]))
        mode = "posted"
    else:
        draft = source_drafts.create(db, who, bid, doc_cmd)
        draft_id = UUID(str(draft["id"]))
        mode = "draft"

    db.execute(
        text(
            """
            UPDATE app.estimates
            SET status = 'converted',
                converted_document_id = :did,
                converted_draft_id = :drid,
                version = version + 1,
                updated_at = now()
            WHERE business_id = :bid AND id = :eid
            """
        ),
        {"bid": bid, "eid": estimate_id, "did": doc_id, "drid": draft_id},
    )
    record(db, who.user.id, "estimate.converted", bid, estimate_id)
    return {
        "estimate_id": str(estimate_id),
        "status": "converted",
        "mode": mode,
        "invoice_number": inv_num,
        "document_id": str(doc_id) if doc_id else None,
        "draft_id": str(draft_id) if draft_id else None,
        "idempotent_replay": False,
    }
