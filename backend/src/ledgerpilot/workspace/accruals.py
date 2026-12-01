"""Month-end accrual detection, balanced GL posting, and Day-1 auto-reversals (Phase K1)."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from ledgerpilot.accounting.models import Account
from ledgerpilot.accounting.schemas import ReversalCreate
from ledgerpilot.accounting.service import reverse as reverse_journal
from ledgerpilot.accounting.service import round_money
from ledgerpilot.audit.service import record
from ledgerpilot.identity.dependencies import Principal
from ledgerpilot.shared import operations as ops
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.tenancy.service import get_business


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


def _pick_default_account(
    db: Session,
    business_id: UUID,
    kind: str,
    keywords: tuple[str, ...],
) -> Account | None:
    accounts = list(
        db.scalars(
            select(Account)
            .where(
                Account.business_id == business_id,
                Account.active.is_(True),
                Account.kind == kind,
                Account.control.is_(None),
            )
            .order_by(Account.code.asc(), Account.id.asc())
        )
    )
    if not accounts:
        return None
    for kw in keywords:
        for acc in accounts:
            if kw in acc.name.lower():
                return acc
    return accounts[0]


def _resolve_accrual_accounts(
    db: Session,
    business_id: UUID,
    expense_account_id: UUID | None,
    accrued_liability_account_id: UUID | None,
) -> tuple[Account, Account]:
    if expense_account_id is not None:
        expense = ops.account(db, business_id, expense_account_id, {"expense"}, plain=True)
    else:
        found_exp = _pick_default_account(
            db, business_id, "expense", ("accru", "operating", "general")
        )
        if found_exp is None:
            raise DomainError(
                "ERR_ACCOUNT",
                "Create an active expense account before posting accruals.",
                422,
            )
        expense = found_exp

    if accrued_liability_account_id is not None:
        liability = ops.account(
            db, business_id, accrued_liability_account_id, {"liability"}, plain=True
        )
    else:
        found_liab = _pick_default_account(
            db, business_id, "liability", ("accru", "other current", "payable")
        )
        if found_liab is None:
            raise DomainError(
                "ERR_ACCOUNT",
                "Create an active accrued liability account before posting accruals.",
                422,
            )
        liability = found_liab

    return expense, liability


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
        "expense_account_id": (
            str(row["expense_account_id"]) if row.get("expense_account_id") else None
        ),
        "accrued_liability_account_id": (
            str(row["accrued_liability_account_id"])
            if row.get("accrued_liability_account_id")
            else None
        ),
        "accrual_journal_id": str(row["accrual_journal_id"]) if row["accrual_journal_id"] else None,
        "reversal_journal_id": (
            str(row["reversal_journal_id"]) if row["reversal_journal_id"] else None
        ),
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
                          expense_account_id, accrued_liability_account_id,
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
                SELECT po.id, po.number, po.supplier_name, po.total,
                       coalesce(
                         (SELECT sum(m.invoiced_amount) FROM app.purchase_order_matches m
                          WHERE m.business_id = po.business_id AND m.purchase_order_id = po.id),
                         0
                       ) AS invoiced
                FROM app.purchase_orders po
                WHERE po.business_id = :bid
                  AND po.status IN ('approved', 'partially_matched')
                  AND po.issue_date <= :period_end
                ORDER BY po.issue_date ASC
                LIMIT 100
                """
            ),
            {"bid": business_id, "period_end": period_end},
        )
        .mappings()
        .all()
    )
    for order in open_orders:
        invoiced = Decimal(str(order["invoiced"]))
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
                       expense_account_id, accrued_liability_account_id,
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
    identity: Principal,
    business_id: UUID,
    candidate_id: UUID,
    *,
    expense_account_id: UUID | None = None,
    accrued_liability_account_id: UUID | None = None,
    idempotency_key: str | None = None,
    expected_version: int | None = None,
) -> dict[str, Any]:
    """Approve an accrual candidate and post a real balanced journal through app.post_journal."""
    row = (
        db.execute(
            text(
                """
                SELECT id, period_end, source_kind, source_id, description,
                       estimated_amount, currency, reverses_on, status,
                       expense_account_id, accrued_liability_account_id,
                       accrual_journal_id, reversal_journal_id
                FROM app.accrual_candidates
                WHERE business_id = :bid AND id = :cid
                FOR UPDATE
                """
            ),
            {"bid": business_id, "cid": candidate_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise DomainError("ERR_NOT_FOUND", "Accrual candidate not found.", 404)
    if row["status"] == "posted" and row["accrual_journal_id"] is not None:
        return {**_candidate_view(row), "idempotent_replay": True}
    if row["status"] != "candidate":
        raise DomainError(
            "ERR_CONFLICT",
            f"Accrual candidate cannot be approved from state '{row['status']}'.",
            409,
        )

    business_snapshot = get_business(db, business_id, lock=True)
    cmd = ops.Command(
        idempotency_key=(idempotency_key or f"accrual-post-{candidate_id.hex}"),
        expected_version=(
            expected_version if expected_version is not None else business_snapshot.version
        ),
    )
    business, previous = ops.begin(db, identity, business_id, cmd, "accrual.posted")
    if previous is not None:
        refreshed = (
            db.execute(
                text(
                    """
                    SELECT id, period_end, source_kind, source_id, description,
                           estimated_amount, currency, reverses_on, status,
                           expense_account_id, accrued_liability_account_id,
                           accrual_journal_id, reversal_journal_id
                    FROM app.accrual_candidates
                    WHERE business_id = :bid AND id = :cid
                    """
                ),
                {"bid": business_id, "cid": candidate_id},
            )
            .mappings()
            .one()
        )
        return {**_candidate_view(refreshed), "idempotent_replay": True}

    expense, liability = _resolve_accrual_accounts(
        db,
        business_id,
        expense_account_id or row["expense_account_id"],
        accrued_liability_account_id or row["accrued_liability_account_id"],
    )
    amount = round_money(Decimal(str(row["estimated_amount"])), business.currency_precision)
    if amount <= Decimal("0"):
        raise DomainError("ERR_VALIDATION", "Accrual amount must be positive.", 422)

    memo = f"Month-end accrual: {row['description']}"[:200]
    jid = ops.publish(
        db,
        identity,
        business,
        cmd,
        row["period_end"],
        memo,
        [ops.line(expense.id, amount, debit=True), ops.line(liability.id, amount, debit=False)],
    )
    updated = (
        db.execute(
            text(
                """
                UPDATE app.accrual_candidates
                SET status = 'posted',
                    expense_account_id = :exp,
                    accrued_liability_account_id = :liab,
                    accrual_journal_id = :jid
                WHERE business_id = :bid AND id = :cid
                RETURNING id, period_end, source_kind, source_id, description,
                          estimated_amount, currency, reverses_on, status,
                          expense_account_id, accrued_liability_account_id,
                          accrual_journal_id, reversal_journal_id
                """
            ),
            {
                "exp": expense.id,
                "liab": liability.id,
                "jid": jid,
                "bid": business_id,
                "cid": candidate_id,
            },
        )
        .mappings()
        .one()
    )
    ops.finish(
        db,
        identity,
        business_id,
        cmd,
        "accrual.posted",
        {"id": str(jid), "candidate_id": str(candidate_id)},
        jid,
    )
    return {**_candidate_view(updated), "idempotent_replay": False}


def run_day1_auto_reversals(
    db: Session,
    identity: Principal,
    business_id: UUID,
    as_of: date,
    *,
    respect_auto_post_policy: bool = False,
) -> dict[str, Any]:
    """Post real balanced Day-1 reversal journals for posted accruals due on or before as_of."""
    from ledgerpilot.workspace.auto_post import should_auto_post

    due_rows = (
        db.execute(
            text(
                """
                SELECT id, period_end, reverses_on, description, estimated_amount,
                       accrual_journal_id
                FROM app.accrual_candidates
                WHERE business_id = :bid
                  AND status = 'posted'
                  AND accrual_journal_id IS NOT NULL
                  AND reversal_journal_id IS NULL
                  AND reverses_on <= :as_of
                ORDER BY reverses_on ASC, id ASC
                FOR UPDATE
                """
            ),
            {"bid": business_id, "as_of": as_of},
        )
        .mappings()
        .all()
    )

    reversed_ids: list[str] = []
    journal_ids: list[str] = []
    skipped_locked: list[str] = []
    skipped_policy: list[str] = []

    for row in due_rows:
        cid = UUID(str(row["id"]))
        amt = Decimal(str(row["estimated_amount"])).quantize(Decimal("0.01"))
        if respect_auto_post_policy:
            allowed, _ = should_auto_post(db, business_id, "accrual_day1_reversal", amt)
            if not allowed:
                skipped_policy.append(str(cid))
                continue

        try:
            with db.begin_nested():
                business = get_business(db, business_id, lock=True)
                req = ReversalCreate(
                    accounting_date=row["reverses_on"],
                    memo=f"Day-1 accrual reversal: {row['description']}"[:200],
                    idempotency_key=f"accrual-rev-{cid.hex}",
                    expected_version=business.version,
                )
                rev_jid = reverse_journal(
                    db,
                    identity,
                    business_id,
                    UUID(str(row["accrual_journal_id"])),
                    req,
                )
                db.execute(
                    text(
                        """
                        UPDATE app.accrual_candidates
                        SET status = 'reversed',
                            reversal_journal_id = :rjid
                        WHERE business_id = :bid AND id = :cid
                        """
                    ),
                    {"rjid": rev_jid, "bid": business_id, "cid": cid},
                )
                record(db, identity.user.id, "accrual.reversed", business_id, rev_jid)
            reversed_ids.append(str(cid))
            journal_ids.append(str(rev_jid))
        except DomainError as exc:
            if exc.code == "ERR_PERIOD_LOCKED":
                skipped_locked.append(str(cid))
                continue
            raise

    return {
        "as_of": as_of.isoformat(),
        "reversed_count": len(reversed_ids),
        "reversed_ids": reversed_ids,
        "journal_ids": journal_ids,
        "skipped_locked_period": skipped_locked,
        "skipped_policy": skipped_policy,
    }
