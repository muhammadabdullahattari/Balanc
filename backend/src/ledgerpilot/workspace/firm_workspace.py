"""Accounting Firm Workspace: Per-staff review queues, Client Attention Score,
Time-Saved metrics, and Bulk Client Chasing over async email outbox.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Query, Request
from pydantic import Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from ledgerpilot.audit.service import record
from ledgerpilot.database import set_context
from ledgerpilot.identity.dependencies import DB, Identity
from ledgerpilot.identity.mail import enqueue_workspace_email
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.schemas import Schema
from ledgerpilot.tenancy.service import authorize

router = APIRouter(prefix="/portfolio", tags=["firm-workspace"])


class FirmAssignmentUpdate(Schema):
    assignee_user_id: UUID | None = None
    sla_tier: Literal["standard", "priority", "vip"] = "standard"
    notes: str = Field(default="", max_length=1000)


class BulkChaseInput(Schema):
    business_ids: list[UUID] = Field(min_length=1, max_length=100)
    subject: str = Field(
        default="Action needed: missing receipts or open bookkeeping questions",
        min_length=3,
        max_length=200,
    )
    message: str = Field(
        default=(
            "Please upload your pending receipts and respond to open clarifications "
            "so we can close your books on schedule."
        ),
        min_length=5,
        max_length=2000,
    )


def compute_attention_score(
    *,
    unreviewed_bank_rows: int,
    overdue_close_tasks: int,
    open_clarifications: int,
    active_cash_warning: bool,
    days_to_tax_deadline: int | None,
    sla_tier: str = "standard",
) -> int:
    """Deterministic 0-100 Client Attention Score for firm triage ranking."""
    score = 0
    score += min(30, unreviewed_bank_rows * 2)
    score += min(25, overdue_close_tasks * 8)
    score += min(20, open_clarifications * 7)
    if active_cash_warning:
        score += 15
    if days_to_tax_deadline is not None:
        if days_to_tax_deadline <= 3:
            score += 15
        elif days_to_tax_deadline <= 7:
            score += 10
        elif days_to_tax_deadline <= 14:
            score += 5
    if sla_tier == "vip":
        score += 10
    elif sla_tier == "priority":
        score += 5
    return min(100, score)


def _safe_int(db: Session, sql: str, params: dict[str, Any]) -> int:
    try:
        with db.begin_nested():
            return int(db.scalar(text(sql), params) or 0)
    except Exception:
        return 0


def _collect_client_metrics(
    db: Session,
    actor_id: UUID,
    bid: UUID,
    name: str,
    currency: str,
) -> dict[str, Any]:
    set_context(db, actor_id, bid)
    unreviewed_bank = _safe_int(
        db,
        "SELECT count(*) FROM app.bank_rows WHERE business_id = :bid AND state = 'for_review'",
        {"bid": bid},
    )
    auto_matched = _safe_int(
        db,
        "SELECT count(*) FROM app.bank_rows WHERE business_id = :bid AND state <> 'for_review'",
        {"bid": bid},
    )
    ocr_extracted = _safe_int(
        db,
        "SELECT count(*) FROM app.evidence WHERE business_id = :bid AND status = 'extracted'",
        {"bid": bid},
    )
    scheduled_runs = _safe_int(
        db,
        "SELECT count(*) FROM app.scheduled_job_runs "
        "WHERE business_id = :bid AND status = 'completed'",
        {"bid": bid},
    )
    overdue_tasks = _safe_int(
        db,
        "SELECT count(*) FROM app.close_tasks "
        "WHERE business_id = :bid AND required = true AND state <> 'approved'",
        {"bid": bid},
    )
    open_clarifications = _safe_int(
        db,
        "SELECT count(*) FROM app.client_clarifications "
        "WHERE business_id = :bid AND status NOT IN ('resolved_closed', 'cancelled')",
        {"bid": bid},
    )
    has_cash_warning = (
        _safe_int(
            db,
            """
        SELECT count(*) FROM app.cash_warning_policies
        WHERE business_id = :bid
          AND enabled = true
          AND last_alerted_at >= now() - interval '14 days'
        """,
            {"bid": bid},
        )
        > 0
    )

    days_to_tax: int | None = None
    try:
        with db.begin_nested():
            nxt_due = db.scalar(
                text(
                    """
                    SELECT min(due_date) FROM app.tax_filing_calendar
                    WHERE business_id = :bid AND status IN ('upcoming', 'prepared')
                      AND due_date >= current_date
                    """
                ),
                {"bid": bid},
            )
            if nxt_due is not None:
                days_to_tax = (nxt_due - date.today()).days
    except Exception:
        days_to_tax = None

    assignee_id: str | None = None
    assignee_email: str | None = None
    sla_tier = "standard"
    notes = ""
    try:
        with db.begin_nested():
            arow = (
                db.execute(
                    text(
                        """
                    SELECT a.assignee_user_id, a.sla_tier, a.notes, u.email AS assignee_email
                    FROM app.firm_client_assignments a
                    LEFT JOIN app.users u ON u.id = a.assignee_user_id
                    WHERE a.business_id = :bid
                    """
                    ),
                    {"bid": bid},
                )
                .mappings()
                .one_or_none()
            )
            if arow is not None:
                assignee_id = str(arow["assignee_user_id"]) if arow["assignee_user_id"] else None
                assignee_email = str(arow["assignee_email"]) if arow["assignee_email"] else None
                sla_tier = str(arow["sla_tier"])
                notes = str(arow["notes"] or "")
    except Exception:
        pass

    attention = compute_attention_score(
        unreviewed_bank_rows=unreviewed_bank,
        overdue_close_tasks=overdue_tasks,
        open_clarifications=open_clarifications,
        active_cash_warning=has_cash_warning,
        days_to_tax_deadline=days_to_tax,
        sla_tier=sla_tier,
    )
    # Time-saved heuristic: 1.5m/matched row, 2.5m/OCR doc, 5m/scheduled run
    minutes_saved = int(round(auto_matched * 1.5 + ocr_extracted * 2.5 + scheduled_runs * 5.0))
    return {
        "business_id": str(bid),
        "business_name": name,
        "currency": currency,
        "assignee_user_id": assignee_id,
        "assignee_email": assignee_email,
        "sla_tier": sla_tier,
        "notes": notes,
        "attention_score": attention,
        "unreviewed_bank_rows": unreviewed_bank,
        "overdue_close_tasks": overdue_tasks,
        "open_clarifications": open_clarifications,
        "active_cash_warning": has_cash_warning,
        "days_to_tax_deadline": days_to_tax,
        "auto_matched_rows": auto_matched,
        "ocr_extracted_docs": ocr_extracted,
        "scheduled_runs_completed": scheduled_runs,
        "minutes_saved": minutes_saved,
    }


@router.get("/firm-workspace")
def get_firm_workspace(
    identity: Identity,
    db: DB,
    assignee_user_id: UUID | None = None,
    sla_tier: Literal["all", "standard", "priority", "vip"] = "all",
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    """Per-staff firm review queues, attention-ranked clients, and automation time-saved KPIs."""
    biz_rows = (
        db.execute(
            text(
                """
                SELECT b.id, b.name, b.currency
                FROM app.businesses b
                JOIN app.memberships m
                  ON m.business_id = b.id
                 AND m.user_id = :uid
                 AND m.active = true
                ORDER BY b.name ASC
                LIMIT :lim
                """
            ),
            {"uid": identity.user.id, "lim": limit},
        )
        .mappings()
        .all()
    )

    clients: list[dict[str, Any]] = []
    for br in biz_rows:
        item = _collect_client_metrics(
            db, identity.user.id, UUID(str(br["id"])), str(br["name"]), str(br["currency"])
        )
        if assignee_user_id is not None and item["assignee_user_id"] != str(assignee_user_id):
            continue
        if sla_tier != "all" and item["sla_tier"] != sla_tier:
            continue
        clients.append(item)

    clients.sort(key=lambda c: (-int(c["attention_score"]), str(c["business_name"]).lower()))
    total_minutes = sum(int(c["minutes_saved"]) for c in clients)
    return {
        "client_count": len(clients),
        "needs_attention_count": sum(1 for c in clients if int(c["attention_score"]) >= 25),
        "time_saved": {
            "total_minutes": total_minutes,
            "total_hours": round(total_minutes / 60.0, 1),
            "auto_matched_rows": sum(int(c["auto_matched_rows"]) for c in clients),
            "ocr_extracted_docs": sum(int(c["ocr_extracted_docs"]) for c in clients),
            "scheduled_runs_completed": sum(int(c["scheduled_runs_completed"]) for c in clients),
        },
        "items": clients,
    }


@router.patch("/assignments/{business_id}")
def upsert_client_assignment(
    business_id: UUID,
    data: FirmAssignmentUpdate,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    set_context(db, identity.user.id, business_id)
    authorize(db, identity, business_id, {"owner", "accountant"})
    row = (
        db.execute(
            text(
                """
                INSERT INTO app.firm_client_assignments (
                    id, business_id, assignee_user_id, sla_tier, notes, updated_by, updated_at
                ) VALUES (
                    :id, :bid, :auid, :tier, :notes, :uid, now()
                )
                ON CONFLICT (business_id) DO UPDATE SET
                    assignee_user_id = EXCLUDED.assignee_user_id,
                    sla_tier = EXCLUDED.sla_tier,
                    notes = EXCLUDED.notes,
                    updated_by = EXCLUDED.updated_by,
                    updated_at = now()
                RETURNING business_id, assignee_user_id, sla_tier, notes, updated_at
                """
            ),
            {
                "id": uuid4(),
                "bid": business_id,
                "auid": data.assignee_user_id,
                "tier": data.sla_tier,
                "notes": data.notes.strip(),
                "uid": identity.user.id,
            },
        )
        .mappings()
        .one()
    )
    record(db, identity.user.id, "firm.assignment_updated", business_id)
    return {
        "business_id": str(row["business_id"]),
        "assignee_user_id": str(row["assignee_user_id"]) if row["assignee_user_id"] else None,
        "sla_tier": str(row["sla_tier"]),
        "notes": str(row["notes"] or ""),
        "updated_at": row["updated_at"].isoformat(),
    }


@router.post("/bulk-chase", status_code=201)
def bulk_chase_clients(
    data: BulkChaseInput,
    request: Request,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    """Queue missing-document / open-clarification chases across selected authorized clients."""
    settings = request.app.state.settings
    results: list[dict[str, Any]] = []
    queued = 0
    skipped = 0

    for bid in list(dict.fromkeys(data.business_ids)):
        set_context(db, identity.user.id, bid)
        try:
            authorize(db, identity, bid, {"owner", "accountant"})
        except DomainError:
            skipped += 1
            results.append({"business_id": str(bid), "status": "forbidden"})
            continue

        target = (
            db.execute(
                text(
                    """
                SELECT b.name AS business_name, u.email AS owner_email
                FROM app.businesses b
                JOIN app.memberships m
                  ON m.business_id = b.id AND m.active = true
                JOIN app.users u
                  ON u.id = m.user_id AND NOT u.suspended AND u.verified = true
                WHERE b.id = :bid
                ORDER BY (m.role = 'owner') DESC, (u.id <> :actor) DESC
                LIMIT 1
                """
                ),
                {"bid": bid, "actor": identity.user.id},
            )
            .mappings()
            .one_or_none()
        )

        if target is None or not target["owner_email"]:
            skipped += 1
            results.append({"business_id": str(bid), "status": "no_verified_contact"})
            continue

        ok, provider, errs, job_id = enqueue_workspace_email(
            db,
            settings,
            business_id=bid,
            actor_id=identity.user.id,
            recipient=str(target["owner_email"]),
            subject=f"[{target['business_name']}] {data.subject.strip()}",
            body_text=(
                f"Hello,\n\n{data.message.strip()}\n\n"
                f"Workspace: {target['business_name']}\n"
                f"Requested by: {identity.user.email}"
            ),
            tag="firm_bulk_chase",
            idempotency_key=(
                f"bulk-chase:{bid}:{date.today().isoformat()}:{uuid4().hex[:6]}"
            ),
        )
        if ok:
            queued += 1
            record(db, identity.user.id, "firm.bulk_chase_sent", bid)
            results.append(
                {
                    "business_id": str(bid),
                    "business_name": str(target["business_name"]),
                    "recipient": str(target["owner_email"]),
                    "status": provider,
                    "job_id": str(job_id) if job_id else None,
                }
            )
        else:
            skipped += 1
            results.append(
                {
                    "business_id": str(bid),
                    "business_name": str(target["business_name"]),
                    "status": provider,
                    "errors": errs,
                }
            )

    return {
        "requested": len(data.business_ids),
        "queued_or_sent": queued,
        "skipped": skipped,
        "results": results,
    }
