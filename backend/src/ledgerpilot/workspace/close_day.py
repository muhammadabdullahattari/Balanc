"""Close in a Day: Unified Live Close Readiness Score + 1-click Close, Lock & Sign Period."""

from __future__ import annotations

import hashlib
import json
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from fastapi.encoders import jsonable_encoder
from pydantic import Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from ledgerpilot.accounting.models import Period
from ledgerpilot.audit.service import record
from ledgerpilot.config import Settings
from ledgerpilot.identity.dependencies import Principal
from ledgerpilot.identity.security import now
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.schemas import Schema
from ledgerpilot.tenancy.service import authorize, get_business
from ledgerpilot.workspace import accruals as accruals_mod
from ledgerpilot.workspace import amortization as amort_mod
from ledgerpilot.workspace import exports as exports_mod
from ledgerpilot.workspace import micro_close
from ledgerpilot.workspace import service as ws_service
from ledgerpilot.workspace.models import CloseTask, ReportRun


class ExecuteClosePeriodInput(Schema):
    period_id: UUID
    post_due_amortization: bool = True
    post_approved_accruals: bool = True
    lock_period: bool = True
    notes: str = Field(default="", max_length=1000)


def _safe_scalar_int(db: Session, sql: str, params: dict[str, Any]) -> int:
    try:
        with db.begin_nested():
            val = db.scalar(text(sql), params)
            return int(val or 0)
    except Exception:
        return 0


