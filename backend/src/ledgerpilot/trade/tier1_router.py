"""Sprint 2 API router: Estimates, Recurring Invoices, Fraud Shield, Payment Runs,
Close in a Day, and Full Workspace Archive Export.
"""

from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Query, Request, Response
from pydantic import Field

from ledgerpilot.audit.service import record
from ledgerpilot.documents import storage
from ledgerpilot.identity.dependencies import DB, Identity
from ledgerpilot.jobs import service as job_service
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.schemas import Schema
from ledgerpilot.tenancy.service import authorize
from ledgerpilot.trade import estimates as estimates_mod
from ledgerpilot.trade import fraud_shield as fraud_mod
from ledgerpilot.trade import recurring as recurring_mod
from ledgerpilot.workspace import close_day as close_day_mod
from ledgerpilot.workspace import demo_seed
from ledgerpilot.workspace.exports import build_full_workspace_archive

router = APIRouter(prefix="/businesses/{business_id}", tags=["tier1-sprint2"])


class FullArchiveRequest(Schema):
    include_evidence: bool = True
    async_mode: bool = False


class GenerateNowRequest(Schema):
    as_of: date | None = None
    note: str = Field(default="", max_length=200)


# --- 2.1 Estimates -> Invoice ---


@router.get("/estimates")
def list_estimates_endpoint(
    business_id: UUID,
    identity: Identity,
    db: DB,
    status: str | None = Query(default=None, max_length=24),
    limit: int = Query(default=100, ge=1, le=200),
) -> dict[str, Any]:
    authorize(db, identity, business_id)
    items = estimates_mod.list_estimates(db, business_id, status=status, limit=limit)
    return {"items": items, "count": len(items)}


