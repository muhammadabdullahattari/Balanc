"""Autonomous month-end accrual detection and Day-1 auto-reversals (Phase K1 / Module 11)."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from ledgerpilot.shared.errors import DomainError


def next_month_first(period_end: date) -> date:
    """Return the 1st day of the month immediately following period_end."""
    if period_end.month == 12:
        return date(period_end.year + 1, 1, 1)
    return date(period_end.year, period_end.month + 1, 1)


def build_accrual_journal_lines(
    *,
    amount: Decimal,
    expense_label: str = "Accrued Operating Expense",
    liability_label: str = "Accrued Liabilities",
    reverse: bool = False,
) -> list[dict[str, str]]:
    """Build balanced double-entry lines for an accrual or its Day-1 reversal."""
    amt = abs(amount).quantize(Decimal("0.01"))
    if amt <= Decimal("0.00"):
        raise DomainError("ERR_VALIDATION", "Accrual amount must be positive.", 422)
    if not reverse:
        return [
            {"account": expense_label, "debit": str(amt), "credit": "0.00"},
            {"account": liability_label, "debit": "0.00", "credit": str(amt)},
        ]
    return [
        {"account": liability_label, "debit": str(amt), "credit": "0.00"},
        {"account": expense_label, "debit": "0.00", "credit": str(amt)},
    ]


def _unavailable() -> DomainError:
    """Posting an accrual needs a real journal; marking a row would invent one."""
    return DomainError(
        "ERR_FEATURE_UNAVAILABLE",
        "Accruals can be reviewed but not posted yet. Post the entry from the ledger "
        "so that it is recorded with a journal.",
        409,
    )


def _candidate_view(row: Any) -> dict[str, Any]:
    amount = Decimal(str(row["estimated_amount"])).quantize(Decimal("0.01"))
    return {
        "id": str(row["id"]),
        "period_end": row["period_end"].isoformat(),
        "source_kind": row["source_kind"],
        "source_id": row["source_id"],
        "description": row["description"],
        "amount": str(amount),
        "currency": row["currency"],
        "reverses_on": row["reverses_on"].isoformat(),
        "status": row["status"],
        "accrual_journal_id": str(row["accrual_journal_id"]) if row["accrual_journal_id"] else None,
        "reversal_journal_id": str(row["reversal_journal_id"])
        if row["reversal_journal_id"]
        else None,
        "journal_preview": build_accrual_journal_lines(amount=amount),
        "reversal_preview": build_accrual_journal_lines(amount=amount, reverse=True),
    }


def _stage(
    db: Session,
    business_id: UUID,
    *,
    actor_id: UUID,
    period_end: date,
    reverses_on: date,
    source_kind: str,
    source_id: str,
    description: str,
    amount: Decimal,
    currency: str,
) -> dict[str, Any] | None:
    """Insert one candidate, ignoring a source already staged for this period."""
    row = (
        db.execute(
            text(
                """
                INSERT INTO app.accrual_candidates
                    (id, business_id, period_end, reverses_on, source_kind, source_id,
                     description, estimated_amount, currency, status, created_by)
                VALUES
                    (:id, :bid, :pe, :rev, :kind, :sid, :desc, :amt, :ccy,
                     'candidate', :uid)
                ON CONFLICT (business_id, period_end, source_kind, source_id) DO NOTHING
                RETURNING id, period_end, source_kind, source_id, description,
                          estimated_amount, currency, reverses_on, status,
                          accrual_journal_id, reversal_journal_id
                """
            ),
            {
                "id": uuid4(),
                "bid": business_id,
                "pe": period_end,
                "rev": reverses_on,
                "kind": source_kind,
                "sid": source_id,
                "desc": description[:250],
                "amt": amount,
                "ccy": currency[:3],
                "uid": actor_id,
            },
        )
        .mappings()
        .first()
    )
    return _candidate_view(row) if row else None


def scan_month_end_accruals(
    db: Session,
    business_id: UUID,
    period_end: date,
    actor_id: UUID,
) -> list[dict[str, Any]]:
    """Stage accrual candidates from unbilled purchase orders and recurring supplier bills."""
    reverses_on = next_month_first(period_end)
    currency = str(
        db.execute(
            text("SELECT currency FROM app.businesses WHERE id = :bid"), {"bid": business_id}
        ).scalar_one()
    )
    staged: list[dict[str, Any]] = []

    open_orders = (
        db.execute(
            text(
                """
                SELECT id, number, supplier_name, total
                FROM app.purchase_orders
                WHERE business_id = :bid
                  AND status IN ('approved', 'partially_matched')
                  AND issue_date <= :period_end
                ORDER BY issue_date ASC
                LIMIT 100
                """
            ),
            {"bid": business_id, "period_end": period_end},
        )
        .mappings()
        .all()
    )
    for order in open_orders:
        # Only the part of the order that has not been invoiced yet is accrued.
        invoiced = Decimal(
            str(
                db.execute(
                    text(
                        """
                        SELECT coalesce(sum(invoiced_amount), 0)
                        FROM app.purchase_order_matches
                        WHERE business_id = :bid AND purchase_order_id = :poid
                        """
                    ),
                    {"bid": business_id, "poid": order["id"]},
                ).scalar_one()
            )
        )
        remaining = (Decimal(str(order["total"])) - invoiced).quantize(Decimal("0.01"))
        if remaining <= Decimal("0.00"):
            continue
        candidate = _stage(
            db,
            business_id,
            actor_id=actor_id,
            period_end=period_end,
            reverses_on=reverses_on,
            source_kind="open_po",
            source_id=str(order["id"]),
            description=f"Unbilled purchase order {order['number']} ({order['supplier_name']})",
            amount=remaining,
            currency=currency,
        )
        if candidate:
            staged.append(candidate)

    prior_start = (period_end.replace(day=1) - timedelta(days=1)).replace(day=1)
    prior_end = period_end.replace(day=1) - timedelta(days=1)
    recurring = (
        db.execute(
            text(
                """
                SELECT td.id, td.total, p.name AS supplier_name
                FROM app.trade_documents td
                JOIN app.parties p
                  ON p.business_id = td.business_id AND p.id = td.party_id
                WHERE td.business_id = :bid
                  AND td.kind = 'bill'
                  AND td.accounting_date BETWEEN :pstart AND :pend
                  AND NOT EXISTS (
                      SELECT 1 FROM app.trade_documents later
                      WHERE later.business_id = td.business_id
                        AND later.kind = 'bill'
                        AND later.party_id = td.party_id
                        AND later.accounting_date > :pend
                        AND later.accounting_date <= :period_end
                  )
                ORDER BY td.accounting_date ASC
                LIMIT 50
                """
            ),
            {
                "bid": business_id,
                "pstart": prior_start,
                "pend": prior_end,
                "period_end": period_end,
            },
        )
        .mappings()
        .all()
    )
    for bill in recurring:
        amount = Decimal(str(bill["total"])).quantize(Decimal("0.01"))
        if amount <= Decimal("0.00"):
            continue
        candidate = _stage(
            db,
            business_id,
            actor_id=actor_id,
            period_end=period_end,
            reverses_on=reverses_on,
            source_kind="recurring_bill",
            source_id=str(bill["id"]),
            description=f"Recurring accrual for {bill['supplier_name']} (billed last month)",
            amount=amount,
            currency=currency,
        )
        if candidate:
            staged.append(candidate)

    return staged


def list_accrual_candidates(db: Session, business_id: UUID) -> list[dict[str, Any]]:
    rows = (
        db.execute(
            text(
                """
                SELECT id, period_end, source_kind, source_id, description,
                       estimated_amount, currency, reverses_on, status,
                       accrual_journal_id, reversal_journal_id
                FROM app.accrual_candidates
                WHERE business_id = :bid
                ORDER BY period_end DESC, created_at DESC
                LIMIT 200
                """
            ),
            {"bid": business_id},
        )
        .mappings()
        .all()
    )
    return [_candidate_view(r) for r in rows]


def approve_accrual_candidate(
    db: Session,
    business_id: UUID,
    candidate_id: UUID,
) -> dict[str, Any]:
    """Not available: approving would mark a candidate posted without any journal."""
    raise _unavailable()


def run_day1_auto_reversals(
    db: Session,
    business_id: UUID,
    as_of: date,
) -> dict[str, Any]:
    """Not available: reversing would mark an accrual reversed without any journal."""
    raise _unavailable()