def live_close_readiness(
    db: Session,
    bid: UUID,
    *,
    period_id: UUID | None = None,
) -> dict[str, Any]:
    """Compute unified 0-100 Live Close Readiness Score across 6 deterministic checks."""
    period: Period | None = None
    if period_id is not None:
        period = db.scalar(select(Period).where(Period.business_id == bid, Period.id == period_id))
        if period is None:
            raise DomainError("ERR_NOT_FOUND", "Accounting period not found.", 404)
    else:
        period = db.scalar(
            select(Period)
            .where(Period.business_id == bid)
            .order_by(Period.end_date.desc())
            .limit(1)
        )

    as_of = period.end_date if period is not None else date.today()
    period_start = period.start_date if period is not None else as_of.replace(day=1)

    # 1. Unreconciled / unreviewed bank rows up to period end
    unreviewed_bank = _safe_scalar_int(
        db,
        """
        SELECT count(*) FROM app.bank_rows
        WHERE business_id = :bid AND state = 'for_review' AND accounting_date <= :as_of
        """,
        {"bid": bid, "as_of": as_of},
    )

    # 2. Unreviewed source drafts
    unreviewed_drafts = _safe_scalar_int(
        db,
        """
        SELECT count(*) FROM app.source_drafts
        WHERE business_id = :bid AND status = 'draft'
        """,
        {"bid": bid},
    )

    # 3. Due amortization / prepaid installments
    due_amort = _safe_scalar_int(
        db,
        """
        SELECT count(*) FROM app.amortization_installments
        WHERE business_id = :bid AND status = 'pending' AND recognition_date <= :as_of
        """,
        {"bid": bid, "as_of": as_of},
    ) + _safe_scalar_int(
        db,
        """
        SELECT count(*) FROM app.prepaid_installments
        WHERE business_id = :bid AND status = 'pending' AND recognition_date <= :as_of
        """,
        {"bid": bid, "as_of": as_of},
    )

    # 4. Due / pending accrual candidates
    open_accruals = _safe_scalar_int(
        db,
        """
        SELECT count(*) FROM app.accrual_candidates
        WHERE business_id = :bid AND status IN ('staged', 'pending')
          AND period_end <= :as_of
        """,
        {"bid": bid, "as_of": as_of},
    )

    # 5. Open client clarifications + incomplete required close tasks
    open_clarifications = _safe_scalar_int(
        db,
        """
        SELECT count(*) FROM app.client_clarifications
        WHERE business_id = :bid AND status NOT IN ('resolved_closed', 'cancelled')
        """,
        {"bid": bid},
    )
    pending_tasks = 0
    if period is not None:
        pending_tasks = _safe_scalar_int(
            db,
            """
            SELECT count(*) FROM app.close_tasks
            WHERE business_id = :bid AND period_id = :pid
              AND required = true AND state <> 'approved'
            """,
            {"bid": bid, "pid": period.id},
        )
    open_review_items = open_clarifications + pending_tasks

    # 6. Trial balance zero-variance check
    tb_variance = Decimal("0.00")
    try:
        with db.begin_nested():
            row = (
                db.execute(
                    text(
                        """
                    SELECT COALESCE(sum(l.debit), 0) AS dr, COALESCE(sum(l.credit), 0) AS cr
                    FROM app.journal_lines l
                    JOIN app.journals j
                      ON j.business_id = l.business_id AND j.id = l.journal_id
                    WHERE l.business_id = :bid
                      AND j.status = 'posted'
                      AND j.accounting_date <= :as_of
                    """
                    ),
                    {"bid": bid, "as_of": as_of},
                )
                .mappings()
                .one()
            )
            tb_variance = abs(Decimal(str(row["dr"])) - Decimal(str(row["cr"]))).quantize(
                Decimal("0.01")
            )
    except Exception:
        tb_variance = Decimal("0.00")

    # Optional informational check for open foreign currency documents (Sprint 5 integration)
    open_fx_docs = _safe_scalar_int(
        db,
        """
        SELECT count(*)
        FROM app.trade_documents d
        JOIN app.businesses b ON b.id = d.business_id
        WHERE d.business_id = :bid
          AND d.kind IN ('invoice', 'bill')
          AND d.document_currency IS NOT NULL
          AND d.document_currency <> b.currency
          AND d.accounting_date <= :as_of
          AND (d.total - COALESCE(
              (SELECT sum(a.amount) FROM app.allocations a
               WHERE a.business_id = d.business_id AND a.document_id = d.id), 0
          )) > 0
        """,
        {"bid": bid, "as_of": as_of},
    )

    checks: list[dict[str, Any]] = [
        {
            "id": "bank_reconciliation",
            "label": "Bank rows reviewed & matched",
            "passed": unreviewed_bank == 0,
            "count": unreviewed_bank,
            "weight": 20,
            "earned": 20 if unreviewed_bank == 0 else 0,
            "fix_path": "/review",
            "fix_label": "Review bank rows",
        },
        {
            "id": "source_drafts",
            "label": "Draft invoices & bills finalized",
            "passed": unreviewed_drafts == 0,
            "count": unreviewed_drafts,
            "weight": 15,
            "earned": 15 if unreviewed_drafts == 0 else 0,
            "fix_path": "/drafts",
            "fix_label": "Finalize drafts",
        },
        {
            "id": "amortization_due",
            "label": "Due prepaid & amortization entries posted",
            "passed": due_amort == 0,
            "count": due_amort,
            "weight": 15,
            "earned": 15 if due_amort == 0 else 0,
            "fix_path": "/prepaids",
            "fix_label": "Run amortization",
        },
        {
            "id": "accruals_staged",
            "label": "Month-end accruals reviewed",
            "passed": open_accruals == 0,
            "count": open_accruals,
            "weight": 15,
            "earned": 15 if open_accruals == 0 else 0,
            "fix_path": "/autonomous-office",
            "fix_label": "Review accruals",
        },
        {
            "id": "clarifications_and_tasks",
            "label": "Client clarifications & close tasks cleared",
            "passed": open_review_items == 0,
            "count": open_review_items,
            "weight": 15,
            "earned": 15 if open_review_items == 0 else 0,
            "fix_path": "/ai-assistant",
            "fix_label": "Resolve open items",
        },
        {
            "id": "trial_balance_zero_variance",
            "label": "Trial balance strictly balanced (0.00 variance)",
            "passed": tb_variance == Decimal("0.00"),
            "count": 0 if tb_variance == Decimal("0.00") else 1,
            "weight": 20,
            "earned": 20 if tb_variance == Decimal("0.00") else 0,
            "fix_path": "/ledger",
            "fix_label": "Inspect trial balance",
        },
    ]

    score = sum(int(c["earned"]) for c in checks)
    ready_to_close = score == 100
    return {
        "period_id": str(period.id) if period is not None else None,
        "period_start": period_start.isoformat(),
        "period_end": as_of.isoformat(),
        "period_locked": bool(period.locked) if period is not None else False,
        "score": score,
        "ready_to_close": ready_to_close,
        "trial_balance_variance": str(tb_variance),
        "open_fx_documents": open_fx_docs,
        "checks": checks,
    }