@router.post("/estimates", status_code=201)
def create_estimate_endpoint(
    business_id: UUID,
    data: estimates_mod.EstimateCreate,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    return estimates_mod.create_estimate(db, identity, business_id, data)


@router.patch("/estimates/{estimate_id}")
def update_estimate_status_endpoint(
    business_id: UUID,
    estimate_id: UUID,
    data: estimates_mod.EstimateStatusUpdate,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    return estimates_mod.update_estimate_status(db, identity, business_id, estimate_id, data)


@router.post("/estimates/{estimate_id}/convert-to-invoice", status_code=201)
def convert_estimate_endpoint(
    business_id: UUID,
    estimate_id: UUID,
    data: estimates_mod.EstimateConvertInput,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    return estimates_mod.convert_estimate_to_invoice(db, identity, business_id, estimate_id, data)


# --- 2.1 Recurring Invoices ---


@router.get("/recurring-invoices")
def list_recurring_endpoint(
    business_id: UUID,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id)
    items = recurring_mod.list_recurring_templates(db, business_id)
    return {"items": items, "count": len(items)}


@router.post("/recurring-invoices", status_code=201)
def create_recurring_endpoint(
    business_id: UUID,
    data: recurring_mod.RecurringTemplateCreate,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    return recurring_mod.create_recurring_template(db, identity, business_id, data)


@router.patch("/recurring-invoices/{template_id}")
def update_recurring_endpoint(
    business_id: UUID,
    template_id: UUID,
    data: recurring_mod.RecurringTemplateUpdate,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    return recurring_mod.update_recurring_template(db, identity, business_id, template_id, data)


@router.post("/recurring-invoices/{template_id}/generate-now", status_code=201)
def generate_recurring_now_endpoint(
    business_id: UUID,
    template_id: UUID,
    request: Request,
    identity: Identity,
    db: DB,
    data: GenerateNowRequest | None = None,
) -> dict[str, Any]:
    as_of = data.as_of if data else None
    return recurring_mod.generate_recurring_now(
        db, request.app.state.settings, identity, business_id, template_id, as_of=as_of
    )


# --- 2.2 Close in a Day ---


@router.get("/close/live-readiness")
def live_close_readiness_endpoint(
    business_id: UUID,
    identity: Identity,
    db: DB,
    period_id: UUID | None = None,
) -> dict[str, Any]:
    authorize(db, identity, business_id, {"owner", "accountant", "reviewer", "auditor"})
    return close_day_mod.live_close_readiness(db, business_id, period_id=period_id)


@router.post("/close/finalize-period", status_code=201)
def execute_close_period_endpoint(
    business_id: UUID,
    data: close_day_mod.ExecuteClosePeriodInput,
    request: Request,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    return close_day_mod.execute_close_period(
        db, request.app.state.settings, identity, business_id, data
    )


# --- 2.3 Fraud Shield & Payment Runs ---


@router.get("/fraud-shield/alerts")
def fraud_shield_alerts_endpoint(
    business_id: UUID,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id)
    return fraud_mod.get_fraud_shield_alerts(db, business_id)


@router.get("/payment-runs")
def list_payment_runs_endpoint(
    business_id: UUID,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id)
    items = fraud_mod.list_payment_runs(db, business_id)
    return {"items": items, "count": len(items)}


@router.post("/payment-runs", status_code=201)
def create_payment_run_endpoint(
    business_id: UUID,
    data: fraud_mod.PaymentRunCreate,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    return fraud_mod.create_payment_run(db, identity, business_id, data)


@router.post("/payment-runs/{run_id}/approve")
def approve_payment_run_endpoint(
    business_id: UUID,
    run_id: UUID,
    data: fraud_mod.PaymentRunApproveInput,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    return fraud_mod.approve_payment_run(db, identity, business_id, run_id, data)


@router.get(
    "/payment-runs/{run_id}/export.csv",
    response_class=Response,
    responses={200: {"content": {"text/csv": {"schema": {"type": "string"}}}}},
)
def export_payment_run_csv_endpoint(
    business_id: UUID,
    run_id: UUID,
    identity: Identity,
    db: DB,
) -> Response:
    fname, csv_text = fraud_mod.export_payment_run_csv(db, identity, business_id, run_id)
    return Response(
        csv_text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "Cache-Control": "no-store",
        },
    )


# --- 2.4 No Lock-In Full Workspace Archive ---


@router.post("/exports/full-archive", status_code=201)
def request_full_archive_endpoint(
    business_id: UUID,
    data: FullArchiveRequest,
    request: Request,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, {"owner", "accountant"})
    settings = request.app.state.settings
    archive_id = str(uuid4())
    if data.async_mode:
        job = job_service.enqueue(
            db,
            business_id=business_id,
            created_by=identity.user.id,
            queue="reports",
            kind="full_workspace_archive",
            payload={"include_evidence": data.include_evidence, "archive_id": archive_id},
            idempotency_key=f"full-archive:{archive_id}",
            timeout_seconds=300,
        )
        record(db, identity.user.id, "export.full_archive_queued", business_id, job.id)
        return {
            "status": "queued",
            "job_id": str(job.id),
            "download_path": (
                f"/api/v1/businesses/{business_id}/exports/full-archive/download?job_id={job.id}"
            ),
        }

    raw_zip, summary = build_full_workspace_archive(
        db, settings, business_id, identity.user.id, include_evidence=data.include_evidence
    )
    archive_uuid = UUID(archive_id)
    stored = False
    try:
        storage.put(settings, business_id, archive_uuid, raw_zip)
        stored = True
    except Exception:
        stored = False
    record(db, identity.user.id, "export.full_archive_built", business_id)
    return {
        "status": "ready",
        "archive_id": archive_id,
        "stored_in_object_storage": stored,
        **summary,
        "download_path": (
            f"/api/v1/businesses/{business_id}/exports/full-archive/download"
            f"?include_evidence={'true' if data.include_evidence else 'false'}"
        ),
    }


@router.get(
    "/exports/full-archive/download",
    response_class=Response,
    responses={
        200: {"content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}}}
    },
)
def download_full_archive_endpoint(
    business_id: UUID,
    request: Request,
    identity: Identity,
    db: DB,
    include_evidence: bool = True,
    job_id: UUID | None = None,
) -> Response:
    authorize(db, identity, business_id, {"owner", "accountant"})
    settings = request.app.state.settings
    if job_id is not None:
        job = job_service.get_job(db, business_id, job_id)
        if job is None:
            raise DomainError("ERR_NOT_FOUND", "Archive job not found.", 404)
        if job.state != "succeeded" or not isinstance(job.result, dict):
            raise DomainError("ERR_CONFLICT", f"Archive job is currently {job.state}.", 409)
        obj_key = str(job.result.get("object_key") or "")
        content_hash = str(job.result.get("content_hash") or "")
        if not obj_key or not content_hash:
            raise DomainError("ERR_NOT_FOUND", "Archive payload missing.", 404)
        raw_zip = storage.get(settings, obj_key, content_hash)
    else:
        raw_zip, _summary = build_full_workspace_archive(
            db, settings, business_id, identity.user.id, include_evidence=include_evidence
        )
    record(db, identity.user.id, "export.full_archive_downloaded", business_id)
    return Response(
        raw_zip,
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                f'attachment; filename="balanc-full-archive-{str(business_id)[:8]}.zip"'
            ),
            "Cache-Control": "no-store",
        },
    )


# ---------------------------------------------------------------------------
# Tier 2 Sprint 9 — Realistic Regional Demo Seed (PKR / AED)
# ---------------------------------------------------------------------------


@router.post("/demo/seed-regional", status_code=201)
def seed_regional_demo_endpoint(
    business_id: UUID,
    data: demo_seed.DemoSeedInput,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    return demo_seed.seed_regional_demo_workspace(db, identity, business_id, data)
