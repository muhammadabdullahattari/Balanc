"""Payment-Fraud Protection by Default: Fraud Shield alerts & Scheduled Payment Runs."""

from __future__ import annotations

import csv
import io
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from statistics import median
from typing import Any
from uuid import UUID, uuid4

from pydantic import Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from ledgerpilot.audit.service import record
from ledgerpilot.identity.dependencies import Principal
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.schemas import Schema
from ledgerpilot.tenancy.service import authorize, get_business

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _safe_csv_cell(value: Any) -> str:
    raw = str(value if value is not None else "")
    if raw and raw[0] in _FORMULA_PREFIXES:
        return "'" + raw
    return raw


class PaymentRunCreate(Schema):
    name: str = Field(min_length=1, max_length=160)
    scheduled_date: date
    bill_ids: list[UUID] = Field(min_length=1, max_length=200)
    notes: str = Field(default="", max_length=1000)


class PaymentRunApproveInput(Schema):
    notes: str = Field(default="", max_length=500)


def get_fraud_shield_alerts(
    db: Session,
    bid: UUID,
    *,
    high_value_threshold: Decimal = Decimal("5000.00"),
) -> dict[str, Any]:
    """Aggregate live high-signal payment fraud alerts across open supplier bills."""
    business = get_business(db, bid)
    bills = (
        db.execute(
            text(
                """
                SELECT d.id, d.number, d.party_id, p.name AS supplier_name,
                       d.accounting_date, d.due_date, d.total,
                       d.total - COALESCE(
                           (SELECT sum(a.amount) FROM app.allocations a
                            WHERE a.business_id = d.business_id AND a.document_id = d.id), 0
                       ) - COALESCE(
                           (SELECT sum(c.total) FROM app.trade_documents c
                            WHERE c.business_id = d.business_id AND c.original_id = d.id), 0
                       ) AS open_amount
                FROM app.trade_documents d
                JOIN app.parties p
                  ON p.business_id = d.business_id AND p.id = d.party_id
                WHERE d.business_id = :bid
                  AND d.kind = 'bill'
                  AND NOT d.disputed
                ORDER BY d.accounting_date DESC
                LIMIT 500
                """
            ),
            {"bid": bid},
        )
        .mappings()
        .all()
    )

    # Prior settled payment count per supplier
    paid_counts = {
        UUID(str(r["party_id"])): int(r["cnt"])
        for r in db.execute(
            text(
                """
                SELECT party_id, count(*)::int AS cnt
                FROM app.payments
                WHERE business_id = :bid AND kind = 'payment'
                GROUP BY party_id
                """
            ),
            {"bid": bid},
        ).mappings()
    }

    # Pending or <48h beneficiary bank changes
    cutoff_48h = datetime.now(UTC) - timedelta(hours=48)
    recent_beneficiary_parties: set[UUID] = set()
    try:
        for r in db.execute(
            text(
                """
                SELECT party_id FROM app.beneficiary_changes
                WHERE business_id = :bid
                  AND (status IN ('pending', 'frozen') OR created_at >= :cutoff)
                """
            ),
            {"bid": bid, "cutoff": cutoff_48h},
        ).mappings():
            recent_beneficiary_parties.add(UUID(str(r["party_id"])))
    except Exception:
        pass

    # Frozen vendor fraud sentinel logs
    frozen_vendors: set[UUID] = set()
    try:
        for r in db.execute(
            text(
                """
                SELECT vendor_id FROM app.vendor_fraud_sentinel_logs
                WHERE business_id = :bid AND frozen = true AND vendor_id IS NOT NULL
                """
            ),
            {"bid": bid},
        ).mappings():
            frozen_vendors.add(UUID(str(r["vendor_id"])))
    except Exception:
        pass

    # Build per-supplier historical amounts & duplicate lookup
    by_supplier: dict[UUID, list[Decimal]] = {}
    seen_num: dict[tuple[UUID, str], list[UUID]] = {}
    seen_amt: dict[tuple[UUID, Decimal], list[tuple[UUID, date]]] = {}
    for b in bills:
        pid = UUID(str(b["party_id"]))
        tot = Decimal(str(b["total"])).quantize(Decimal("0.01"))
        by_supplier.setdefault(pid, []).append(tot)
        seen_num.setdefault((pid, str(b["number"]).strip().lower()), []).append(UUID(str(b["id"])))
        seen_amt.setdefault((pid, tot), []).append((UUID(str(b["id"])), b["accounting_date"]))

    alerts: list[dict[str, Any]] = []
    open_bills = [b for b in bills if Decimal(str(b["open_amount"])) > Decimal("0.00")]

    for b in open_bills:
        bid_doc = UUID(str(b["id"]))
        pid = UUID(str(b["party_id"]))
        amt = Decimal(str(b["open_amount"])).quantize(Decimal("0.01"))
        tot = Decimal(str(b["total"])).quantize(Decimal("0.01"))
        supplier = str(b["supplier_name"])

        if pid in recent_beneficiary_parties or pid in frozen_vendors:
            alerts.append(
                {
                    "code": "beneficiary_bank_changed_48h",
                    "severity": "critical",
                    "bill_id": str(bid_doc),
                    "bill_number": str(b["number"]),
                    "party_id": str(pid),
                    "supplier_name": supplier,
                    "amount": str(amt),
                    "message": (
                        f"{supplier} has a recent bank-detail change or active fraud freeze. "
                        "Verify by phone before paying."
                    ),
                    "action_path": f"/purchases?document={bid_doc}",
                }
            )

        if paid_counts.get(pid, 0) == 0:
            alerts.append(
                {
                    "code": "new_supplier_first_payment",
                    "severity": "warning",
                    "bill_id": str(bid_doc),
                    "bill_number": str(b["number"]),
                    "party_id": str(pid),
                    "supplier_name": supplier,
                    "amount": str(amt),
                    "message": (
                        f"First-ever payment to new supplier {supplier} "
                        f"({business.currency} {amt:,.2f}). Confirm bank details."
                    ),
                    "action_path": f"/purchases?document={bid_doc}",
                }
            )

        hist = by_supplier.get(pid, [])
        if len(hist) >= 3:
            med = Decimal(str(median(hist))).quantize(Decimal("0.01"))
            if med > Decimal("0.00") and tot > (med * Decimal("2.5")):
                alerts.append(
                    {
                        "code": "unusual_amount_spike",
                        "severity": "high",
                        "bill_id": str(bid_doc),
                        "bill_number": str(b["number"]),
                        "party_id": str(pid),
                        "supplier_name": supplier,
                        "amount": str(amt),
                        "message": (
                            f"Bill {b['number']} ({business.currency} {tot:,.2f}) is >2.5x "
                            f"supplier median ({business.currency} {med:,.2f})."
                        ),
                        "action_path": f"/purchases?document={bid_doc}",
                    }
                )

        dup_nums = seen_num.get((pid, str(b["number"]).strip().lower()), [])
        dup_amts = [
            oid
            for oid, dt in seen_amt.get((pid, tot), [])
            if oid != bid_doc and abs((dt - b["accounting_date"]).days) <= 14
        ]
        if len(dup_nums) > 1 or dup_amts:
            alerts.append(
                {
                    "code": "duplicate_bill_suspect",
                    "severity": "high",
                    "bill_id": str(bid_doc),
                    "bill_number": str(b["number"]),
                    "party_id": str(pid),
                    "supplier_name": supplier,
                    "amount": str(amt),
                    "message": (
                        f"Possible duplicate bill from {supplier} "
                        f"({b['number']}, {business.currency} {tot:,.2f})."
                    ),
                    "action_path": f"/purchases?document={bid_doc}",
                }
            )

        if amt >= high_value_threshold:
            alerts.append(
                {
                    "code": "missing_dual_approval",
                    "severity": "medium",
                    "bill_id": str(bid_doc),
                    "bill_number": str(b["number"]),
                    "party_id": str(pid),
                    "supplier_name": supplier,
                    "amount": str(amt),
                    "message": (
                        f"High-value bill ({business.currency} {amt:,.2f}) requires "
                        "dual approval inside a payment run."
                    ),
                    "action_path": f"/purchases?document={bid_doc}",
                }
            )

    sev_rank = {"critical": 0, "high": 1, "warning": 2, "medium": 3}
    alerts.sort(key=lambda a: (sev_rank.get(a["severity"], 9), -Decimal(a["amount"])))

    return {
        "currency": business.currency,
        "shield_status": "blocked"
        if any(a["severity"] == "critical" for a in alerts)
        else ("attention" if alerts else "protected"),
        "critical_count": sum(1 for a in alerts if a["severity"] == "critical"),
        "high_count": sum(1 for a in alerts if a["severity"] == "high"),
        "total_alerts": len(alerts),
        "alerts": alerts[:100],
    }