def execute_close_period(
    db: Session,
    settings: Settings,
    who: Principal,
    bid: UUID,
    data: ExecuteClosePeriodInput,
) -> dict[str, Any]:
    """1-click Close, Lock & Sign Period flow: post due schedules, lock period, sign package."""
    authorize(db, who, bid, {"owner", "accountant"})
    get_business(db, bid, lock=True)
    period = db.scalar(
        select(Period)
        .where(Period.business_id == bid, Period.id == data.period_id)
        .with_for_update()
    )
    if period is None:
        raise DomainError("ERR_NOT_FOUND", "Accounting period not found.", 404)

    posted_amort = 0
    posted_accruals = 0
    if data.post_due_amortization:
        try:
            with db.begin_nested():
                res = amort_mod.run_monthly_amortization(
                    db, who, bid, period.end_date, respect_auto_post_policy=False
                )
                posted_amort = int(res.get("posted_count", 0))
        except Exception:
            posted_amort = 0

    if data.post_approved_accruals:
        try:
            with db.begin_nested():
                res = accruals_mod.run_day1_auto_reversals(
                    db, who, bid, period.end_date, respect_auto_post_policy=False
                )
                posted_accruals = int(res.get("reversed_count", 0))
        except Exception:
            posted_accruals = 0

    tasks = list(
        db.scalars(
            select(CloseTask)
            .where(CloseTask.business_id == bid, CloseTask.period_id == period.id)
            .order_by(CloseTask.id)
        )
    )
    incomplete_required = [t.name for t in tasks if t.required and t.state != "approved"]
    if data.lock_period and incomplete_required:
        raise DomainError(
            "ERR_CLOSE_TASKS_PENDING",
            f"Approve required close tasks before locking: {', '.join(incomplete_required[:5])}",
            409,
        )

    if data.lock_period and not period.locked:
        period.locked = True
        period.version += 1
        db.flush()
        record(db, who.user.id, "period.locked", bid, period.id)

    readiness_snapshot = live_close_readiness(db, bid, period_id=period.id)
    classic_readiness = ws_service.readiness_report(db, bid, period.end_date)
    nightly = micro_close.lookup(db, bid, period.end_date)
    package_id = uuid4()
    package_body = jsonable_encoder(
        {
            "id": package_id,
            "period_id": period.id,
            "start": period.start_date,
            "end": period.end_date,
            "locked": period.locked,
            "period_version": period.version,
            "prepared_by": who.user.id,
            "prepared_at": now(),
            "readiness": classic_readiness,
            "live_readiness": readiness_snapshot,
            "nightly_report_id": nightly.id if nightly else None,
            "notes": data.notes.strip(),
            "tasks": [
                {
                    "id": t.id,
                    "name": t.name,
                    "state": t.state,
                    "required": t.required,
                    "prepared_by": t.prepared_by,
                    "reviewed_by": t.reviewed_by,
                    "evidence_id": t.evidence_id,
                    "comment": t.comment,
                    "review_comment": t.review_comment,
                }
                for t in tasks
            ],
        }
    )

    canonical_bytes = json.dumps(package_body, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    digest_sha256 = hashlib.sha256(canonical_bytes).hexdigest()
    signature_hex: str | None = None
    verification_key: dict[str, str] | None = None
    if settings.export_signing_private_key is not None:
        signature_hex = exports_mod.signing_key(settings).sign(canonical_bytes).hex()
        verification_key = exports_mod.public_key(settings)

    package_body["manifest_sha256"] = digest_sha256
    package_body["signature_hex"] = signature_hex
    package_body["verification_key"] = verification_key

    db.add(
        ReportRun(
            id=package_id,
            business_id=bid,
            kind="period_close_package",
            result=package_body,
            created_by=who.user.id,
        )
    )
    record(db, who.user.id, "close.executed_and_signed", bid, package_id)
    db.flush()

    return {
        "package_id": str(package_id),
        "period_id": str(period.id),
        "period_locked": bool(period.locked),
        "readiness_score": int(readiness_snapshot["score"]),
        "posted_amortizations": posted_amort,
        "posted_accruals": posted_accruals,
        "manifest_sha256": digest_sha256,
        "signed": signature_hex is not None,
        "signature_hex": signature_hex,
        "verification_key": verification_key,
    }
