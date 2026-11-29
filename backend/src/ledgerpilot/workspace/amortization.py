"""Prepaid expense & deferred revenue auto-amortization engine (Phase K2 / Module 2)."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from ledgerpilot.shared.errors import DomainError


def _add_months(start: date, months: int) -> date:
    month_idx = (start.month - 1) + months
    year = start.year + month_idx // 12
    month = (month_idx % 12) + 1
    day = min(
        start.day,
        [
            31,
            29 if year % 4 == 0 and (year % 100 != 0 or year % 400 == 0) else 28,
            31,
            30,
            31,
            30,
            31,
            31,
            30,
            31,
            30,
            31,
        ][month - 1],
    )
    return date(year, month, day)


def count_service_months(start_date: date, end_date: date) -> int:
    """Count inclusive calendar months spanned by a service period (minimum 1)."""
    if end_date < start_date:
        raise DomainError("ERR_VALIDATION", "Service end_date must be on or after start_date.", 422)
    months = (end_date.year - start_date.year) * 12 + (end_date.month - start_date.month)
    if end_date.day >= start_date.day - 1:
        months += 1
    return max(1, months)


def compute_amortization_installments(
    total_amount: Decimal,
    start_date: date,
    end_date: date,
) -> list[dict[str, Any]]:
    """Split total_amount across monthly periods (ROUND_HALF_EVEN, remainder on last period)."""
    total = Decimal(str(total_amount)).quantize(Decimal("0.01"))
    if total <= Decimal("0.00"):
        raise DomainError("ERR_VALIDATION", "Amortization total_amount must be positive.", 422)
    n_months = count_service_months(start_date, end_date)
    base = (total / Decimal(n_months)).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    installments: list[dict[str, Any]] = []
    running = Decimal("0.00")
    for idx in range(n_months):
        period_date = _add_months(start_date, idx)
        if idx == n_months - 1:
            amt = (total - running).quantize(Decimal("0.01"))
        else:
            amt = base
            running += amt
        installments.append(
            {
                "period_number": idx + 1,
                "recognition_date": period_date.isoformat(),
                "amount": str(amt),
            }
        )
    return installments


def create_amortization_schedule(
    db: Session,
    business_id: UUID,
    *,
    schedule_type: str,
    total_amount: Decimal,
    start_date: date,
    end_date: date,
    created_by: UUID,
    source_document_id: UUID | None = None,
    debit_account_id: UUID | None = None,
    credit_account_id: UUID | None = None,
    currency: str = "USD",
) -> dict[str, Any]:
    if schedule_type not in {"prepaid_expense", "deferred_revenue"}:
        raise DomainError(
            "ERR_VALIDATION",
            "schedule_type must be 'prepaid_expense' or 'deferred_revenue'.",
            422,
        )
    installments = compute_amortization_installments(total_amount, start_date, end_date)
    if not 1 <= len(installments) <= 120:
        raise DomainError(
            "ERR_VALIDATION", "A schedule must cover between one and 120 months.", 422
        )
    total = Decimal(str(total_amount)).quantize(Decimal("0.01"))
    sid = uuid4()
    db.execute(
        text(
            """
            INSERT INTO app.amortization_schedules
                (id, business_id, source_document_id, schedule_kind, description,
                 total_amount, currency, start_date, end_date, periods_total,
                 periods_posted, debit_account_id, credit_account_id, status, created_by)
            VALUES
                (:id, :bid, :doc_id, :kind, :descr, :total, :ccy, :sdate, :edate,
                 :periods, 0, :debit, :credit, 'ACTIVE', :uid)
            """
        ),
        {
            "id": sid,
            "bid": business_id,
            "doc_id": source_document_id,
            "kind": schedule_type,
            "descr": f"{schedule_type.replace('_', ' ').title()} over {len(installments)} months",
            "total": total,
            "ccy": currency.upper()[:3],
            "sdate": start_date,
            "edate": end_date,
            "periods": len(installments),
            "debit": debit_account_id,
            "credit": credit_account_id,
            "uid": created_by,
        },
    )
    return {
        "id": str(sid),
        "schedule_type": schedule_type,
        "total_amount": str(total),
        "recognized_amount": "0.00",
        "remaining_amount": str(total),
        "currency": currency.upper()[:3],
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "status": "ACTIVE",
        "periods_total": len(installments),
        "periods_posted": 0,
        "installment_count": len(installments),
        "installments": installments,
    }


def list_amortization_schedules(db: Session, business_id: UUID) -> list[dict[str, Any]]:
    rows = (
        db.execute(
            text(
                """
                SELECT id, source_document_id, schedule_kind, total_amount, currency,
                       start_date, end_date, periods_total, periods_posted, status
                FROM app.amortization_schedules
                WHERE business_id = :bid
                ORDER BY start_date DESC, created_at DESC
                LIMIT 200
                """
            ),
            {"bid": business_id},
        )
        .mappings()
        .all()
    )
    results: list[dict[str, Any]] = []
    for r in rows:
        total = Decimal(str(r["total_amount"])).quantize(Decimal("0.01"))
        installments = compute_amortization_installments(total, r["start_date"], r["end_date"])
        posted = int(r["periods_posted"])
        # Recognised value follows the periods actually posted, never a separate counter.
        recognized = sum(
            (Decimal(i["amount"]) for i in installments[:posted]), Decimal("0.00")
        ).quantize(Decimal("0.01"))
        results.append(
            {
                "id": str(r["id"]),
                "source_document_id": str(r["source_document_id"])
                if r["source_document_id"]
                else None,
                "schedule_type": r["schedule_kind"],
                "total_amount": str(total),
                "recognized_amount": str(recognized),
                "remaining_amount": str((total - recognized).quantize(Decimal("0.01"))),
                "currency": r["currency"],
                "start_date": r["start_date"].isoformat(),
                "end_date": r["end_date"].isoformat(),
                "periods_total": int(r["periods_total"]),
                "periods_posted": posted,
                "status": r["status"],
                "installments": installments,
            }
        )
    return results


def run_monthly_amortization(
    db: Session,
    business_id: UUID,
    as_of: date,
) -> dict[str, Any]:
    """Not available: recognising a period needs a journal, not a counter change."""
    raise DomainError(
        "ERR_FEATURE_UNAVAILABLE",
        "Amortization schedules can be planned but not recognised yet. Post each "
        "period from the ledger so that it is recorded with a journal.",
        409,
    )