def _serialize_run(row: Any) -> dict[str, Any]:
    bill_ids = row["bill_ids"]
    if isinstance(bill_ids, str):
        bill_ids = json.loads(bill_ids)
    risk = row["risk_summary"]
    if isinstance(risk, str):
        risk = json.loads(risk)
    return {
        "id": str(row["id"]),
        "name": str(row["name"]),
        "scheduled_date": row["scheduled_date"].isoformat()
        if hasattr(row["scheduled_date"], "isoformat")
        else str(row["scheduled_date"]),
        "status": str(row["status"]),
        "currency": str(row["currency"]),
        "total_amount": str(Decimal(str(row["total_amount"])).quantize(Decimal("0.01"))),
        "bill_ids": [str(x) for x in (bill_ids or [])],
        "bill_count": len(bill_ids or []),
        "risk_summary": risk or {},
        "prepared_by": str(row["prepared_by"]),
        "approved_by": str(row["approved_by"]) if row.get("approved_by") else None,
        "approved_at": row["approved_at"].isoformat()
        if hasattr(row.get("approved_at"), "isoformat")
        else None,
        "exported_at": row["exported_at"].isoformat()
        if hasattr(row.get("exported_at"), "isoformat")
        else None,
        "notes": str(row.get("notes") or ""),
    }


