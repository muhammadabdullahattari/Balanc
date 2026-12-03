"""Tier 2 Sprint 7: Invoice Payment Links API & Safepay/PayFast Webhook Router."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Header, Request
from sqlalchemy import text

from ledgerpilot.config import Settings
from ledgerpilot.database import set_context
from ledgerpilot.identity.dependencies import DB, Identity
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.tenancy.service import authorize
from ledgerpilot.trade import payment_links as svc

router = APIRouter(tags=["payment-links"])


@router.get("/businesses/{business_id}/payment-links")
def list_workspace_payment_links(
    business_id: UUID,
    request: Request,
    identity: Identity,
    db: DB,
    document_id: UUID | None = None,
) -> dict[str, Any]:
    authorize(db, identity, business_id)
    return svc.list_payment_links(
        db, request.app.state.settings, business_id, document_id=document_id
    )


@router.post("/businesses/{business_id}/invoices/{document_id}/payment-link", status_code=201)
def create_invoice_payment_link_endpoint(
    business_id: UUID,
    document_id: UUID,
    data: svc.PaymentLinkCreateInput,
    request: Request,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    return svc.create_invoice_payment_link(
        db, request.app.state.settings, identity, business_id, document_id, data
    )


@router.post("/businesses/{business_id}/payment-links/{link_id}/simulate-settle")
def simulate_payment_link_settlement(
    business_id: UUID,
    link_id: UUID,
    data: svc.PaymentLinkSimulateInput,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    """$0 Sandbox Simulator settling a payment link via the real AR posting service."""
    authorize(db, identity, business_id, posting=True)
    fee = svc._q2(data.gateway_fee or "0.00")
    return svc.settle_payment_link(
        db,
        identity,
        business_id,
        link_id,
        provider_event_id=f"sim-{link_id}-{uuid4().hex[:8]}",
        event_type="sandbox.payment_succeeded",
        gateway_fee=fee,
        raw_payload={"payer_reference": data.payer_reference.strip(), "simulated": True},
    )


@router.post("/businesses/{business_id}/payment-links/{link_id}/cancel")
def cancel_payment_link_endpoint(
    business_id: UUID,
    link_id: UUID,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    return svc.cancel_payment_link(db, identity, business_id, link_id)


@router.get("/public/pay-links/{public_token}")
def get_public_payment_link_preview(
    public_token: str,
    db: DB,
) -> dict[str, Any]:
    """Safe customer-facing checkout preview (no sensitive ledger or tenant details)."""
    row = (
        db.execute(
            text("SELECT * FROM app.resolve_public_payment_link(:tok)"),
            {"tok": public_token.strip()[:64]},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise DomainError("ERR_NOT_FOUND", "Payment link not found or expired.", 404)
    rails_map = {
        "stripe": ["Credit / Debit Card", "Apple Pay", "Google Pay"],
        "safepay": ["Raast P2M", "Visa / Mastercard", "JazzCash", "Easypaisa"],
        "payfast": ["Raast P2M", "GoPayFast", "JazzCash / Easypaisa", "Bank Account"],
    }
    prov = str(row["provider"])
    return {
        "business_name": str(row["business_name"]),
        "invoice_number": str(row["invoice_number"]),
        "provider": prov,
        "mode": str(row["mode"]),
        "currency": str(row["currency"]),
        "amount": f"{Decimal(str(row['amount'])).quantize(Decimal('0.01')):.2f}",
        "status": str(row["status"]),
        "supported_rails": rails_map.get(prov, ["Online Payment"]),
        "expires_at": row["expires_at"].isoformat() if row["expires_at"] else None,
        "paid_at": row["paid_at"].isoformat() if row["paid_at"] else None,
    }


@router.post("/webhooks/payments/safepay", status_code=200)
async def safepay_payment_webhook(
    request: Request,
    db: DB,
    x_sfpy_signature: str | None = Header(default=None),
) -> dict[str, Any]:
    """HMAC-SHA256 verified Safepay Pakistan (Raast/Cards/Wallets) settlement webhook."""
    settings: Settings = request.app.state.settings
    raw_body = await request.body()
    svc.verify_safepay_signature(raw_body, x_sfpy_signature, settings)
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except ValueError as exc:
        raise DomainError("ERR_VALIDATION", "Invalid Safepay JSON payload.", 422) from exc

    data = payload.get("data") or payload
    notif = data.get("notification") if isinstance(data, dict) else None
    source = notif if isinstance(notif, dict) else (data if isinstance(data, dict) else {})
    tracker = str(source.get("tracker") or source.get("token") or "")
    state = str(source.get("state") or payload.get("type") or "").upper()
    if state not in {"TRACKER_ENDED", "PAYMENT.SUCCEEDED", "PAID", "COMPLETE"}:
        return {"received": True, "ignored": True, "state": state}

    resolved = (
        db.execute(
            text("SELECT * FROM app.resolve_payment_link_by_reference('safepay', :ref)"),
            {"ref": tracker},
        )
        .mappings()
        .first()
    )
    if resolved is None:
        raise DomainError("ERR_NOT_FOUND", "Safepay payment link not found.", 404)
    bid = UUID(str(resolved["business_id"]))
    lid = UUID(str(resolved["link_id"]))
    actor_id = UUID(str(resolved["actor_id"]))
    set_context(db, actor_id, bid)
    who = svc._principal_for_actor(db, actor_id)

    amt_raw = source.get("net") or source.get("amount")
    paid_dec = svc._q2(amt_raw) if amt_raw is not None else None
    fee_raw = source.get("fee")
    fee_dec = svc._q2(fee_raw) if fee_raw is not None else Decimal("0.00")
    res = svc.settle_payment_link(
        db,
        who,
        bid,
        lid,
        provider_event_id=str(source.get("reference") or f"sfpy-{tracker}"),
        event_type="safepay.settled",
        paid_amount=paid_dec,
        gateway_fee=fee_dec,
        raw_payload={"tracker": tracker, "state": state},
    )
    return {"received": True, **res}


@router.post("/webhooks/payments/payfast", status_code=200)
async def payfast_payment_webhook(
    request: Request,
    db: DB,
) -> dict[str, Any]:
    """SHA-256 validation_hash verified PayFast Pakistan (Raast/GoPayFast) IPN callback."""
    settings: Settings = request.app.state.settings
    raw_body = await request.body()
    content_type = request.headers.get("content-type", "")
    if "application/json" in content_type:
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except ValueError as exc:
            raise DomainError("ERR_VALIDATION", "Invalid PayFast JSON payload.", 422) from exc
    else:
        from urllib.parse import parse_qs

        parsed = parse_qs(raw_body.decode("utf-8"))
        payload = {k: (v[0] if v else "") for k, v in parsed.items()}

    basket_id = str(payload.get("basket_id") or payload.get("BASKET_ID") or "")
    err_code = str(payload.get("err_code") or payload.get("ERR_CODE") or "")
    val_hash = str(payload.get("validation_hash") or payload.get("VALIDATION_HASH") or "")
    svc.verify_payfast_validation_hash(
        basket_id=basket_id,
        err_code=err_code,
        validation_hash=val_hash,
        settings=settings,
    )
    if err_code not in {"000", "00"}:
        return {"received": True, "ignored": True, "err_code": err_code}

    resolved = (
        db.execute(
            text("SELECT * FROM app.resolve_payment_link_by_reference('payfast', :ref)"),
            {"ref": basket_id},
        )
        .mappings()
        .first()
    )
    if resolved is None:
        raise DomainError("ERR_NOT_FOUND", "PayFast payment link not found.", 404)
    bid = UUID(str(resolved["business_id"]))
    lid = UUID(str(resolved["link_id"]))
    actor_id = UUID(str(resolved["actor_id"]))
    set_context(db, actor_id, bid)
    who = svc._principal_for_actor(db, actor_id)

    tx_id = str(payload.get("transaction_id") or payload.get("TRANSACTION_ID") or basket_id)
    # PayFast's validation hash does not cover the transaction amount, so it is not
    # trusted: settle the link's own amount, which PayFast charged for this basket.
    res = svc.settle_payment_link(
        db,
        who,
        bid,
        lid,
        provider_event_id=f"pf-{tx_id}",
        event_type="payfast.ipn_settled",
        paid_amount=None,
        raw_payload={"basket_id": basket_id, "transaction_id": tx_id},
    )
    return {"received": True, **res}
