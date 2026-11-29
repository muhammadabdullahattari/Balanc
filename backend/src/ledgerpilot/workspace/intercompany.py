"""Multi-entity intercompany mirror posting & elimination reconciliation (Phase M3 / Module 6)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from ledgerpilot.shared.errors import DomainError


def verify_dual_membership(
    db: Session,
    user_id: UUID,
    business_a_id: UUID,
    business_b_id: UUID,
) -> None:
    """Ensure the acting user holds active owner/accountant membership in BOTH businesses."""
    if business_a_id == business_b_id:
        raise DomainError(
            "ERR_VALIDATION", "Intercompany link requires two distinct businesses.", 422
        )
    rows = (
        db.execute(
            text(
                """
                SELECT business_id, role
                FROM app.memberships
                WHERE user_id = :uid
                  AND business_id IN (:ba, :bb)
                  AND active IS TRUE
                  AND role IN ('owner', 'accountant')
                """
            ),
            {"uid": user_id, "ba": business_a_id, "bb": business_b_id},
        )
        .mappings()
        .all()
    )
    found = {r["business_id"] for r in rows}
    if business_a_id not in found or business_b_id not in found:
        raise DomainError(
            "ERR_FORBIDDEN",
            "Owner or accountant membership in both businesses is required for intercompany links.",
            403,
        )


def create_intercompany_link(
    db: Session,
    *,
    user_id: UUID,
    business_id: UUID,
    counterparty_business_id: UUID,
    ic_receivable_account_id: UUID | None = None,
    ic_revenue_account_id: UUID | None = None,
) -> dict[str, Any]:
    verify_dual_membership(db, user_id, business_id, counterparty_business_id)
    row = (
        db.execute(
            text(
                """
                INSERT INTO app.intercompany_links
                    (id, business_id, counterparty_business_id, ic_receivable_account_id,
                     ic_revenue_account_id, status, created_by)
                VALUES (:id, :bid, :cbid, :recv, :rev, 'active', :uid)
                ON CONFLICT (business_id, counterparty_business_id)
                DO UPDATE SET
                    ic_receivable_account_id = COALESCE(
                        EXCLUDED.ic_receivable_account_id,
                        app.intercompany_links.ic_receivable_account_id
                    ),
                    ic_revenue_account_id = COALESCE(
                        EXCLUDED.ic_revenue_account_id,
                        app.intercompany_links.ic_revenue_account_id
                    ),
                    status = 'active'
                RETURNING id, business_id, counterparty_business_id, status
                """
            ),
            {
                "id": uuid4(),
                "bid": business_id,
                "cbid": counterparty_business_id,
                "recv": ic_receivable_account_id,
                "rev": ic_revenue_account_id,
                "uid": user_id,
            },
        )
        .mappings()
        .one()
    )
    return {
        "id": str(row["id"]),
        "business_id": str(row["business_id"]),
        "counterparty_business_id": str(row["counterparty_business_id"]),
        "status": row["status"],
    }


def build_intercompany_mirror_entries(
    *,
    entity_a_name: str,
    entity_b_name: str,
    amount: Decimal,
    currency: str = "USD",
    fx_rate_to_b: Decimal = Decimal("1.000000"),
    description: str = "Intercompany management fee",
    posting_date: date | None = None,
) -> dict[str, Any]:
    """Build balanced Entity A (Due From) and Entity B (Due To) mirror + elimination entries."""
    amt_a = Decimal(str(amount)).quantize(Decimal("0.01"))
    if amt_a <= Decimal("0.00"):
        raise DomainError("ERR_VALIDATION", "Intercompany amount must be positive.", 422)
    amt_b = (amt_a * Decimal(str(fx_rate_to_b))).quantize(Decimal("0.01"))
    pdate = (posting_date or date.today()).isoformat()
    return {
        "posting_date": pdate,
        "description": description,
        "currency": currency.upper()[:3],
        "entity_a_entry": {
            "entity": entity_a_name,
            "lines": [
                {"account": f"Due From {entity_b_name}", "debit": str(amt_a), "credit": "0.00"},
                {"account": "Intercompany Revenue", "debit": "0.00", "credit": str(amt_a)},
            ],
        },
        "entity_b_mirror_entry": {
            "entity": entity_b_name,
            "lines": [
                {"account": "Intercompany Expense", "debit": str(amt_b), "credit": "0.00"},
                {"account": f"Due To {entity_a_name}", "debit": "0.00", "credit": str(amt_b)},
            ],
        },
        "elimination_entry": {
            "lines": [
                {"account": "Intercompany Revenue", "debit": str(amt_a), "credit": "0.00"},
                {"account": "Intercompany Expense", "debit": "0.00", "credit": str(amt_a)},
                {"account": f"Due To {entity_a_name}", "debit": str(amt_a), "credit": "0.00"},
                {"account": f"Due From {entity_b_name}", "debit": "0.00", "credit": str(amt_a)},
            ],
            "eliminates_to_zero": True,
        },
    }


def record_intercompany_pair(
    db: Session,
    *,
    user_id: UUID,
    business_id: UUID,
    counterparty_business_id: UUID,
    source_journal_id: UUID,
    reference: str,
    accounting_date: date,
    amount: Decimal,
    currency: str = "USD",
) -> dict[str, Any]:
    """Record one side of an intercompany transaction against a journal of this business."""
    verify_dual_membership(db, user_id, business_id, counterparty_business_id)
    journal_date = db.execute(
        text("SELECT accounting_date FROM app.journals WHERE business_id = :bid AND id = :jid"),
        {"bid": business_id, "jid": source_journal_id},
    ).scalar_one_or_none()
    if journal_date is None:
        raise DomainError("ERR_NOT_FOUND", "Source journal not found in this business.", 404)
    amt = Decimal(str(amount)).quantize(Decimal("0.01"))
    row = (
        db.execute(
            text(
                """
                INSERT INTO app.intercompany_pairs
                    (id, business_id, counterparty_business_id, reference, accounting_date,
                     amount, currency, source_journal_or_doc_id, status, created_by)
                VALUES (:id, :bid, :cbid, :ref, :adate, :amt, :ccy, :sjid, 'mirrored', :uid)
                ON CONFLICT (business_id, counterparty_business_id, reference)
                DO UPDATE SET
                    amount = EXCLUDED.amount,
                    accounting_date = EXCLUDED.accounting_date,
                    source_journal_or_doc_id = EXCLUDED.source_journal_or_doc_id
                RETURNING id, reference, accounting_date, amount, currency, status
                """
            ),
            {
                "id": uuid4(),
                "bid": business_id,
                "cbid": counterparty_business_id,
                "ref": reference[:200],
                "adate": accounting_date,
                "amt": amt,
                "ccy": currency.upper()[:3],
                "sjid": source_journal_id,
                "uid": user_id,
            },
        )
        .mappings()
        .one()
    )
    return {
        "id": str(row["id"]),
        "reference": row["reference"],
        "accounting_date": row["accounting_date"].isoformat(),
        "status": row["status"],
        "amount": str(Decimal(str(row["amount"])).quantize(Decimal("0.01"))),
        "currency": row["currency"],
        "counterparty_mirror_posted": False,
    }


def list_intercompany_pairs(db: Session, business_id: UUID) -> list[dict[str, Any]]:
    rows = (
        db.execute(
            text(
                """
                SELECT id, counterparty_business_id, reference, accounting_date,
                       source_journal_or_doc_id, mirror_draft_id, amount, currency,
                       status, created_at
                FROM app.intercompany_pairs
                WHERE business_id = :bid
                ORDER BY created_at DESC
                LIMIT 200
                """
            ),
            {"bid": business_id},
        )
        .mappings()
        .all()
    )
    return [
        {
            "id": str(r["id"]),
            "counterparty_business_id": str(r["counterparty_business_id"]),
            "reference": r["reference"],
            "accounting_date": r["accounting_date"].isoformat(),
            "source_journal_id": str(r["source_journal_or_doc_id"])
            if r["source_journal_or_doc_id"]
            else None,
            "mirror_draft_id": str(r["mirror_draft_id"]) if r["mirror_draft_id"] else None,
            "amount": str(Decimal(str(r["amount"])).quantize(Decimal("0.01"))),
            "currency": r["currency"],
            "status": r["status"],
            "created_at": r["created_at"].isoformat(),
        }
        for r in rows
    ]
