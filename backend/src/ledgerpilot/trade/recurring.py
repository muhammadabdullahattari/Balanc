"""Recurring invoice templates driven by the live multi-tenant scheduler & manual trigger."""

from __future__ import annotations

import calendar
import contextlib
import json
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from ledgerpilot.audit.service import record
from ledgerpilot.config import Settings
from ledgerpilot.identity.dependencies import Principal
from ledgerpilot.identity.mail import enqueue_workspace_email
from ledgerpilot.shared import operations as ops
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.schemas import Schema
from ledgerpilot.tenancy.service import authorize, get_business
from ledgerpilot.trade import drafts as source_drafts
from ledgerpilot.trade import repository as repo
from ledgerpilot.trade import service as trade_service
from ledgerpilot.trade.estimates import EstimateLineInput
from ledgerpilot.trade.schemas import DocumentCreate, SourceLine

RecurringCadence = Literal["weekly", "biweekly", "monthly", "quarterly", "yearly"]


def advance_cadence_date(current: date, cadence: RecurringCadence) -> date:
    """Advance next_issue_date deterministically with month-end clamping."""
    if cadence == "weekly":
        return current + timedelta(days=7)
    if cadence == "biweekly":
        return current + timedelta(days=14)
    months = 1 if cadence == "monthly" else (3 if cadence == "quarterly" else 12)
    zero_month = (current.month - 1) + months
    year = current.year + zero_month // 12
    month = (zero_month % 12) + 1
    day = min(current.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


class RecurringTemplateCreate(Schema):
    name: str = Field(min_length=1, max_length=160)
    customer_id: UUID
    control_account_id: UUID
    cadence: RecurringCadence = "monthly"
    next_issue_date: date
    due_days: int = Field(default=14, ge=0, le=365)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    lines: list[EstimateLineInput] = Field(min_length=1, max_length=90)
    auto_post: bool = False
    auto_email: bool = False


class RecurringTemplateUpdate(Schema):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    cadence: RecurringCadence | None = None
    next_issue_date: date | None = None
    due_days: int | None = Field(default=None, ge=0, le=365)
    auto_post: bool | None = None
    auto_email: bool | None = None
    active: bool | None = None


def _serialize_template(row: Any) -> dict[str, Any]:
    lines = row["lines"]
    if isinstance(lines, str):
        lines = json.loads(lines)
    total = sum(
        (
            (Decimal(str(ln.get("amount", "0"))) + Decimal(str(ln.get("tax_amount", "0"))))
            for ln in (lines or [])
        ),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"))
    return {
        "id": str(row["id"]),
        "name": str(row["name"]),
        "customer_id": str(row["customer_id"]),
        "customer_name": str(row.get("customer_name") or ""),
        "customer_email": str(row.get("customer_email") or "") or None,
        "control_account_id": str(row["control_account_id"]),
        "cadence": str(row["cadence"]),
        "next_issue_date": row["next_issue_date"].isoformat()
        if hasattr(row["next_issue_date"], "isoformat")
        else str(row["next_issue_date"]),
        "due_days": int(row["due_days"]),
        "currency": str(row["currency"]),
        "lines": lines or [],
        "total": str(total),
        "auto_post": bool(row["auto_post"]),
        "auto_email": bool(row["auto_email"]),
        "active": bool(row["active"]),
        "generated_count": int(row.get("generated_count") or 0),
        "last_generated_at": row["last_generated_at"].isoformat()
        if hasattr(row.get("last_generated_at"), "isoformat")
        else None,
    }


def list_recurring_templates(db: Session, bid: UUID) -> list[dict[str, Any]]:
    rows = (
        db.execute(
            text(
                """
                SELECT t.*, p.name AS customer_name, p.email AS customer_email
                FROM app.recurring_invoice_templates t
                LEFT JOIN app.parties p
                  ON p.business_id = t.business_id AND p.id = t.customer_id
                WHERE t.business_id = :bid
                ORDER BY t.active DESC, t.next_issue_date ASC, t.created_at DESC
                LIMIT 200
                """
            ),
            {"bid": bid},
        )
        .mappings()
        .all()
    )
    return [_serialize_template(r) for r in rows]


def create_recurring_template(
    db: Session,
    who: Principal,
    bid: UUID,
    data: RecurringTemplateCreate,
) -> dict[str, Any]:
    member = authorize(db, who, bid, {"owner", "accountant", "bookkeeper"})
    if data.auto_post and not (
        member.role == "accountant" or (member.role == "owner" and member.can_post)
    ):
        raise DomainError(
            "ERR_FORBIDDEN",
            "Only members with posting approval may enable auto-posting.",
            403,
        )
    business = get_business(db, bid, lock=True)
    party = repo.party(db, bid, data.customer_id, "customer")
    ids = (
        [data.control_account_id]
        + [ln.account_id for ln in data.lines]
        + [ln.tax_account_id for ln in data.lines if ln.tax_account_id]
    )
    accounts = ops.load_accounts(db, bid, ids)
    ops.validate_account(accounts.get(data.control_account_id), {"asset"}, "ar")
    for ln in data.lines:
        ops.money(ln.amount, business)
        tx = ops.money(ln.tax_amount, business, positive=False)
        ops.validate_account(accounts.get(ln.account_id), {"income"}, plain=True)
        if tx > 0:
            if not ln.tax_account_id or not ln.tax_code:
                raise DomainError("ERR_TAX", "Tax lines require tax account and tax code.")
            ops.validate_account(accounts.get(ln.tax_account_id), {"liability"}, "tax")

    tid = uuid4()
    cur = (data.currency or business.currency).strip().upper()
    row = (
        db.execute(
            text(
                """
                INSERT INTO app.recurring_invoice_templates (
                    id, business_id, name, customer_id, control_account_id,
                    cadence, next_issue_date, due_days, currency, lines,
                    auto_post, auto_email, active, created_by
                ) VALUES (
                    :id, :bid, :name, :cid, :ctrl,
                    :cad, :nxt, :due, :cur, CAST(:lines AS jsonb),
                    :ap, :ae, true, :uid
                )
                RETURNING *
                """
            ),
            {
                "id": tid,
                "bid": bid,
                "name": data.name.strip(),
                "cid": data.customer_id,
                "ctrl": data.control_account_id,
                "cad": data.cadence,
                "nxt": data.next_issue_date,
                "due": data.due_days,
                "cur": cur,
                "lines": json.dumps([ln.model_dump(mode="json") for ln in data.lines]),
                "ap": data.auto_post,
                "ae": data.auto_email,
                "uid": who.user.id,
            },
        )
        .mappings()
        .one()
    )
    record(db, who.user.id, "recurring_invoice.created", bid, tid)
    # Ensure daily recurring_invoices scheduled job exists for this business
    from ledgerpilot.jobs.scheduler import upsert_scheduled_job

    with contextlib.suppress(Exception), db.begin_nested():
        upsert_scheduled_job(
            db,
            business_id=bid,
            actor_id=who.user.id,
            job_kind="recurring_invoices",
            timezone=business.timezone,
            enabled=True,
        )
    out = dict(row)
    out["customer_name"] = party.name
    out["customer_email"] = party.email
    return _serialize_template(out)


def update_recurring_template(
    db: Session,
    who: Principal,
    bid: UUID,
    template_id: UUID,
    data: RecurringTemplateUpdate,
) -> dict[str, Any]:
    member = authorize(db, who, bid, {"owner", "accountant", "bookkeeper"})
    if data.auto_post and not (
        member.role == "accountant" or (member.role == "owner" and member.can_post)
    ):
        raise DomainError(
            "ERR_FORBIDDEN",
            "Only members with posting approval may enable auto-posting.",
            403,
        )
    existing = (
        db.execute(
            text(
                """
                SELECT * FROM app.recurring_invoice_templates
                WHERE business_id = :bid AND id = :tid
                FOR UPDATE
                """
            ),
            {"bid": bid, "tid": template_id},
        )
        .mappings()
        .one_or_none()
    )
    if existing is None:
        raise DomainError("ERR_NOT_FOUND", "Recurring template not found.", 404)

    updated = (
        db.execute(
            text(
                """
                UPDATE app.recurring_invoice_templates
                SET name = COALESCE(:name, name),
                    cadence = COALESCE(:cad, cadence),
                    next_issue_date = COALESCE(:nxt, next_issue_date),
                    due_days = COALESCE(:due, due_days),
                    auto_post = COALESCE(:ap, auto_post),
                    auto_email = COALESCE(:ae, auto_email),
                    active = COALESCE(:act, active),
                    updated_at = now()
                WHERE business_id = :bid AND id = :tid
                RETURNING *
                """
            ),
            {
                "bid": bid,
                "tid": template_id,
                "name": data.name.strip() if data.name else None,
                "cad": data.cadence,
                "nxt": data.next_issue_date,
                "due": data.due_days,
                "ap": data.auto_post,
                "ae": data.auto_email,
                "act": data.active,
            },
        )
        .mappings()
        .one()
    )
    record(db, who.user.id, "recurring_invoice.updated", bid, template_id)
    return _serialize_template(updated)


def _issue_from_template(
    db: Session,
    settings: Settings,
    who: Principal,
    bid: UUID,
    row: Any,
    issue_dt: date,
) -> dict[str, Any]:
    business = get_business(db, bid, lock=True)
    tid = UUID(str(row["id"]))
    seq = int(row["generated_count"]) + 1
    inv_num = f"REC-{str(tid)[:6].upper()}-{issue_dt.strftime('%Y%m%d')}-{seq}"
    due_dt = issue_dt + timedelta(days=int(row["due_days"]))
    idem = f"recurring:{tid}:{issue_dt.isoformat()}"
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
        control_account_id=UUID(str(row["control_account_id"])),
        lines=source_lines,
    )

    can_post = False
    if bool(row["auto_post"]):
        try:
            authorize(db, who, bid, posting=True)
            can_post = True
        except DomainError:
            can_post = False

    if can_post:
        res = trade_service.create_document(db, who, bid, doc_cmd)
        mode = "posted"
        created_id = str(res["id"])
    else:
        res = source_drafts.create(db, who, bid, doc_cmd)
        mode = "draft"
        created_id = str(res["id"])

    cadence: RecurringCadence = row["cadence"]
    next_dt = advance_cadence_date(issue_dt, cadence)
    db.execute(
        text(
            """
            UPDATE app.recurring_invoice_templates
            SET next_issue_date = :nxt,
                last_generated_at = now(),
                generated_count = generated_count + 1,
                updated_at = now()
            WHERE business_id = :bid AND id = :tid
            """
        ),
        {"nxt": next_dt, "bid": bid, "tid": tid},
    )

    emailed = False
    if bool(row["auto_email"]) and row.get("customer_email"):
        total = sum(
            ((Decimal(ln.amount) + Decimal(ln.tax_amount)) for ln in source_lines),
            Decimal("0.00"),
        ).quantize(Decimal("0.01"))
        ok, _prov, _errs, _jid = enqueue_workspace_email(
            db,
            settings,
            business_id=bid,
            actor_id=who.user.id,
            recipient=str(row["customer_email"]),
            subject=f"Invoice {inv_num} from {business.name} ({row['currency']} {total:,.2f})",
            body_text=(
                f"Hello {row.get('customer_name') or 'Customer'},\n\n"
                f"Your scheduled invoice {inv_num} for {row['currency']} {total:,.2f} "
                f"was generated on {issue_dt.isoformat()} and is due on {due_dt.isoformat()}.\n\n"
                f"— {business.name}"
            ),
            tag="recurring_invoice",
            idempotency_key=f"rec-mail:{tid}:{issue_dt.isoformat()}",
            prefer_sync=True,
        )
        emailed = ok

    record(db, who.user.id, "recurring_invoice.generated", bid, tid)
    return {
        "template_id": str(tid),
        "template_name": str(row["name"]),
        "invoice_number": inv_num,
        "mode": mode,
        "created_id": created_id,
        "issue_date": issue_dt.isoformat(),
        "next_issue_date": next_dt.isoformat(),
        "emailed": emailed,
    }


def generate_recurring_now(
    db: Session,
    settings: Settings,
    who: Principal,
    bid: UUID,
    template_id: UUID,
    as_of: date | None = None,
) -> dict[str, Any]:
    authorize(db, who, bid, {"owner", "accountant", "bookkeeper"})
    row = (
        db.execute(
            text(
                """
                SELECT t.*, p.name AS customer_name, p.email AS customer_email
                FROM app.recurring_invoice_templates t
                LEFT JOIN app.parties p
                  ON p.business_id = t.business_id AND p.id = t.customer_id
                WHERE t.business_id = :bid AND t.id = :tid
                FOR UPDATE OF t
                """
            ),
            {"bid": bid, "tid": template_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise DomainError("ERR_NOT_FOUND", "Recurring template not found.", 404)
    return _issue_from_template(db, settings, who, bid, row, as_of or date.today())


def run_due_recurring_invoices(
    db: Session,
    settings: Settings,
    who: Principal,
    bid: UUID,
    as_of: date,
) -> tuple[int, dict[str, Any]]:
    rows = (
        db.execute(
            text(
                """
                SELECT t.*, p.name AS customer_name, p.email AS customer_email
                FROM app.recurring_invoice_templates t
                LEFT JOIN app.parties p
                  ON p.business_id = t.business_id AND p.id = t.customer_id
                WHERE t.business_id = :bid
                  AND t.active = true
                  AND t.next_issue_date <= :as_of
                ORDER BY t.next_issue_date ASC
                LIMIT 50
                FOR UPDATE OF t
                """
            ),
            {"bid": bid, "as_of": as_of},
        )
        .mappings()
        .all()
    )
    generated: list[dict[str, Any]] = []
    for row in rows:
        generated.append(_issue_from_template(db, settings, who, bid, row, row["next_issue_date"]))
    return len(generated), {
        "as_of": as_of.isoformat(),
        "generated_count": len(generated),
        "items": generated,
    }
