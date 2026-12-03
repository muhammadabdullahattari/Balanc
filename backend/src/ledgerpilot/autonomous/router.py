"""Autonomous AI Finance Office v2.0 REST API router (Phases I-N)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, File, Query, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import text

from ledgerpilot.accounting.macrs import (
    compute_dual_depreciation_schedule,
    scan_capitalization_candidates,
)
from ledgerpilot.audit.service import record
from ledgerpilot.banking.merchants import (
    learn_merchant_category,
    normalize_merchant,
    suggest_merchants,
)
from ledgerpilot.banking.ofx_parser import ofx_to_rows
from ledgerpilot.connectors.payroll import parse_payroll_register_csv
from ledgerpilot.connectors.settlements import (
    unbundle_settlement_csv,
    unbundle_settlement_rows,
)
from ledgerpilot.identity.dependencies import DB, Identity
from ledgerpilot.jobs.scheduler import (
    ScheduledJobKind,
    list_scheduled_jobs,
    upsert_scheduled_job,
)
from ledgerpilot.reports.flux import generate_flux_report
from ledgerpilot.shared.containment import is_hosted, operation_allowed
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.tenancy.service import authorize, get_business
from ledgerpilot.trade.deductions import evaluate_short_pay
from ledgerpilot.trade.fraud_sentinel import (
    build_vapid_alert_payload,
    evaluate_vendor_fraud_risk,
    generate_local_vapid_keypair,
    log_fraud_sentinel_event,
    register_push_subscription,
    validate_tax_id,
)
from ledgerpilot.workspace.accruals import (
    approve_accrual_candidate,
    list_accrual_candidates,
    run_day1_auto_reversals,
    scan_month_end_accruals,
)
from ledgerpilot.workspace.amortization import (
    create_amortization_schedule,
    list_amortization_schedules,
    run_monthly_amortization,
)
from ledgerpilot.workspace.auto_post import (
    AutoPostJobKind,
    list_auto_post_policies,
    upsert_auto_post_policy,
)
from ledgerpilot.workspace.chasing import (
    create_document_chase,
    list_document_chases,
    match_chased_receipt,
    verify_signed_upload_token,
)
from ledgerpilot.workspace.intercompany import (
    build_intercompany_mirror_entries,
    create_intercompany_link,
    list_intercompany_pairs,
    record_intercompany_pair,
    verify_dual_membership,
)
from ledgerpilot.workspace.landed_cost import (
    prorate_landed_cost,
    save_landed_cost_allocation,
)
from ledgerpilot.workspace.workpapers import build_workpapers_xlsx

router = APIRouter(tags=["autonomous-v2"])

_ALL_ROLES = {"owner", "accountant", "bookkeeper", "reviewer"}
_WRITE_ROLES = {"owner", "accountant", "bookkeeper"}
_APPROVE_ROLES = {"owner", "accountant"}


class ScheduledJobIn(BaseModel):
    job_kind: ScheduledJobKind
    cron_expression: str | None = Field(default=None, max_length=64)
    timezone: str = Field(default="UTC", max_length=64)
    enabled: bool = True


class AutoPostPolicyIn(BaseModel):
    job_kind: AutoPostJobKind
    enabled: bool = False
    max_amount: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0.00"))


class OfxImportIn(BaseModel):
    ofx_content: str = Field(min_length=10, max_length=5_000_000)


class MerchantNormalizeIn(BaseModel):
    raw_descriptor: str = Field(min_length=1, max_length=255)
    amount: Decimal = Decimal("-100.00")
    use_llm: bool = True


class ReviewDecisionIn(BaseModel):
    action: str = Field(pattern="^(approve|reclassify|skip)$")
    category: str | None = Field(default=None, max_length=120)
    note: str = Field(default="", max_length=400)


class AccrualScanIn(BaseModel):
    period_end: date


class AccrualApproveIn(BaseModel):
    expense_account_id: UUID | None = None
    accrued_liability_account_id: UUID | None = None
    idempotency_key: str | None = Field(default=None, min_length=16, max_length=100)
    expected_version: int | None = Field(default=None, ge=0)


class AccrualReverseIn(BaseModel):
    as_of: date


class AmortizationCreateIn(BaseModel):
    schedule_type: str = Field(pattern="^(prepaid_expense|deferred_revenue)$")
    total_amount: Decimal = Field(gt=Decimal("0.00"))
    start_date: date
    end_date: date
    currency: str = Field(default="USD", min_length=3, max_length=3)
    debit_account_id: UUID | None = None
    credit_account_id: UUID | None = None


class AmortizationRunIn(BaseModel):
    as_of: date


class FluxBalanceItem(BaseModel):
    account_code: str
    account_name: str
    account_type: str = "expense"
    balance: Decimal


class FluxRunIn(BaseModel):
    period_start: date
    period_end: date
    current_balances: list[FluxBalanceItem]
    prior_month_balances: list[FluxBalanceItem]
    prior_year_balances: list[FluxBalanceItem] | None = None


class DocumentChaseIn(BaseModel):
    recipient_email: str = Field(min_length=5, max_length=255)
    target_entity_id: UUID | None = None
    channel: str = Field(default="email", pattern="^(email|slack|whatsapp)$")
    transaction_summary: str = Field(default="", max_length=300)


class PublicUploadIn(BaseModel):
    filename: str = Field(min_length=1, max_length=200)
    file_content_b64: str | None = Field(default=None, max_length=25_000_000)
    extracted_vendor: str = Field(default="", max_length=160)
    extracted_amount: Decimal = Field(default=Decimal("0.00"))
    expected_vendor: str = Field(default="", max_length=160)
    expected_amount: Decimal = Field(default=Decimal("0.00"))


class ShortPayEvaluateIn(BaseModel):
    invoice_number: str = Field(min_length=1, max_length=80)
    customer_name: str = Field(min_length=1, max_length=160)
    invoice_amount: Decimal = Field(gt=Decimal("0.00"))
    paid_amount: Decimal = Field(ge=Decimal("0.00"))
    invoice_date: date
    payment_date: date
    payment_terms: str = Field(default="Net 30", max_length=40)
    remittance_note: str = Field(default="", max_length=400)
    tone_profile: str = Field(default="friendly_firm", max_length=40)


class PayrollParseIn(BaseModel):
    provider: str = Field(default="gusto", max_length=32)
    csv_text: str = Field(min_length=10, max_length=2_000_000)
    bank_withdrawal_amount: Decimal | None = None


class SettlementUnbundleIn(BaseModel):
    provider: str = Field(default="paypal", max_length=32)
    csv_text: str | None = None
    rows: list[dict[str, Any]] | None = None


class IntercompanyLinkIn(BaseModel):
    counterparty_business_id: UUID
    ic_receivable_account_id: UUID | None = None
    ic_revenue_account_id: UUID | None = None


class IntercompanyMirrorIn(BaseModel):
    counterparty_business_id: UUID | None = None
    source_journal_id: UUID | None = None
    entity_a_name: str = Field(min_length=1, max_length=120)
    entity_b_name: str = Field(min_length=1, max_length=120)
    amount: Decimal = Field(gt=Decimal("0.00"))
    currency: str = Field(default="USD", min_length=3, max_length=3)
    fx_rate_to_b: Decimal = Field(default=Decimal("1.000000"), gt=Decimal("0"))
    description: str = Field(default="Intercompany management fee", max_length=240)
    reference: str = Field(default="", max_length=200)
    posting_date: date | None = None


class FraudCheckIn(BaseModel):
    vendor_name: str = Field(min_length=1, max_length=160)
    invoice_text: str = Field(min_length=1, max_length=20_000)
    invoice_amount: Decimal = Field(gt=Decimal("0.00"))
    historical_avg_amount: Decimal | None = None
    known_bank_hash: str | None = None
    sender_domain: str = ""
    vendor_domain: str = ""
    tax_id: str = ""
    country_code: str = "US"


class TaxIdValidateIn(BaseModel):
    tax_id: str = Field(min_length=1, max_length=64)
    country_code: str = Field(default="US", min_length=2, max_length=2)
    check_eu_vies_online: bool = False


class PushSubscribeIn(BaseModel):
    endpoint: str = Field(min_length=10, max_length=500)
    p256dh: str = Field(min_length=8, max_length=255)
    auth_secret: str = Field(min_length=8, max_length=255)


class CapexScanIn(BaseModel):
    threshold: Decimal = Field(default=Decimal("2500.00"), gt=Decimal("0"))
    expense_lines: list[dict[str, Any]]


class MacrsScheduleIn(BaseModel):
    asset_name: str = Field(min_length=1, max_length=160)
    cost: Decimal = Field(gt=Decimal("0.00"))
    salvage_value: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0.00"))
    gaap_useful_life_years: int = Field(default=5, ge=1, le=40)
    macrs_recovery_period: int = Field(default=5)
    section_179_amount: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0.00"))
    convention: str = Field(default="half_year", max_length=32)


class LandedCostIn(BaseModel):
    total_landed_cost: Decimal = Field(gt=Decimal("0.00"))
    allocation_basis: str = Field(default="weight", pattern="^(weight|volume|value|quantity)$")
    sku_lines: list[dict[str, Any]]
    save: bool = False
    bill_reference: str = Field(default="", max_length=120)
    cost_kind: str = Field(default="freight", pattern="^(freight|customs|duty|insurance)$")


class WorkpapersRequestIn(BaseModel):
    business_name: str = Field(default="Workspace", max_length=160)
    period_start: date
    period_end: date
    sheet_data: dict[str, list[dict[str, Any]]] | None = None


@router.get("/businesses/{business_id}/autonomous/schedules")
def get_schedules(business_id: UUID, identity: Identity, db: DB) -> dict[str, Any]:
    authorize(db, identity, business_id, _ALL_ROLES)
    return {"items": list_scheduled_jobs(db, business_id)}


@router.post("/businesses/{business_id}/autonomous/schedules")
def post_schedule(
    business_id: UUID,
    payload: ScheduledJobIn,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, _APPROVE_ROLES)
    job = upsert_scheduled_job(
        db,
        business_id=business_id,
        actor_id=identity.user.id,
        job_kind=payload.job_kind,
        cron_expr=payload.cron_expression,
        timezone=payload.timezone,
        enabled=payload.enabled,
    )
    db.commit()
    return job


@router.get("/businesses/{business_id}/autonomous/auto-post-policies")
def get_auto_post_policies(business_id: UUID, identity: Identity, db: DB) -> dict[str, Any]:
    authorize(db, identity, business_id, _ALL_ROLES)
    return {"items": list_auto_post_policies(db, business_id)}


@router.post("/businesses/{business_id}/autonomous/auto-post-policies")
def post_auto_post_policy(
    business_id: UUID,
    payload: AutoPostPolicyIn,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    policy = upsert_auto_post_policy(
        db,
        identity,
        business_id,
        job_kind=payload.job_kind,
        enabled=payload.enabled,
        max_amount=payload.max_amount,
    )
    db.commit()
    return policy


@router.post("/businesses/{business_id}/bank-accounts/{account_id}/imports/ofx")
def import_ofx_statement(
    business_id: UUID,
    account_id: UUID,
    payload: OfxImportIn,
    request: Request,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, _WRITE_ROLES)
    rows = ofx_to_rows(payload.ofx_content)
    settings = request.app.state.settings
    enriched = []
    for r in rows:
        norm = normalize_merchant(
            db,
            business_id,
            r["description"],
            amount=Decimal(r["amount"]),
            settings=settings,
            use_llm=False,
        )
        enriched.append({**r, "merchant": norm})
    db.commit()
    return {
        "account_id": str(account_id),
        "imported_count": len(enriched),
        "transactions": enriched,
    }


@router.post("/businesses/{business_id}/banking/merchants/normalize")
def normalize_merchant_descriptor(
    business_id: UUID,
    payload: MerchantNormalizeIn,
    request: Request,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, _ALL_ROLES)
    result = normalize_merchant(
        db,
        business_id,
        payload.raw_descriptor,
        amount=payload.amount,
        settings=request.app.state.settings,
        use_llm=payload.use_llm,
    )
    db.commit()
    return result


@router.get("/businesses/{business_id}/review-queue")
def get_review_queue(
    business_id: UUID,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, _ALL_ROLES)
    rows = (
        db.execute(
            text(
                """
                SELECT r.id, r.accounting_date, r.description, r.amount,
                       d.action = 'skip' AS skipped
                FROM app.bank_rows r
                LEFT JOIN app.review_decisions d
                  ON d.business_id = r.business_id AND d.bank_row_id = r.id
                WHERE r.business_id = :bid AND r.state = 'for_review'
                  AND (d.action IS NULL OR d.action = 'skip')
                ORDER BY (d.action = 'skip') NULLS FIRST, d.decided_at NULLS FIRST,
                         r.accounting_date DESC, r.id
                LIMIT 50
                """
            ),
            {"bid": business_id},
        )
        .mappings()
        .all()
    )
    waiting = db.scalar(
        text(
            """
            SELECT count(*)
            FROM app.bank_rows r
            LEFT JOIN app.review_decisions d
              ON d.business_id = r.business_id AND d.bank_row_id = r.id
            WHERE r.business_id = :bid AND r.state = 'for_review'
              AND (d.action IS NULL OR d.action = 'skip')
            """
        ),
        {"bid": business_id},
    )
    currency = get_business(db, business_id).currency
    amounts = [Decimal(str(r["amount"])).quantize(Decimal("0.01")) for r in rows]
    suggestions = suggest_merchants(
        db,
        business_id,
        [(str(r["description"]), amt) for r, amt in zip(rows, amounts, strict=True)],
    )
    items: list[dict[str, Any]] = [
        {
            "bank_row_id": str(r["id"]),
            "posted_date": r["accounting_date"].isoformat(),
            "raw_description": r["description"],
            "amount": str(amt),
            "currency": currency,
            "merchant_name": norm["normalized_name"],
            "suggested_category": norm["business_category"],
            "confidence": norm["confidence"],
            "logo_url": norm["logo_url"],
            "journal_preview": norm["journal_preview"],
            "skipped": bool(r["skipped"]),
        }
        for r, amt, norm in zip(rows, amounts, suggestions, strict=True)
    ]
    # count is everything still waiting, which can be more than the 50 shown.
    return {"items": items, "count": int(waiting or 0)}


@router.post("/businesses/{business_id}/review-queue/{bank_row_id}/decision")
def decide_review_item(
    business_id: UUID,
    bank_row_id: UUID,
    payload: ReviewDecisionIn,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, _WRITE_ROLES)
    row = (
        db.execute(
            text(
                "SELECT id, description, state FROM app.bank_rows "
                "WHERE business_id = :bid AND id = :rid"
            ),
            {"bid": business_id, "rid": bank_row_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise DomainError("ERR_NOT_FOUND", "Bank transaction not found.", 404)

    category = (payload.category or "").strip()
    if payload.action == "reclassify" and not category:
        raise DomainError("ERR_VALIDATION", "Choose a category to reclassify.", 422)
    if category:
        learn_merchant_category(db, business_id, str(row["description"]), category)

    # Remembered per transaction, so the queue keeps its place across refreshes,
    # devices and teammates. A later decision replaces an earlier one.
    db.execute(
        text(
            """
            INSERT INTO app.review_decisions
              (business_id, bank_row_id, action, category, note, decided_by)
            VALUES (:bid, :rid, :action, :category, :note, :uid)
            ON CONFLICT (business_id, bank_row_id) DO UPDATE SET
              action = EXCLUDED.action,
              category = EXCLUDED.category,
              note = EXCLUDED.note,
              decided_by = EXCLUDED.decided_by,
              decided_at = now()
            """
        ),
        {
            "bid": business_id,
            "rid": bank_row_id,
            "action": payload.action,
            "category": category or None,
            "note": payload.note.strip()[:1000],
            "uid": identity.user.id,
        },
    )
    record(
        db,
        identity.user.id,
        "review_queue.decision",
        business_id,
        bank_row_id,
        {"status": payload.action, "reason": payload.note.strip() or payload.action},
    )
    # Reviewing only records the decision. Categorising a transaction posts a journal,
    # which happens through the Banking disposition workflow with its own approval.
    return {
        "bank_row_id": str(bank_row_id),
        "action": payload.action,
        "category": category or None,
        "note": payload.note,
        "decided_by": str(identity.user.id),
        "status": "recorded",
        "categorized": False,
        "bank_row_state": str(row["state"]),
        "next_step": "Post this transaction from Banking to record it in the ledger.",
    }


@router.get("/businesses/{business_id}/autonomous/accruals")
def get_accruals(business_id: UUID, identity: Identity, db: DB) -> dict[str, Any]:
    authorize(db, identity, business_id, _ALL_ROLES)
    return {"items": list_accrual_candidates(db, business_id)}


@router.post("/businesses/{business_id}/autonomous/accruals/scan")
def post_accruals_scan(
    business_id: UUID,
    payload: AccrualScanIn,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, _APPROVE_ROLES)
    staged = scan_month_end_accruals(db, business_id, payload.period_end, identity.user.id)
    db.commit()
    return {"staged_count": len(staged), "items": staged}


@router.post("/businesses/{business_id}/autonomous/accruals/{candidate_id}/approve")
def post_approve_accrual(
    business_id: UUID,
    candidate_id: UUID,
    identity: Identity,
    db: DB,
    payload: AccrualApproveIn | None = None,
) -> dict[str, Any]:
    authorize(db, identity, business_id, _APPROVE_ROLES, posting=True)
    body = payload or AccrualApproveIn()
    res = approve_accrual_candidate(
        db,
        identity,
        business_id,
        candidate_id,
        expense_account_id=body.expense_account_id,
        accrued_liability_account_id=body.accrued_liability_account_id,
        idempotency_key=body.idempotency_key,
        expected_version=body.expected_version,
    )
    db.commit()
    return res


@router.post("/businesses/{business_id}/autonomous/accruals/reverse-due")
def post_reverse_due_accruals(
    business_id: UUID,
    payload: AccrualReverseIn,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, _APPROVE_ROLES, posting=True)
    res = run_day1_auto_reversals(db, identity, business_id, payload.as_of)
    db.commit()
    return res


@router.get("/businesses/{business_id}/autonomous/amortization")
def get_amortization(business_id: UUID, identity: Identity, db: DB) -> dict[str, Any]:
    authorize(db, identity, business_id, _ALL_ROLES)
    return {"items": list_amortization_schedules(db, business_id)}


@router.post("/businesses/{business_id}/autonomous/amortization")
def post_amortization(
    business_id: UUID,
    payload: AmortizationCreateIn,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, _APPROVE_ROLES)
    res = create_amortization_schedule(
        db,
        business_id,
        schedule_type=payload.schedule_type,
        total_amount=payload.total_amount,
        start_date=payload.start_date,
        end_date=payload.end_date,
        currency=payload.currency,
        debit_account_id=payload.debit_account_id,
        credit_account_id=payload.credit_account_id,
        created_by=identity.user.id,
    )
    db.commit()
    return res


@router.post("/businesses/{business_id}/autonomous/amortization/run")
def post_run_amortization(
    business_id: UUID,
    payload: AmortizationRunIn,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, _APPROVE_ROLES, posting=True)
    res = run_monthly_amortization(db, identity, business_id, payload.as_of)
    db.commit()
    return res


@router.post("/businesses/{business_id}/reports/flux-analysis")
def post_flux_analysis(
    business_id: UUID,
    payload: FluxRunIn,
    request: Request,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, _ALL_ROLES)
    return generate_flux_report(
        business_id=business_id,
        period_start=payload.period_start,
        period_end=payload.period_end,
        current_balances=[b.model_dump() for b in payload.current_balances],
        prior_month_balances=[b.model_dump() for b in payload.prior_month_balances],
        prior_year_balances=(
            [b.model_dump() for b in payload.prior_year_balances]
            if payload.prior_year_balances is not None
            else None
        ),
        settings=request.app.state.settings,
    )


@router.get("/businesses/{business_id}/capabilities")
def get_workspace_capabilities(
    business_id: UUID,
    request: Request,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    """Return honest per-feature availability flags for the active workspace."""
    authorize(db, identity, business_id, _ALL_ROLES)
    settings = request.app.state.settings
    hosted = is_hosted(settings)
    has_stripe_fc = bool(
        db.scalar(
            text(
                "SELECT 1 FROM app.connector_accounts "
                "WHERE business_id = :bid AND connector_kind = 'stripe_fc' "
                "AND status = 'connected' LIMIT 1"
            ),
            {"bid": business_id},
        )
    )
    return {
        "hosted": hosted,
        "accruals_posting": True,
        "amortization_posting": True,
        "public_receipt_upload": True,
        "supplier_payment_export": True,
        "bulk_ingestion": True,
        "inbound_email": bool(
            settings.inbound_email_webhook_secret
            and settings.inbound_email_webhook_secret.get_secret_value().strip()
        ),
        "async_email_outbox": bool(settings.email_async_outbox),
        "bank_feed_sync": operation_allowed(settings, "bank_feed_sync") and has_stripe_fc,
        "connector_bank_feed_sync": operation_allowed(settings, "connector_bank_feed_sync")
        and has_stripe_fc,
        "ecommerce_sync": operation_allowed(settings, "ecommerce_sync"),
        "cloud_drive_sync": operation_allowed(settings, "cloud_drive_sync"),
        "supplier_portal_sync": operation_allowed(settings, "supplier_portal_sync"),
        "online_migration": operation_allowed(settings, "online_migration"),
        "disaster_recovery_drill": operation_allowed(settings, "disaster_recovery_drill"),
    }


@router.get("/businesses/{business_id}/autonomous/chasing")
def get_chases(business_id: UUID, identity: Identity, db: DB) -> dict[str, Any]:
    authorize(db, identity, business_id, _ALL_ROLES)
    return {"items": list_document_chases(db, business_id)}


@router.post("/businesses/{business_id}/autonomous/chasing")
def post_chase(
    business_id: UUID,
    payload: DocumentChaseIn,
    request: Request,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, _WRITE_ROLES)
    res = create_document_chase(
        db,
        request.app.state.settings,
        business_id,
        recipient_email=payload.recipient_email,
        bank_transaction_id=payload.target_entity_id,
        channel=payload.channel,
        transaction_summary=payload.transaction_summary,
        actor_id=identity.user.id,
    )
    db.commit()
    return res


@router.post("/public-uploads/{token}")
async def post_public_chase_upload(
    token: str,
    payload: PublicUploadIn,
    request: Request,
    db: DB,
) -> dict[str, Any]:
    """Single-use HMAC + DB verified 7-day upload endpoint for chased receipts."""
    import base64
    from collections.abc import AsyncIterator
    from uuid import uuid4

    from sqlalchemy import event

    from ledgerpilot.database import set_context
    from ledgerpilot.documents import storage
    from ledgerpilot.documents.understanding import extract_structured_document
    from ledgerpilot.workspace.chasing import token_digest
    from ledgerpilot.workspace.models import Evidence, EvidenceJob, EvidenceLink

    settings = request.app.state.settings
    bid, cid = verify_signed_upload_token(settings, token)

    claimed = (
        db.execute(
            text(
                "SELECT bank_transaction_id, actor_id, expected_amount, expected_description "
                "FROM app.claim_public_chase_upload(:bid, :cid, :thash)"
            ),
            {"bid": bid, "cid": cid, "thash": token_digest(token)},
        )
        .mappings()
        .first()
    )
    if claimed is None:
        raise DomainError(
            "ERR_TOKEN_EXPIRED",
            "This upload link has expired or has already been used.",
            410,
        )

    actor_id = UUID(str(claimed["actor_id"]))
    bank_txn_id = UUID(str(claimed["bank_transaction_id"]))
    expected_amount = abs(Decimal(str(claimed["expected_amount"]))).quantize(Decimal("0.01"))
    expected_vendor = str(claimed["expected_description"] or "")

    set_context(db, actor_id, bid)

    raw_bytes: bytes | None = None
    if payload.file_content_b64:
        try:
            raw_bytes = base64.b64decode(payload.file_content_b64, validate=True)
        except Exception as exc:
            raise DomainError(
                "ERR_VALIDATION", "Uploaded file payload is not valid base64.", 422
            ) from exc
    elif is_hosted(settings):
        raise DomainError(
            "ERR_VALIDATION",
            "Attach a receipt file (PDF, PNG, JPEG, or HEIC) to complete this upload.",
            422,
        )

    evidence_id: UUID | None = None
    extracted_vendor = payload.extracted_vendor
    extracted_amount = payload.extracted_amount

    if raw_bytes is not None:
        if not raw_bytes or len(raw_bytes) > settings.evidence_max_bytes:
            raise DomainError(
                "ERR_FILE_SIZE", "Upload is empty or exceeds the configured cap.", 413
            )
        clean_name = payload.filename.strip().replace("/", "_").replace("\\", "_")[:200]
        media_type = storage.detect(raw_bytes, clean_name)
        storage.cipher(settings)
        eid = uuid4()

        async def _chunks() -> AsyncIterator[bytes]:
            yield raw_bytes

        key, digest_hex, size = await storage.put_stream_async(
            settings, bid, eid, _chunks(), max_bytes=settings.evidence_max_bytes
        )

        def _cleanup(*_: object) -> None:
            storage.delete(settings, key)

        event.listen(db, "after_rollback", _cleanup, once=True)
        item = Evidence(
            id=eid,
            business_id=bid,
            filename=clean_name,
            content_hash=digest_hex,
            media_type=media_type,
            size=size,
            status="quarantined",
            scan_version=None,
            object_key=key,
            raw_text=None,
            extraction={
                "status": "queued",
                "reason": "Uploaded via chased receipt link; awaiting scan.",
                "fields": [],
                "model_version": None,
            },
            created_by=actor_id,
        )
        db.add(item)
        db.flush()
        db.add(EvidenceJob(business_id=bid, evidence_id=eid, created_by=actor_id))
        db.add(
            EvidenceLink(
                business_id=bid,
                evidence_id=eid,
                resource_kind="bank_row",
                resource_id=bank_txn_id,
                created_by=actor_id,
            )
        )
        db.flush()
        evidence_id = eid

        if not extracted_vendor and media_type == "application/pdf":
            try:
                import re as _re

                decoded = raw_bytes.decode("latin-1", errors="ignore")
                pdf_text = " ".join(_re.findall(r"\(([^()]{2,200})\)", decoded))
                if pdf_text:
                    parsed = extract_structured_document(
                        pdf_text,
                        filename=clean_name,
                        default_currency=get_business(db, bid).currency,
                        settings=settings,
                    )
                    extracted_vendor = str(parsed.get("vendor_name") or "")
                    if parsed.get("total_amount"):
                        extracted_amount = Decimal(str(parsed["total_amount"]))
            except Exception:
                pass

    match = match_chased_receipt(
        db,
        bid,
        expected_amount=expected_amount,
        extracted_amount=extracted_amount,
        expected_vendor=expected_vendor,
        extracted_vendor=extracted_vendor,
    )
    record(db, actor_id, "chase.receipt_uploaded", bid, evidence_id or cid)
    db.commit()
    return {
        "chase_event_id": str(cid),
        "business_id": str(bid),
        "evidence_id": str(evidence_id) if evidence_id else None,
        "filename": payload.filename,
        "status": "matched" if match["auto_linked"] else "received",
        **match,
    }


@router.post("/businesses/{business_id}/trade/deductions/evaluate")
def post_evaluate_short_pay(
    business_id: UUID,
    payload: ShortPayEvaluateIn,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, _ALL_ROLES)
    return evaluate_short_pay(
        invoice_number=payload.invoice_number,
        customer_name=payload.customer_name,
        invoice_amount=payload.invoice_amount,
        paid_amount=payload.paid_amount,
        invoice_date=payload.invoice_date,
        payment_date=payload.payment_date,
        payment_terms=payload.payment_terms,
        remittance_note=payload.remittance_note,
        tone_profile=payload.tone_profile,
    )


@router.post("/businesses/{business_id}/connectors/payroll/parse")
def post_parse_payroll(
    business_id: UUID,
    payload: PayrollParseIn,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, _WRITE_ROLES)
    return parse_payroll_register_csv(
        payload.csv_text,
        provider=payload.provider,
        bank_withdrawal_amount=payload.bank_withdrawal_amount,
    )


@router.get(
    "/businesses/{business_id}/connectors/payroll/templates/{regime}",
    responses={200: {"content": {"text/csv": {"schema": {"type": "string"}}}}},
)
def get_payroll_template(
    business_id: UUID,
    regime: str,
    identity: Identity,
    db: DB,
) -> Response:
    from ledgerpilot.connectors.payroll import payroll_template_csv

    authorize(db, identity, business_id, _ALL_ROLES)
    fname, csv_body = payroll_template_csv(regime)
    return Response(
        csv_body.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/businesses/{business_id}/connectors/payroll/parse-file")
async def post_parse_payroll_file(
    business_id: UUID,
    identity: Identity,
    db: DB,
    file: Annotated[UploadFile, File(...)],
    provider: Annotated[str, Query(max_length=32)] = "pakistan",
    bank_withdrawal_amount: Annotated[Decimal | None, Query()] = None,
) -> dict[str, Any]:
    from ledgerpilot.connectors.payroll import parse_payroll_register_bytes

    authorize(db, identity, business_id, _WRITE_ROLES)
    raw = await file.read(5 * 1024 * 1024 + 1)
    if len(raw) > 5 * 1024 * 1024:
        raise DomainError("ERR_PAYLOAD_TOO_LARGE", "Payroll file exceeds 5 MiB limit.", 413)
    return parse_payroll_register_bytes(
        raw,
        filename=file.filename or "payroll.csv",
        provider=provider,
        bank_withdrawal_amount=bank_withdrawal_amount,
    )


@router.post("/businesses/{business_id}/connectors/settlements/unbundle")
def post_unbundle_settlement(
    business_id: UUID,
    payload: SettlementUnbundleIn,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, _WRITE_ROLES)
    if payload.csv_text:
        return unbundle_settlement_csv(payload.provider, payload.csv_text)
    if payload.rows is not None:
        return unbundle_settlement_rows(provider=payload.provider, rows=payload.rows)
    raise DomainError("ERR_VALIDATION", "Provide either csv_text or rows.", 422)


@router.post("/businesses/{business_id}/intercompany/links")
def post_intercompany_link(
    business_id: UUID,
    payload: IntercompanyLinkIn,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, _APPROVE_ROLES)
    res = create_intercompany_link(
        db,
        user_id=identity.user.id,
        business_id=business_id,
        counterparty_business_id=payload.counterparty_business_id,
        ic_receivable_account_id=payload.ic_receivable_account_id,
        ic_revenue_account_id=payload.ic_revenue_account_id,
    )
    db.commit()
    return res


@router.get("/businesses/{business_id}/intercompany/pairs")
def get_intercompany_pairs(business_id: UUID, identity: Identity, db: DB) -> dict[str, Any]:
    authorize(db, identity, business_id, _ALL_ROLES)
    return {"items": list_intercompany_pairs(db, business_id)}


@router.post("/businesses/{business_id}/intercompany/mirror")
def post_intercompany_mirror(
    business_id: UUID,
    payload: IntercompanyMirrorIn,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, _APPROVE_ROLES)
    mirror = build_intercompany_mirror_entries(
        entity_a_name=payload.entity_a_name,
        entity_b_name=payload.entity_b_name,
        amount=payload.amount,
        currency=payload.currency,
        fx_rate_to_b=payload.fx_rate_to_b,
        description=payload.description,
        posting_date=payload.posting_date,
    )
    if payload.counterparty_business_id:
        # Membership of both businesses is checked before anything else is reported.
        verify_dual_membership(db, identity.user.id, business_id, payload.counterparty_business_id)
        if payload.source_journal_id is None:
            raise DomainError(
                "ERR_VALIDATION",
                "Name the journal in this business that the pair records.",
                422,
            )
        pair = record_intercompany_pair(
            db,
            user_id=identity.user.id,
            business_id=business_id,
            counterparty_business_id=payload.counterparty_business_id,
            source_journal_id=payload.source_journal_id,
            reference=payload.reference.strip() or str(payload.source_journal_id),
            accounting_date=payload.posting_date or date.today(),
            amount=payload.amount,
            currency=payload.currency,
        )
        db.commit()
        mirror["pair"] = pair
    return mirror


@router.post("/businesses/{business_id}/fraud-sentinel/evaluate")
def post_fraud_evaluate(
    business_id: UUID,
    payload: FraudCheckIn,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, _WRITE_ROLES)
    ev = evaluate_vendor_fraud_risk(
        vendor_name=payload.vendor_name,
        invoice_text=payload.invoice_text,
        invoice_amount=payload.invoice_amount,
        historical_avg_amount=payload.historical_avg_amount,
        known_bank_hash=payload.known_bank_hash,
        sender_domain=payload.sender_domain,
        vendor_domain=payload.vendor_domain,
        tax_id=payload.tax_id,
        country_code=payload.country_code,
    )
    logged = log_fraud_sentinel_event(db, business_id, evaluation=ev)
    db.commit()
    return logged


@router.post("/businesses/{business_id}/fraud-sentinel/validate-tax-id")
def post_validate_tax_id(
    business_id: UUID,
    payload: TaxIdValidateIn,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, _ALL_ROLES)
    return validate_tax_id(
        payload.tax_id,
        country_code=payload.country_code,
        check_eu_vies_online=payload.check_eu_vies_online,
    )


@router.post("/businesses/{business_id}/notifications/vapid/generate")
def post_generate_vapid(business_id: UUID, identity: Identity, db: DB) -> dict[str, Any]:
    authorize(db, identity, business_id, {"owner"})
    keys = generate_local_vapid_keypair()
    sample = build_vapid_alert_payload(
        title="LedgerPilot Owner Alert Test",
        body="Local Web Push VAPID keys generated and verified.",
        risk_score=85,
        vapid_private_key_b64=keys["private_key"],
        vapid_public_key_b64=keys["public_key"],
    )
    return {
        "algorithm": keys["algorithm"],
        "public_key": keys["public_key"],
        "sample_alert_ready": True,
        "sample_notification": sample["notification"],
    }


@router.post("/businesses/{business_id}/notifications/push-subscriptions")
def post_push_subscription(
    business_id: UUID,
    payload: PushSubscribeIn,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, _ALL_ROLES)
    res = register_push_subscription(
        db,
        business_id=business_id,
        user_id=identity.user.id,
        endpoint=payload.endpoint,
        p256dh=payload.p256dh,
        auth_secret=payload.auth_secret,
    )
    db.commit()
    return res


@router.post("/businesses/{business_id}/fixed-assets/capex-scan")
def post_capex_scan(
    business_id: UUID,
    payload: CapexScanIn,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, _ALL_ROLES)
    flagged = scan_capitalization_candidates(payload.expense_lines, threshold=payload.threshold)
    return {"flagged_count": len(flagged), "items": flagged}


@router.post("/businesses/{business_id}/fixed-assets/macrs-schedule")
def post_macrs_schedule(
    business_id: UUID,
    payload: MacrsScheduleIn,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, _ALL_ROLES)
    return compute_dual_depreciation_schedule(
        asset_name=payload.asset_name,
        cost=payload.cost,
        salvage_value=payload.salvage_value,
        gaap_useful_life_years=payload.gaap_useful_life_years,
        macrs_recovery_period=payload.macrs_recovery_period,
        section_179_amount=payload.section_179_amount,
        convention=payload.convention,
    )


@router.post("/businesses/{business_id}/inventory/landed-cost/prorate")
def post_prorate_landed_cost(
    business_id: UUID,
    payload: LandedCostIn,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, _WRITE_ROLES)
    res = prorate_landed_cost(
        total_landed_cost=payload.total_landed_cost,
        allocation_basis=payload.allocation_basis,
        sku_lines=payload.sku_lines,
    )
    if payload.save:
        reference = payload.bill_reference.strip()
        if not reference:
            raise DomainError("ERR_VALIDATION", "Give the supplier bill this cost belongs to.", 422)
        res = save_landed_cost_allocation(
            db,
            business_id,
            result=res,
            bill_reference=reference,
            created_by=identity.user.id,
            cost_kind=payload.cost_kind,
            currency=get_business(db, business_id).currency,
        )
        db.commit()
    return res


@router.post(
    "/businesses/{business_id}/exports/workpapers.xlsx",
    response_class=Response,
    responses={
        200: {
            "content": {
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": {
                    "schema": {"type": "string", "format": "binary"}
                }
            }
        }
    },
)
def post_export_workpapers(
    business_id: UUID,
    payload: WorkpapersRequestIn,
    identity: Identity,
    db: DB,
) -> Response:
    authorize(db, identity, business_id, _ALL_ROLES)
    xlsx_bytes = build_workpapers_xlsx(
        business_name=payload.business_name,
        period_start=payload.period_start,
        period_end=payload.period_end,
        sheet_data=payload.sheet_data,
    )
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="workpapers.xlsx"'},
    )
