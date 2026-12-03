"""Ledger-backed reports and allocation-based cash recognition with source drill-down."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any, Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import case, func, select, text
from sqlalchemy.orm import Session

from ledgerpilot.accounting.models import Account, Journal, JournalLine
from ledgerpilot.accounting.money import allocate
from ledgerpilot.identity.security import now
from ledgerpilot.reports.models import BalanceSummary
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.query_limits import bounded_rows, bounded_scalars
from ledgerpilot.tenancy.models import Business
from ledgerpilot.tenancy.service import get_business
from ledgerpilot.trade import repository as repo
from ledgerpilot.trade.models import Allocation, Loan, LoanMovement, Payment, TradeDocument
from ledgerpilot.workspace.models import AdvanceApplication, ReportRun
from ledgerpilot.workspace.opening_cash import OpeningSources


def context(
    db: Session, bid: UUID, as_of: date, basis: str, business: Business | None = None
) -> dict[str, Any]:
    business = business or get_business(db, bid)
    return {
        "report_id": str(uuid4()),
        "as_of": as_of,
        "basis": basis,
        "currency": business.currency,
        "timezone": business.timezone,
        "book": "local",
        "policy": "reviewed-source-amounts-no-statutory-filing",
    }


def refresh_balance_summaries(db: Session, bid: UUID, current_version: int | None = None) -> int:
    """Refresh materialized balance summaries for a workspace from posted journal lines."""
    if current_version is None:
        current_version = db.execute(
            text("SELECT version FROM app.businesses WHERE id = :b"),
            {"b": bid},
        ).scalar_one()

    row_count: int = db.execute(
        text("SELECT app.refresh_balance_summaries(:b, :v)"),
        {"b": bid, "v": current_version},
    ).scalar_one()
    return row_count


def get_materialized_balances(
    db: Session, bid: UUID, account_ids: list[UUID] | None = None
) -> dict[UUID, Decimal]:
    """Retrieve or refresh materialized balance summaries tied to workspace ledger version."""
    b_version: int = db.execute(
        text("SELECT version FROM app.businesses WHERE id = :b"),
        {"b": bid},
    ).scalar_one()

    summary_version = db.execute(
        text("SELECT ledger_version FROM app.balance_summaries WHERE business_id = :b LIMIT 1"),
        {"b": bid},
    ).scalar_one_or_none()

    if summary_version is None or summary_version != b_version:
        refresh_balance_summaries(db, bid, b_version)

    query = select(BalanceSummary.account_id, BalanceSummary.net_balance).where(
        BalanceSummary.business_id == bid
    )
    if account_ids is not None:
        query = query.where(BalanceSummary.account_id.in_(account_ids))

    return {aid: net for aid, net in db.execute(query).tuples().all()}


def balances(
    db: Session, bid: UUID, as_of: date, account_ids: list[UUID] | None = None
) -> dict[UUID, Decimal]:
    if as_of >= date.today():
        try:
            with db.begin_nested():
                return get_materialized_balances(db, bid, account_ids)
        except Exception:
            pass

    account_filter = () if account_ids is None else (JournalLine.account_id.in_(account_ids),)
    return {
        aid: amount
        for aid, amount in bounded_rows(
            db,
            select(JournalLine.account_id, func.sum(JournalLine.debit - JournalLine.credit))
            .join(
                Journal,
                (Journal.id == JournalLine.journal_id)
                & (Journal.business_id == JournalLine.business_id),
            )
            .where(
                Journal.business_id == bid,
                Journal.status == "posted",
                Journal.accounting_date <= as_of,
                *account_filter,
            )
            .group_by(JournalLine.account_id),
        )
    }


def balance_snapshots(
    db: Session, bid: UUID, dates: list[date], account_ids: list[UUID] | None = None
) -> dict[date, dict[UUID, Decimal]]:
    """Read posted balances for bounded checkpoints in one grouped query."""
    dates = sorted(set(dates))
    if len(dates) > 14:
        raise DomainError(
            "ERR_QUOTA", "The pilot report supports at most 14 date checkpoints.", 413
        )
    values: dict[date, dict[UUID, Decimal]] = {day: {} for day in dates}
    if not dates:
        return values
    account_filter = () if account_ids is None else (JournalLine.account_id.in_(account_ids),)
    amounts = [
        func.coalesce(
            func.sum(JournalLine.debit - JournalLine.credit).filter(Journal.accounting_date <= day),
            0,
        )
        for day in dates
    ]
    for aid, *totals in bounded_rows(
        db,
        select(JournalLine.account_id, *amounts)
        .join(
            Journal,
            (Journal.id == JournalLine.journal_id)
            & (Journal.business_id == JournalLine.business_id),
        )
        .where(
            Journal.business_id == bid,
            Journal.status == "posted",
            Journal.accounting_date <= dates[-1],
            *account_filter,
        )
        .group_by(JournalLine.account_id),
    ):
        for day, amount in zip(dates, totals, strict=True):
            values[day][aid] = amount
    return values


@dataclass
class CashSources:
    business: Business
    accounts: list[Account]
    documents: list[TradeDocument]
    applications: list[tuple[UUID, date, Decimal]]
    allocations: list[tuple[UUID, date, Decimal]]
    payments: list[Payment]
    openings: OpeningSources

    @classmethod
    def load(
        cls, db: Session, bid: UUID, end: date, business: Business, accounts: list[Account]
    ) -> "CashSources":
        return cls(
            business,
            accounts,
            bounded_scalars(
                db,
                select(TradeDocument).where(
                    TradeDocument.business_id == bid, TradeDocument.accounting_date <= end
                ),
            ),
            [
                (did, day, amount)
                for did, day, amount in bounded_rows(
                    db,
                    select(
                        AdvanceApplication.document_id,
                        AdvanceApplication.accounting_date,
                        func.sum(AdvanceApplication.amount),
                    )
                    .where(
                        AdvanceApplication.business_id == bid,
                        AdvanceApplication.accounting_date <= end,
                    )
                    .group_by(AdvanceApplication.document_id, AdvanceApplication.accounting_date),
                )
            ],
            [
                (did, day, amount)
                for did, day, amount in bounded_rows(
                    db,
                    select(
                        Allocation.document_id,
                        Allocation.accounting_date,
                        func.sum(Allocation.amount),
                    )
                    .where(Allocation.business_id == bid, Allocation.accounting_date <= end)
                    .group_by(Allocation.document_id, Allocation.accounting_date),
                )
            ],
            bounded_scalars(
                db,
                select(Payment).where(
                    Payment.business_id == bid,
                    Payment.accounting_date <= end,
                    Payment.kind.in_(["customer_refund", "vendor_refund"]),
                ),
            ),
            OpeningSources.load(db, bid, end, business.currency_precision),
        )


@dataclass
class FinancialInputs:
    """Explicit read-only inputs for one calculation; never cached on pooled sessions."""

    business: Business
    accounts: list[Account]
    ledger: dict[date, dict[UUID, Decimal]]
    cash: CashSources | None

    @classmethod
    def load(cls, db: Session, bid: UUID, dates: list[date], basis: str) -> "FinancialInputs":
        business = get_business(db, bid)
        accounts = bounded_scalars(
            db, select(Account).where(Account.business_id == bid).order_by(Account.code)
        )
        return cls(
            business,
            accounts,
            balance_snapshots(db, bid, dates),
            CashSources.load(db, bid, max(dates), business, accounts) if basis == "cash" else None,
        )


def cash_adjustments(
    db: Session,
    bid: UUID,
    as_of: date,
    sources: CashSources | None = None,
    ledger: dict[UUID, Decimal] | None = None,
) -> dict[UUID, Decimal]:
    """Convert tracked trade accruals to realized cash, preserving exact remainder.

    Explicit manual journals remain approved exceptions. Refunds recognize the
    original payment's categories on the refund date. Tax is allocated separately.
    """
    if sources is None:
        business = get_business(db, bid)
        accounts = bounded_scalars(db, select(Account).where(Account.business_id == bid))
        sources = CashSources.load(db, bid, as_of, business, accounts)
    business = sources.business
    docs = [doc for doc in sources.documents if doc.accounting_date <= as_of]
    realized: dict[UUID, Decimal] = defaultdict(Decimal)
    for did, day, amount in sources.applications:
        if day <= as_of:
            realized[did] += amount
    for did, day, amount in sources.allocations:
        if day <= as_of:
            realized[did] += amount
    payments = [payment for payment in sources.payments if payment.accounting_date <= as_of]
    for payment in payments:
        if payment.kind in {"customer_refund", "vendor_refund"}:
            for allocation in payment.allocations:
                if not allocation.get("credit_note_id"):
                    raise DomainError(
                        "ERR_CASH_POLICY", "A refund requires its credited source.", 409
                    )
                realized[UUID(allocation["credit_note_id"])] -= Decimal(allocation["amount"])
    from ledgerpilot.workspace.opening_cash import adjustments

    skip, opening_changes = adjustments(db, bid, as_of, docs, realized, payments, sources.openings)
    adjustment: dict[UUID, Decimal] = defaultdict(Decimal, opening_changes)
    for doc in docs:
        if doc.kind == "sales_receipt" or doc.id in skip:
            continue
        sale = doc.kind in {"invoice", "customer_credit"}
        credit = doc.kind in {"customer_credit", "vendor_credit"}
        target = realized[doc.id]
        # Cash refunds recognize their own credit categories and tax components.
        accrual = -doc.total if credit else doc.total
        difference = target - accrual
        if not difference:
            continue
        components: list[tuple[UUID, Decimal]] = []
        for row in doc.lines:
            components.append((UUID(row["account_id"]), Decimal(row["amount"])))
            if Decimal(row["tax_amount"]):
                components.append((UUID(row["tax_account_id"]), Decimal(row["tax_amount"])))
        parts = allocate(abs(difference), [v for _, v in components], business.currency_precision)
        sign = Decimal(1) if difference > 0 else Decimal(-1)
        for (aid, _), part in zip(components, parts, strict=True):
            adjustment[aid] += part * sign * (-1 if sale else 1)
        adjustment[doc.control_account_id] += difference * (1 if sale else -1)
    # Avoid silently treating unmatched historic control entries as recognized cash.
    controls = {a.id for a in sources.accounts if a.control in {"ar", "ap"}}
    if ledger is None:
        ledger = balances(db, bid, as_of)
    if any(ledger.get(aid, Decimal(0)) + adjustment.get(aid, Decimal(0)) != 0 for aid in controls):
        raise DomainError(
            "ERR_CASH_POLICY", "Unmatched AR/AP entries require an approved cash exception.", 409
        )
    return adjustment


def financial(
    db: Session,
    bid: UUID,
    start: date,
    end: date,
    basis: str,
    kind: str,
    *,
    inputs: FinancialInputs | None = None,
) -> dict[str, Any]:
    if end < start or start == date.min or end == date.max:
        raise DomainError("ERR_DATE_RANGE", "Report dates must be ordered.")
    if inputs is None:
        inputs = FinancialInputs.load(db, bid, [end, start - timedelta(days=1)], basis)
    accounts = inputs.accounts
    closing = inputs.ledger[end].copy()
    opening = inputs.ledger[start - timedelta(days=1)].copy()
    if basis == "cash":
        for aid, value in cash_adjustments(db, bid, end, inputs.cash, inputs.ledger[end]).items():
            closing[aid] = closing.get(aid, Decimal(0)) + value
        for aid, value in cash_adjustments(
            db,
            bid,
            start - timedelta(days=1),
            inputs.cash,
            inputs.ledger[start - timedelta(days=1)],
        ).items():
            opening[aid] = opening.get(aid, Decimal(0)) + value
    rows = []
    income, expense = Decimal(0), Decimal(0)
    for account in accounts:
        value = closing.get(account.id, Decimal(0))
        if account.kind in {"income", "expense"}:
            movement = value - opening.get(account.id, Decimal(0))
            if account.kind == "income":
                income -= movement
            else:
                expense += movement
            if kind == "profit-loss":
                rows.append(
                    {
                        "account_id": str(account.id),
                        "code": account.code,
                        "name": account.name,
                        "kind": account.kind,
                        "amount": str(-movement if account.kind == "income" else movement),
                    }
                )
        elif kind == "balance-sheet":
            rows.append(
                {
                    "account_id": str(account.id),
                    "code": account.code,
                    "name": account.name,
                    "kind": account.kind,
                    "amount": str(value if account.kind == "asset" else -value),
                }
            )
    result = {
        **context(db, bid, end, basis, inputs.business),
        "start_date": start,
        "kind": kind,
        "items": rows,
        "income": str(income),
        "expense": str(expense),
        "net_profit": str(income - expense),
        "opening_cash_policy_ids": sorted(db.info.get("opening_cash_policy_ids", set())),
    }
    if kind == "balance-sheet":
        retained = -sum(
            (closing.get(a.id, Decimal(0)) for a in accounts if a.kind in {"income", "expense"}),
            Decimal(0),
        )
        result["retained_earnings"] = str(retained)
        result["balanced"] = sum(closing.values(), Decimal(0)) == 0
    return result


def aging(
    db: Session,
    bid: UUID,
    as_of: date,
    kind: str,
    *,
    outstanding: dict[UUID, Decimal] | None = None,
) -> dict[str, Any]:
    due = outstanding if outstanding is not None else repo.due(db, bid, as_of)
    rows = list(
        db.scalars(
            select(TradeDocument)
            .where(
                TradeDocument.business_id == bid,
                TradeDocument.kind == kind,
                TradeDocument.accounting_date <= as_of,
            )
            .order_by(TradeDocument.due_date, TradeDocument.id)
            .limit(10001)
        )
    )
    if len(rows) > 10000:
        raise DomainError(
            "ERR_QUOTA", "Narrow the pilot report scope or request an export job.", 413
        )
    items: list[dict[str, Any]] = []
    for row in rows:
        amount = due.get(row.id, Decimal(0))
        if not amount:
            continue
        days = (as_of - row.due_date).days
        bucket = (
            "current"
            if days <= 0
            else "1-30"
            if days <= 30
            else "31-60"
            if days <= 60
            else "61-90"
            if days <= 90
            else "90+"
        )
        items.append(
            {
                "document_id": str(row.id),
                "party_id": str(row.party_id),
                "number": row.number,
                "due_date": row.due_date,
                "disputed": row.disputed,
                "bucket": "credit" if amount < 0 else bucket,
                "outstanding": str(amount),
            }
        )
    return {
        **context(db, bid, as_of, "operational_accrual"),
        "items": items,
        "total": str(sum((Decimal(i["outstanding"]) for i in items), Decimal(0))),
    }


def controls(
    db: Session,
    bid: UUID,
    as_of: date,
    *,
    outstanding: dict[UUID, Decimal] | None = None,
    ledger: dict[UUID, Decimal] | None = None,
    accounts: list[Account] | None = None,
    business: Business | None = None,
) -> dict[str, Any]:
    """Tie AR, AP and loan control accounts to their subledgers.

    Callers that already hold the posted balances at ``as_of``, the chart of accounts
    or the business pass them in instead of having them read again.
    """
    if ledger is None:
        ledger = balances(db, bid, as_of)
    source: dict[UUID, Decimal] = defaultdict(Decimal)
    due = outstanding if outstanding is not None else repo.due(db, bid, as_of)
    for item in bounded_scalars(
        db,
        select(TradeDocument).where(
            TradeDocument.business_id == bid,
            TradeDocument.kind.in_(["invoice", "bill"]),
            TradeDocument.accounting_date <= as_of,
        ),
    ):
        source[item.control_account_id] += due[item.id] * (1 if item.kind == "invoice" else -1)
    movements = (
        select(
            Loan.control_account_id,
            Loan.direction,
            func.sum(
                case(
                    (
                        LoanMovement.kind.in_(["drawdown", "opening", "opening_increase"]),
                        LoanMovement.principal,
                    ),
                    else_=-LoanMovement.principal,
                )
            ),
        )
        .join(
            LoanMovement,
            (Loan.id == LoanMovement.loan_id) & (Loan.business_id == LoanMovement.business_id),
        )
        .where(
            Loan.business_id == bid,
            LoanMovement.accounting_date <= as_of,
        )
        .group_by(Loan.control_account_id, Loan.direction)
    )
    for aid, direction, amount in bounded_rows(db, movements):
        source[UUID(str(aid))] += Decimal(str(amount)) * (-1 if direction == "payable" else 1)
    control_kinds = ("ar", "ap", "loan_payable", "loan_receivable")
    control_accounts = (
        sorted((a for a in accounts if a.control in control_kinds), key=lambda a: a.code)
        if accounts is not None
        else bounded_scalars(
            db,
            select(Account)
            .where(Account.business_id == bid, Account.control.in_(control_kinds))
            .order_by(Account.code),
        )
    )
    items: list[dict[str, Any]] = []
    for account in control_accounts:
        gl, sl = ledger.get(account.id, Decimal(0)), source[account.id]
        items.append(
            {
                "account_id": str(account.id),
                "control": account.control,
                "ledger_balance": str(gl),
                "subledger_balance": str(sl),
                "difference": str(gl - sl),
                "balanced": gl == sl,
            }
        )
    return {
        **context(db, bid, as_of, "accrual", business),
        "items": items,
        "balanced": all(i["balanced"] for i in items),
    }


def profit_variance(db: Session, bid: UUID, current_id: UUID, previous_id: UUID) -> dict[str, Any]:
    reports = {
        report.id: report.result
        for report in db.scalars(
            select(ReportRun).where(
                ReportRun.business_id == bid,
                ReportRun.id.in_([current_id, previous_id]),
                ReportRun.kind == "profit-loss",
            )
        )
    }
    if current_id not in reports or previous_id not in reports:
        raise DomainError("ERR_NOT_FOUND", "Profit and loss report not found.", 404)
    current, previous = reports[current_id], reports[previous_id]
    current_start, current_end = (date.fromisoformat(current[k]) for k in ("start_date", "as_of"))
    previous_start, previous_end = (
        date.fromisoformat(previous[k]) for k in ("start_date", "as_of")
    )
    if (
        previous_end >= current_start
        or current_end - current_start != previous_end - previous_start
        or any(current[k] != previous[k] for k in ("basis", "currency", "book", "policy"))
    ):
        raise DomainError(
            "ERR_REPORT_COMPARISON",
            "Choose non-overlapping periods of equal length with matching report settings.",
            422,
        )
    contributions: dict[str, Decimal] = defaultdict(Decimal)
    names = {}
    for report, direction in ((previous, -1), (current, 1)):
        for row in report["items"]:
            aid = row["account_id"]
            names[aid] = row["name"]
            sign = 1 if row["kind"] == "income" else -1
            contributions[aid] += Decimal(row["amount"]) * sign * direction
    ranked = sorted(contributions, key=lambda aid: (-abs(contributions[aid]), aid))
    return {
        "current_report_id": current_id,
        "previous_report_id": previous_id,
        "currency": current["currency"],
        "basis": current["basis"],
        "net_profit_change": str(Decimal(current["net_profit"]) - Decimal(previous["net_profit"])),
        "income_change": str(Decimal(current["income"]) - Decimal(previous["income"])),
        "expense_change": str(Decimal(current["expense"]) - Decimal(previous["expense"])),
        "drivers": [
            {"account_id": aid, "name": names[aid], "contribution": str(contributions[aid])}
            for aid in ranked[:5]
            if contributions[aid]
        ],
    }


def evaluate_forecast(db: Session, bid: UUID, report_id: UUID) -> dict[str, Any]:
    stored = db.scalar(
        select(ReportRun).where(
            ReportRun.business_id == bid,
            ReportRun.id == report_id,
            ReportRun.kind == "deterministic_cash_plan",
        )
    )
    if stored is None:
        raise DomainError("ERR_NOT_FOUND", "Saved cash forecast not found.", 404)
    report = stored.result
    if report.get("scenario") or not report.get("cash_account_ids"):
        raise DomainError(
            "ERR_FORECAST_EVALUATION",
            "Choose a baseline forecast saved with its cash account selection.",
            422,
        )
    timezone = ZoneInfo(report["timezone"])
    as_of = date.fromisoformat(report["as_of"])
    if stored.created_at.astimezone(timezone).date() != as_of:
        raise DomainError(
            "ERR_FORECAST_EVALUATION",
            "The baseline must have been saved on its forecast date.",
            422,
        )
    today = now().astimezone(timezone).date()
    completed = [
        (date.fromisoformat(week["end_date"]), week)
        for week in report["weeks"]
        if date.fromisoformat(week["end_date"]) < today
    ]
    accounts = [UUID(value) for value in report["cash_account_ids"]]
    observed = balance_snapshots(db, bid, [day for day, _ in completed], accounts)
    rows = []
    errors: list[Decimal] = []
    for day, week in completed:
        forecast_cash = Decimal(week["closing_cash"])
        actual_cash = sum(observed[day].values(), Decimal(0))
        difference = actual_cash - forecast_cash
        errors.append(abs(difference))
        rows.append(
            {
                "end_date": day,
                "forecast_cash": str(forecast_cash),
                "ledger_cash": str(actual_cash),
                "difference": str(difference),
            }
        )
    return {
        "report_id": stored.id,
        "method": "ledger_cash_error_v1",
        "currency": report["currency"],
        "weeks": rows,
        "mean_absolute_error": str(sum(errors, Decimal(0)) / len(errors)) if errors else None,
    }


def forecast(
    db: Session,
    bid: UUID,
    as_of: date,
    bank_ids: list[UUID],
    scenario: tuple[int, int] | None = None,
) -> dict[str, Any]:
    from ledgerpilot.shared.operations import load_accounts, validate_account

    if as_of > date.max - timedelta(days=91):
        raise DomainError("ERR_DATE_RANGE", "Forecast needs 91 days after its start date.", 422)
    if not bank_ids or len(bank_ids) != len(set(bank_ids)):
        raise DomainError("ERR_FORECAST", "Select unique cash accounts.")
    accounts = load_accounts(db, bid, bank_ids)
    for aid in bank_ids:
        validate_account(accounts.get(aid), {"asset"}, plain=True)
    current = balances(db, bid, as_of, bank_ids)
    cash = sum((current.get(aid, Decimal(0)) for aid in bank_ids), Decimal(0))
    docs = bounded_scalars(
        db,
        select(TradeDocument)
        .where(
            TradeDocument.business_id == bid,
            TradeDocument.kind.in_(["invoice", "bill"]),
            TradeDocument.accounting_date <= as_of,
            TradeDocument.due_date.between(as_of + timedelta(days=1), as_of + timedelta(days=91)),
            TradeDocument.disputed.is_(False),
        )
        .order_by(TradeDocument.due_date, TradeDocument.id),
    )
    due = repo.due_snapshots(db, bid, [as_of], [d.id for d in docs])[as_of]
    business = get_business(db, bid)
    quantum = Decimal(1).scaleb(-business.currency_precision)
    weekly: dict[int, list[TradeDocument]] = defaultdict(list)
    for document in docs:
        if due[document.id] > 0:
            weekly[((document.due_date - as_of).days - 1) // 7].append(document)
    rows = []
    first_shortfall = None
    for index in range(13):
        start = as_of + timedelta(days=1 + index * 7)
        end = start + timedelta(days=6)
        receipts, payments = Decimal(0), Decimal(0)
        sources = []
        for d in weekly[index]:
            value = due[d.id]
            if d.kind == "invoice":
                receipts += value
            else:
                payments += value
            sources.append(str(d.id))
        if scenario is not None:
            receipts = (receipts * scenario[0] / 100).quantize(quantum, rounding=ROUND_HALF_EVEN)
            payments = (payments * scenario[1] / 100).quantize(quantum, rounding=ROUND_HALF_EVEN)
        cash += receipts - payments
        if cash < 0 and first_shortfall is None:
            first_shortfall = end
        rows.append(
            {
                "week": index + 1,
                "start_date": start,
                "end_date": end,
                "receipts": str(receipts),
                "payments": str(payments),
                "closing_cash": str(cash),
                "shortfall": cash < 0,
                "document_ids": sources,
            }
        )
    result = {
        **context(db, bid, as_of, "deterministic_cash_plan", business),
        "cash_account_ids": [str(aid) for aid in bank_ids],
        "weeks": rows,
        "confidence": "low",
        "bands": None,
        "assumptions": [
            "Selected cash account balances only; no overdraft limit assumed.",
            "Undisputed issued invoices and bills settle on stated due dates.",
            "Overdue items, unissued sales, payroll, tax remittances "
            "and loan schedules are excluded.",
            "No calibrated uncertainty bands are available; this is not a statistical prediction.",
        ],
    }
    if scenario is not None:
        result["scenario"] = {"receipt_percent": scenario[0], "payment_percent": scenario[1]}
        result["first_shortfall"] = first_shortfall
        result["assumptions"].append(
            "Scenario percentages scale weekly receipts and payments; each total is rounded to "
            "the currency precision. Opening cash and due dates are unchanged."
        )
    return result


def tax_support(
    db: Session,
    bid: UUID,
    start: date,
    end: date,
    *,
    ledger: dict[date, dict[UUID, Decimal]] | None = None,
    accounts: list[Account] | None = None,
    business: Business | None = None,
) -> dict[str, Any]:
    """Tie tax control accounts to their source documents and remittances.

    ``ledger`` may hold the posted balances for the day before ``start`` and for
    ``end``; ``accounts`` the chart sorted by code. Both are read when omitted.
    """
    from ledgerpilot.trade.models import Operation
    from ledgerpilot.workspace.models import ImportBatch

    if end < start or start == date.min or end == date.max:
        raise DomainError("ERR_DATE_RANGE", "Report dates must be ordered.")
    if ledger is not None:
        opening, closing = ledger[start - timedelta(days=1)], ledger[end]
    else:
        opening, closing = balances(db, bid, start - timedelta(days=1)), balances(db, bid, end)
    source: dict[UUID, Decimal] = defaultdict(Decimal)
    accounts = (
        [a for a in accounts if a.control == "tax"]
        if accounts is not None
        else list(
            db.scalars(
                select(Account)
                .where(Account.business_id == bid, Account.control == "tax")
                .order_by(Account.code)
            )
        )
    )
    baseline = db.scalar(
        select(ImportBatch)
        .where(
            ImportBatch.business_id == bid,
            ImportBatch.mode.in_(["journal", "trade"]),
            ImportBatch.cutover_date <= end,
        )
        .order_by(
            ImportBatch.cutover_date.desc(), ImportBatch.created_at.desc(), ImportBatch.id.desc()
        )
        .limit(1)
    )
    cutoff = baseline.cutover_date if baseline else date.min
    if baseline:
        for account in accounts:
            source[account.id] = Decimal(baseline.expected_trial.get(account.code, "0"))
    documents = bounded_scalars(
        db,
        select(TradeDocument).where(
            TradeDocument.business_id == bid,
            TradeDocument.accounting_date <= end,
            TradeDocument.accounting_date > cutoff,
        ),
    )
    references: dict[UUID, list[str]] = defaultdict(list)
    for doc in documents:
        sale = doc.kind in {"invoice", "sales_receipt", "customer_credit"}
        credit = doc.kind in {"customer_credit", "vendor_credit"}
        for row in doc.lines:
            if row["tax_account_id"] and Decimal(row["tax_amount"]):
                aid = UUID(row["tax_account_id"])
                source[aid] += Decimal(row["tax_amount"]) * (-1 if sale != credit else 1)
                references[aid].append(str(doc.id))
    for operation in bounded_scalars(
        db,
        select(Operation).where(
            Operation.business_id == bid,
            Operation.action == "tax.remitted",
        ),
    ):
        if cutoff < date.fromisoformat(operation.result["accounting_date"]) <= end:
            aid = UUID(operation.result["tax_account_id"])
            source[aid] += Decimal(operation.result["amount"])
            references[aid].append(str(operation.id))
    items: list[dict[str, Any]] = []
    for account in accounts:
        value = closing.get(account.id, Decimal(0))
        items.append(
            {
                "account_id": str(account.id),
                "name": account.name,
                "kind": account.kind,
                "opening_debit_minus_credit": str(opening.get(account.id, Decimal(0))),
                "closing_debit_minus_credit": str(value),
                "source_balance": str(source[account.id]),
                "difference": str(value - source[account.id]),
                "source_ids": references[account.id],
            }
        )
    return {
        **context(db, bid, end, "accrual", business),
        "kind": "tax-support",
        "start_date": start,
        "items": items,
        "statutory_filing": False,
        "source_baseline_id": str(baseline.id) if baseline else None,
        "balanced": all(Decimal(i["difference"]) == 0 for i in items),
    }


def dashboard(
    db: Session,
    bid: UUID,
    start: date,
    end: date,
    basis: str,
    bank_ids: list[UUID],
) -> dict[str, Any]:
    if (end - start).days > 366 or end < start or start == date.min or end == date.max:
        raise DomainError("ERR_DATE_RANGE", "Dashboard range must be ordered and at most 366 days.")
    from calendar import monthrange

    periods = []
    day = start
    while day <= end:
        last = min(end, date(day.year, day.month, monthrange(day.year, day.month)[1]))
        periods.append((day, last))
        day = last + timedelta(days=1)
    inputs = FinancialInputs.load(
        db, bid, [start - timedelta(days=1), *(last for _, last in periods)], basis
    )
    totals = financial(db, bid, start, end, basis, "profit-loss", inputs=inputs)
    trends = []
    for day, last in periods:
        part = financial(db, bid, day, last, basis, "profit-loss", inputs=inputs)
        trends.append(
            {
                "start_date": day,
                "end_date": last,
                "income": part["income"],
                "expense": part["expense"],
                "net_profit": part["net_profit"],
            }
        )
    current = inputs.ledger[end]
    from ledgerpilot.shared.operations import validate_account

    if len(bank_ids) != len(set(bank_ids)):
        raise DomainError("ERR_ACCOUNT", "Cash accounts cannot be selected twice.")
    accounts = {a.id: a for a in inputs.accounts}
    for aid in bank_ids:
        validate_account(accounts.get(aid), {"asset"}, plain=True)
    outstanding = repo.due(db, bid, end)
    return {
        **totals,
        "kind": "dashboard",
        "trend": trends,
        "cash_balance": str(sum((current.get(aid, Decimal(0)) for aid in bank_ids), Decimal(0))),
        "cash_account_ids": [str(aid) for aid in bank_ids],
        "receivables": aging(db, bid, end, "invoice", outstanding=outstanding),
        "payables": aging(db, bid, end, "bill", outstanding=outstanding),
        "controls": controls(db, bid, end, outstanding=outstanding),
    }


def generate_report_export(
    db: Session, bid: UUID, report_type: str, parameters: dict[str, Any], fmt: str = "json"
) -> dict[str, Any]:
    """Generate exported report data for queued asynchronous export jobs."""
    import base64
    import csv
    import io
    import json

    if fmt in {"pdf", "html"}:
        from ledgerpilot.config import get_settings
        from ledgerpilot.reports import visuals

        settings = get_settings()
        fmt_lit: Literal["pdf", "html"] = "html" if fmt == "html" else "pdf"
        theme_lit: Literal["light", "dark"] = (
            "dark" if parameters.get("theme") == "dark" else "light"
        )
        if report_type == "financial-audit":
            raw_aid = parameters.get("audit_id")
            if not raw_aid:
                latest = db.scalar(
                    select(text("id"))
                    .select_from(text("app.financial_audit_runs"))
                    .where(text("business_id = :b"))
                    .params(b=bid)
                    .order_by(text("created_at DESC"))
                    .limit(1)
                )
                if not latest:
                    raise DomainError("ERR_NOT_FOUND", "No financial audit run available.", 404)
                raw_aid = str(latest)
            built = visuals.build_audit_visual_export(
                db,
                settings,
                bid,
                UUID(str(raw_aid)),
                fmt=fmt_lit,
                theme=theme_lit,
            )
        else:
            end_dt = (
                date.fromisoformat(parameters["as_of"])
                if parameters.get("as_of")
                else (
                    date.fromisoformat(parameters["end"]) if parameters.get("end") else date.today()
                )
            )
            start_dt = (
                date.fromisoformat(parameters["start"])
                if parameters.get("start")
                else (
                    date(end_dt.year, 1, 1)
                    if report_type == "yearly-summary"
                    else end_dt.replace(day=1)
                )
            )
            basis_val: Literal["cash", "accrual"] = (
                "cash" if parameters.get("basis") == "cash" else "accrual"
            )
            built = visuals.build_financial_visual_export(
                db,
                settings,
                bid,
                report_type=report_type,
                start=start_dt,
                end=end_dt,
                basis=basis_val,
                fmt=fmt_lit,
                theme=theme_lit,
            )
        raw_bytes: bytes = built["bytes"]
        if fmt == "pdf":
            return {
                "content_base64": base64.b64encode(raw_bytes).decode("ascii"),
                "content_type": built["content_type"],
                "filename": built["filename"],
                "size_bytes": len(raw_bytes),
                "visual_source": built["visual_source"],
            }
        return {
            "content": raw_bytes.decode("utf-8"),
            "content_type": built["content_type"],
            "filename": built["filename"],
            "size_bytes": len(raw_bytes),
            "visual_source": built["visual_source"],
        }

    data: Any = None
    if report_type in {"profit-loss", "monthly-summary", "yearly-summary"}:
        start_date = (
            date.fromisoformat(parameters["start"])
            if parameters.get("start")
            else date.today() - timedelta(days=30)
        )
        end_date = date.fromisoformat(parameters["end"]) if parameters.get("end") else date.today()
        basis = parameters.get("basis", "accrual")
        data = financial(db, bid, start_date, end_date, basis, "profit-loss")
    elif report_type == "balance-sheet":
        as_of_date = (
            date.fromisoformat(parameters["as_of"]) if parameters.get("as_of") else date.today()
        )
        basis = parameters.get("basis", "accrual")
        data = financial(db, bid, date(1900, 1, 1), as_of_date, basis, "balance-sheet")
    elif report_type == "aging":
        as_of_date = (
            date.fromisoformat(parameters["as_of"]) if parameters.get("as_of") else date.today()
        )
        kind = parameters.get("kind", "invoice")
        data = aging(db, bid, as_of_date, kind)
    elif report_type == "controls":
        as_of_date = (
            date.fromisoformat(parameters["as_of"]) if parameters.get("as_of") else date.today()
        )
        data = controls(db, bid, as_of_date)
    elif report_type == "dashboard":
        start_date = (
            date.fromisoformat(parameters["start"])
            if parameters.get("start")
            else date.today() - timedelta(days=30)
        )
        end_date = date.fromisoformat(parameters["end"]) if parameters.get("end") else date.today()
        basis = parameters.get("basis", "accrual")
        bank_ids = [UUID(str(x)) for x in parameters.get("bank_ids", [])]
        data = dashboard(db, bid, start_date, end_date, basis, bank_ids)
    elif report_type == "tax-support":
        start_date = (
            date.fromisoformat(parameters["start"])
            if parameters.get("start")
            else date.today() - timedelta(days=30)
        )
        end_date = date.fromisoformat(parameters["end"]) if parameters.get("end") else date.today()
        data = tax_support(db, bid, start_date, end_date)
    elif report_type == "journals":
        from ledgerpilot.workspace.service import journal_csv

        start_date = (
            date.fromisoformat(parameters["start"]) if parameters.get("start") else date(1900, 1, 1)
        )
        end_date = date.fromisoformat(parameters["end"]) if parameters.get("end") else date.today()
        content = journal_csv(db, bid, start_date, end_date)
        return {
            "content": content,
            "content_type": "text/csv",
            "filename": f"journals-{bid}.csv",
            "size_bytes": len(content.encode("utf-8")),
        }
    else:
        raise DomainError("ERR_INVALID_REPORT", f"Unsupported report type '{report_type}'", 400)

    if fmt == "csv":
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["Section", "Key", "Value"])

        def _flatten(prefix: str, d: Any) -> None:
            if isinstance(d, dict):
                for k, v in d.items():
                    _flatten(f"{prefix}.{k}" if prefix else str(k), v)
            elif isinstance(d, list):
                for idx, v in enumerate(d):
                    _flatten(f"{prefix}[{idx}]", v)
            else:
                writer.writerow(
                    [prefix.rsplit(".", 1)[0] if "." in prefix else "main", prefix, str(d)]
                )

        _flatten("", data)
        content_str = output.getvalue()
        return {
            "content": content_str,
            "content_type": "text/csv",
            "filename": f"{report_type}-{bid}.csv",
            "size_bytes": len(content_str.encode("utf-8")),
        }

    content_str = json.dumps(data, default=str, indent=2)
    return {
        "content": content_str,
        "content_type": "application/json",
        "filename": f"{report_type}-{bid}.json",
        "size_bytes": len(content_str.encode("utf-8")),
    }