def list_payment_runs(db: Session, bid: UUID) -> list[dict[str, Any]]:
    rows = (
        db.execute(
            text(
                """
                SELECT * FROM app.payment_runs
                WHERE business_id = :bid
                ORDER BY scheduled_date DESC, created_at DESC
                LIMIT 100
                """
            ),
            {"bid": bid},
        )
        .mappings()
        .all()
    )
    return [_serialize_run(r) for r in rows]


def create_payment_run(
    db: Session,
    who: Principal,
    bid: UUID,
    data: PaymentRunCreate,
) -> dict[str, Any]:
    authorize(db, who, bid, {"owner", "accountant", "bookkeeper"})
    business = get_business(db, bid)
    unique_ids = list(dict.fromkeys(data.bill_ids))
    rows = (
        db.execute(
            text(
                """
                SELECT d.id, d.number, d.total,
                       d.total - COALESCE(
                           (SELECT sum(a.amount) FROM app.allocations a
                            WHERE a.business_id = d.business_id AND a.document_id = d.id), 0
                       ) - COALESCE(
                           (SELECT sum(c.total) FROM app.trade_documents c
                            WHERE c.business_id = d.business_id AND c.original_id = d.id), 0
                       ) AS open_amount
                FROM app.trade_documents d
                WHERE d.business_id = :bid
                  AND d.kind = 'bill'
                  AND d.id = ANY(CAST(:ids AS uuid[]))
                """
            ),
            {"bid": bid, "ids": [str(x) for x in unique_ids]},
        )
        .mappings()
        .all()
    )
    if len(rows) != len(unique_ids):
        raise DomainError(
            "ERR_NOT_FOUND", "One or more selected supplier bills were not found.", 404
        )

    total_amount = sum(
        (max(Decimal("0.00"), Decimal(str(r["open_amount"]))) for r in rows), Decimal("0.00")
    ).quantize(Decimal("0.01"))
    if total_amount <= Decimal("0.00"):
        raise DomainError("ERR_VALIDATION", "Selected bills have no open balance remaining.", 422)

    shield = get_fraud_shield_alerts(db, bid)
    id_set = {str(x) for x in unique_ids}
    run_alerts = [a for a in shield["alerts"] if a["bill_id"] in id_set]
    risk_summary = {
        "total_alerts": len(run_alerts),
        "critical_count": sum(1 for a in run_alerts if a["severity"] == "critical"),
        "high_count": sum(1 for a in run_alerts if a["severity"] == "high"),
        "codes": sorted({a["code"] for a in run_alerts}),
    }
    status = "pending_approval"
    rid = uuid4()
    saved = (
        db.execute(
            text(
                """
                INSERT INTO app.payment_runs (
                    id, business_id, name, scheduled_date, status, currency,
                    total_amount, bill_ids, risk_summary, prepared_by, notes
                ) VALUES (
                    :id, :bid, :name, :sdate, :st, :cur,
                    :tot, CAST(:bids AS jsonb), CAST(:risk AS jsonb), :uid, :notes
                )
                RETURNING *
                """
            ),
            {
                "id": rid,
                "bid": bid,
                "name": data.name.strip(),
                "sdate": data.scheduled_date,
                "st": status,
                "cur": business.currency,
                "tot": total_amount,
                "bids": json.dumps([str(x) for x in unique_ids]),
                "risk": json.dumps(risk_summary),
                "uid": who.user.id,
                "notes": data.notes.strip(),
            },
        )
        .mappings()
        .one()
    )
    record(db, who.user.id, "payment_run.created", bid, rid)
    return _serialize_run(saved)


def approve_payment_run(
    db: Session,
    who: Principal,
    bid: UUID,
    run_id: UUID,
    data: PaymentRunApproveInput,
) -> dict[str, Any]:
    authorize(db, who, bid, {"owner", "accountant"})
    row = (
        db.execute(
            text(
                """
                SELECT * FROM app.payment_runs
                WHERE business_id = :bid AND id = :rid
                FOR UPDATE
                """
            ),
            {"bid": bid, "rid": run_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise DomainError("ERR_NOT_FOUND", "Payment run not found.", 404)
    if row["status"] in {"approved", "exported", "confirmed"}:
        return _serialize_run(row)

    risk = (
        row["risk_summary"]
        if isinstance(row["risk_summary"], dict)
        else json.loads(row["risk_summary"])
    )
    if int(risk.get("critical_count") or 0) > 0:
        raise DomainError(
            "ERR_FRAUD_FROZEN",
            "Resolve critical beneficiary/fraud freeze alerts before approving this payment run.",
            409,
        )

    # Enforce dual approval when another active owner/accountant exists in workspace
    approver_count = int(
        db.scalar(
            text(
                """
                SELECT count(*) FROM app.memberships
                WHERE business_id = :bid AND active = true AND role IN ('owner', 'accountant')
                """
            ),
            {"bid": bid},
        )
        or 0
    )
    if approver_count > 1 and str(row["prepared_by"]) == str(who.user.id):
        raise DomainError(
            "ERR_DUAL_APPROVAL",
            "A second owner or accountant must approve this payment run.",
            403,
        )

    updated = (
        db.execute(
            text(
                """
                UPDATE app.payment_runs
                SET status = 'approved',
                    approved_by = :uid,
                    approved_at = now(),
                    notes = CASE WHEN :notes <> '' THEN :notes ELSE notes END,
                    updated_at = now()
                WHERE business_id = :bid AND id = :rid
                RETURNING *
                """
            ),
            {"bid": bid, "rid": run_id, "uid": who.user.id, "notes": data.notes.strip()},
        )
        .mappings()
        .one()
    )
    record(db, who.user.id, "payment_run.approved", bid, run_id)
    return _serialize_run(updated)


def export_payment_run_csv(
    db: Session,
    who: Principal,
    bid: UUID,
    run_id: UUID,
) -> tuple[str, str]:
    """Generate formula-injection-safe bank batch CSV for an approved payment run."""
    authorize(db, who, bid, {"owner", "accountant"})
    row = (
        db.execute(
            text(
                """
                SELECT * FROM app.payment_runs
                WHERE business_id = :bid AND id = :rid
                FOR UPDATE
                """
            ),
            {"bid": bid, "rid": run_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise DomainError("ERR_NOT_FOUND", "Payment run not found.", 404)
    if row["status"] not in {"approved", "exported", "confirmed"}:
        raise DomainError(
            "ERR_APPROVAL_REQUIRED",
            "Approve the payment run before exporting the bank payment file.",
            409,
        )

    bill_ids = row["bill_ids"] if isinstance(row["bill_ids"], list) else json.loads(row["bill_ids"])
    bills = (
        db.execute(
            text(
                """
                SELECT d.id, d.number, d.due_date, d.total,
                       p.name AS supplier_name, p.email AS supplier_email,
                       d.total - COALESCE(
                           (SELECT sum(a.amount) FROM app.allocations a
                            WHERE a.business_id = d.business_id AND a.document_id = d.id), 0
                       ) AS open_amount
                FROM app.trade_documents d
                JOIN app.parties p
                  ON p.business_id = d.business_id AND p.id = d.party_id
                WHERE d.business_id = :bid AND d.id = ANY(CAST(:ids AS uuid[]))
                ORDER BY d.due_date ASC, d.number ASC
                """
            ),
            {"bid": bid, "ids": [str(x) for x in bill_ids]},
        )
        .mappings()
        .all()
    )

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "PaymentRun",
            "ScheduledDate",
            "Currency",
            "SupplierName",
            "SupplierEmail",
            "BillNumber",
            "DueDate",
            "Amount",
        ]
    )
    for b in bills:
        amt = max(Decimal("0.00"), Decimal(str(b["open_amount"]))).quantize(Decimal("0.01"))
        writer.writerow(
            [
                _safe_csv_cell(row["name"]),
                _safe_csv_cell(row["scheduled_date"]),
                _safe_csv_cell(row["currency"]),
                _safe_csv_cell(b["supplier_name"]),
                _safe_csv_cell(b["supplier_email"] or ""),
                _safe_csv_cell(b["number"]),
                _safe_csv_cell(b["due_date"]),
                str(amt),
            ]
        )

    db.execute(
        text(
            """
            UPDATE app.payment_runs
            SET status = CASE WHEN status = 'approved' THEN 'exported' ELSE status END,
                exported_at = COALESCE(exported_at, now()),
                updated_at = now()
            WHERE business_id = :bid AND id = :rid
            """
        ),
        {"bid": bid, "rid": run_id},
    )
    record(db, who.user.id, "payment_run.exported", bid, run_id)
    filename = f"payment-run-{str(run_id)[:8]}.csv"
    return filename, buf.getvalue()
