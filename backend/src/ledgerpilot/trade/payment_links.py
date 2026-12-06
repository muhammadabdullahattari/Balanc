"""Tier 2 Sprint 7: Unified Invoice Payment Links (Stripe + Pakistan Safepay & PayFast).

Supports:
- Stripe Checkout Sessions (USD / AED / GBP / EUR / global currencies)
- Safepay Pakistan (PKR — Raast P2M, Visa/Mastercard, JazzCash, Easypaisa)
- PayFast Pakistan (PKR — Raast P2M, GoPayFast, Mobile Wallets, Bank Account)
- Sandbox-first ($0) local checkout preview & settlement simulator
- Signed live webhooks with idempotent auto-reconciliation into app.payments + app.allocations
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from ledgerpilot.audit.service import record
from ledgerpilot.config import Settings
from ledgerpilot.database import set_context
from ledgerpilot.identity.dependencies import Principal
from ledgerpilot.identity.models import AuthSession, User
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.schemas import Schema
from ledgerpilot.tenancy.service import authorize, business_today, get_business
from ledgerpilot.trade import repository as trade_repo
from ledgerpilot.trade import service as trade_service
from ledgerpilot.trade.schemas import AllocationCreate, PaymentCreate

PaymentProvider = Literal["stripe", "safepay", "payfast"]


class PaymentLinkCreateInput(Schema):
    provider: PaymentProvider = "stripe"
    deposit_bank_account_id: UUID
    fee_account_id: UUID | None = None
    expires_in_days: int = Field(default=14, ge=1, le=90)
    custom_amount: str | None = Field(default=None, max_length=32)


class PaymentLinkSimulateInput(Schema):
    gateway_fee: str = Field(default="0.00", max_length=32)
    payer_reference: str = Field(default="", max_length=120)


def _q2(raw: Any) -> Decimal:
    try:
        return Decimal(str(raw).strip().replace(",", "")).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        raise DomainError("ERR_VALIDATION", f"Invalid decimal amount: {raw}", 422) from None


def _coerce_date(raw: Any, fallback: date) -> date:
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    if isinstance(raw, str) and raw:
        try:
            return date.fromisoformat(raw[:10])
        except ValueError:
            return fallback
    return fallback


def _invoice_open_balance(db: Session, bid: UUID, doc_id: UUID, as_of: date) -> Decimal:
    """Compute the true allocatable open balance (allocations, credit notes, advances, refunds)."""
    snaps = trade_repo.due_snapshots(db, bid, [as_of, date.max], [doc_id])
    as_of_bal = snaps[as_of].get(doc_id, Decimal("0"))
    closing_bal = snaps[date.max].get(doc_id, Decimal("0"))
    return min(as_of_bal, closing_bal).quantize(Decimal("0.01"))


def _frontend_base(settings: Settings) -> str:
    origins = [o.strip().rstrip("/") for o in settings.frontend_origins.split(",") if o.strip()]
    return origins[0] if origins else "https://balanc-amber.vercel.app"


def gateway_capabilities(settings: Settings) -> list[dict[str, Any]]:
    stripe_live = bool(settings.stripe_secret_key and settings.app_env != "test")
    safepay_live = bool(
        settings.safepay_api_key and settings.safepay_secret_key and settings.app_env != "test"
    )
    payfast_live = bool(
        settings.payfast_merchant_id and settings.payfast_secured_key and settings.app_env != "test"
    )
    return [
        {
            "provider": "stripe",
            "label": "Stripe Payment Links",
            "currencies": ["USD", "AED", "GBP", "EUR", "SAR"],
            "rails": ["Cards", "Apple Pay", "Google Pay", "SEPA / ACH"],
            "mode": "live" if stripe_live else "sandbox",
            "webhook_path": f"{settings.api_v1_prefix}/billing/stripe/webhook",
        },
        {
            "provider": "safepay",
            "label": "Safepay Pakistan",
            "currencies": ["PKR", "USD"],
            "rails": ["Raast P2M", "Visa / Mastercard", "JazzCash", "Easypaisa"],
            "mode": "live" if safepay_live else "sandbox",
            "webhook_path": f"{settings.api_v1_prefix}/webhooks/payments/safepay",
        },
        {
            "provider": "payfast",
            "label": "PayFast Pakistan",
            "currencies": ["PKR"],
            "rails": ["Raast P2M", "GoPayFast", "JazzCash / Easypaisa", "Bank Transfer"],
            "mode": "live" if payfast_live else "sandbox",
            "webhook_path": f"{settings.api_v1_prefix}/webhooks/payments/payfast",
        },
    ]


def _serialize_link(row: Any) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "document_id": str(row["document_id"]),
        "invoice_number": str(row.get("invoice_number") or ""),
        "customer_name": str(row.get("customer_name") or ""),
        "provider": str(row["provider"]),
        "mode": str(row["mode"]),
        "currency": str(row["currency"]),
        "amount": f"{Decimal(str(row['amount'])).quantize(Decimal('0.01')):.2f}",
        "deposit_bank_account_id": str(row["deposit_bank_account_id"]),
        "fee_account_id": str(row["fee_account_id"]) if row.get("fee_account_id") else None,
        "provider_reference": str(row["provider_reference"]),
        "checkout_url": str(row["checkout_url"]),
        "public_token": str(row["public_token"]),
        "status": str(row["status"]),
        "payment_id": str(row["payment_id"]) if row.get("payment_id") else None,
        "paid_amount": (
            f"{Decimal(str(row['paid_amount'])).quantize(Decimal('0.01')):.2f}"
            if row.get("paid_amount") is not None
            else None
        ),
        "gateway_fee": f"{Decimal(str(row.get('gateway_fee') or 0)).quantize(Decimal('0.01')):.2f}",
        "expires_at": row["expires_at"].isoformat() if row.get("expires_at") else None,
        "paid_at": row["paid_at"].isoformat() if row.get("paid_at") else None,
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
    }


def _create_stripe_checkout_session(
    settings: Settings,
    *,
    business_id: UUID,
    link_id: UUID,
    invoice_number: str,
    currency: str,
    amount: Decimal,
    public_token: str,
) -> tuple[str, str, str]:
    """Create a live Stripe Checkout Session (or deterministic sandbox checkout URL)."""
    base_url = _frontend_base(settings)
    fallback_url = f"{base_url}/pay/{public_token}"
    if not settings.stripe_secret_key or settings.app_env == "test":
        return f"cs_sim_{uuid4().hex[:20]}", fallback_url, "sandbox"

    key = settings.stripe_secret_key.get_secret_value().strip()
    minor_units = int((amount * Decimal("100")).quantize(Decimal("1")))
    form_data = urllib.parse.urlencode(
        {
            "mode": "payment",
            "success_url": f"{base_url}/pay/{public_token}?paid=1",
            "cancel_url": f"{base_url}/pay/{public_token}?cancelled=1",
            "line_items[0][quantity]": "1",
            "line_items[0][price_data][currency]": currency.lower(),
            "line_items[0][price_data][unit_amount]": str(minor_units),
            "line_items[0][price_data][product_data][name]": f"Invoice #{invoice_number}",
            "metadata[ledgerpilot_kind]": "invoice_payment_link",
            "metadata[business_id]": str(business_id),
            "metadata[payment_link_id]": str(link_id),
            "metadata[invoice_number]": invoice_number,
        }
    ).encode("utf-8")
    auth_b64 = base64.b64encode(f"{key}:".encode()).decode("ascii")
    req = urllib.request.Request(
        "https://api.stripe.com/v1/checkout/sessions",
        data=form_data,
        headers={
            "Authorization": f"Basic {auth_b64}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        ref = str(data.get("id") or f"cs_live_{uuid4().hex[:16]}")
        url = str(data.get("url") or fallback_url)
        return ref, url, "live"
    except Exception:
        return f"cs_sim_{uuid4().hex[:20]}", fallback_url, "sandbox"


def _create_safepay_session(
    settings: Settings,
    *,
    invoice_number: str,
    currency: str,
    amount: Decimal,
    public_token: str,
) -> tuple[str, str, str]:
    """Create a Safepay Pakistan Order v1 tracker (Raast P2M, Cards, Wallets) or sandbox link."""
    base_url = _frontend_base(settings)
    fallback_url = f"{base_url}/pay/{public_token}"
    if not (settings.safepay_api_key and settings.safepay_secret_key) or settings.app_env == "test":
        return f"track_sim_{uuid4().hex[:18]}", fallback_url, "sandbox"

    api_host = (
        "https://api.getsafepay.com"
        if settings.safepay_environment == "production"
        else "https://sandbox.api.getsafepay.com"
    )
    checkout_host = (
        "https://getsafepay.com/checkout/pay"
        if settings.safepay_environment == "production"
        else "https://sandbox.api.getsafepay.com/checkout/pay"
    )
    body = json.dumps(
        {
            "client": settings.safepay_api_key.get_secret_value().strip(),
            "amount": float(amount),
            "currency": currency.upper(),
            "environment": settings.safepay_environment,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{api_host}/order/v1/init",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        tracker = str(((data.get("data") or {}).get("token")) or f"track_{uuid4().hex[:16]}")
        params = urllib.parse.urlencode(
            {
                "env": settings.safepay_environment,
                "beacon": tracker,
                "order_id": invoice_number,
                "redirect_url": f"{base_url}/pay/{public_token}?paid=1",
                "cancel_url": f"{base_url}/pay/{public_token}?cancelled=1",
            }
        )
        return tracker, f"{checkout_host}?{params}", "live"
    except Exception:
        return f"track_sim_{uuid4().hex[:18]}", fallback_url, "sandbox"


def _create_payfast_session(
    settings: Settings,
    *,
    invoice_number: str,
    currency: str,
    amount: Decimal,
    public_token: str,
) -> tuple[str, str, str]:
    """Create a PayFast Pakistan Basket reference (Raast P2M / GoPayFast) or sandbox link."""
    base_url = _frontend_base(settings)
    fallback_url = f"{base_url}/pay/{public_token}"
    basket_id = f"PF-{invoice_number[:20]}-{uuid4().hex[:8]}".replace(" ", "")
    if (
        not (settings.payfast_merchant_id and settings.payfast_secured_key)
        or settings.app_env == "test"
    ):
        return basket_id, fallback_url, "sandbox"

    ipg_host = (
        "https://ipg1.apps.net.pk/Ecommerce/api/Transaction/PostTransaction"
        if settings.payfast_environment == "production"
        else "https://ipguat.apps.net.pk/Ecommerce/api/Transaction/PostTransaction"
    )
    params = urllib.parse.urlencode(
        {
            "MERCHANT_ID": settings.payfast_merchant_id.strip(),
            "BASKET_ID": basket_id,
            "TXNAMT": f"{amount:.2f}",
            "CURRENCY_CODE": currency.upper(),
            "SUCCESS_URL": f"{base_url}/pay/{public_token}?paid=1",
            "FAILURE_URL": f"{base_url}/pay/{public_token}?cancelled=1",
        }
    )
    return basket_id, f"{ipg_host}?{params}", "live"


def list_payment_links(
    db: Session,
    settings: Settings,
    bid: UUID,
    *,
    document_id: UUID | None = None,
) -> dict[str, Any]:
    params: dict[str, Any] = {"bid": bid}
    doc_filter = ""
    if document_id is not None:
        doc_filter = "AND l.document_id = :did"
        params["did"] = document_id
    rows = (
        db.execute(
            text(
                f"""
                SELECT l.*, d.number AS invoice_number, p.name AS customer_name
                FROM app.invoice_payment_links l
                LEFT JOIN app.trade_documents d
                  ON d.business_id = l.business_id AND d.id = l.document_id
                LEFT JOIN app.parties p
                  ON p.business_id = l.business_id AND p.id = d.party_id
                WHERE l.business_id = :bid {doc_filter}
                ORDER BY l.created_at DESC
                LIMIT 100
                """
            ),
            params,
        )
        .mappings()
        .all()
    )
    return {
        "gateways": gateway_capabilities(settings),
        "items": [_serialize_link(r) for r in rows],
    }


def create_invoice_payment_link(
    db: Session,
    settings: Settings,
    who: Principal,
    bid: UUID,
    document_id: UUID,
    data: PaymentLinkCreateInput,
) -> dict[str, Any]:
    authorize(db, who, bid, {"owner", "accountant", "bookkeeper"})
    business = get_business(db, bid)

    doc = (
        db.execute(
            text(
                """
                SELECT d.id, d.kind, d.number, d.party_id, d.accounting_date, d.total,
                       d.document_currency, d.foreign_total, d.fx_rate, p.name AS customer_name
                FROM app.trade_documents d
                LEFT JOIN app.parties p
                  ON p.business_id = d.business_id AND p.id = d.party_id
                WHERE d.business_id = :bid AND d.id = :did
                """
            ),
            {"bid": bid, "did": document_id},
        )
        .mappings()
        .one_or_none()
    )
    if doc is None or str(doc["kind"]) != "invoice":
        raise DomainError("ERR_NOT_FOUND", "Issued sales invoice not found.", 404)

    # Validate bank account belongs to this workspace
    bank_acc = db.execute(
        text(
            """
            SELECT id FROM app.accounts
            WHERE business_id = :bid AND id = :aid
              AND kind = 'asset' AND control IS NULL AND active = true
            """
        ),
        {"bid": bid, "aid": data.deposit_bank_account_id},
    ).scalar_one_or_none()
    if bank_acc is None:
        raise DomainError(
            "ERR_VALIDATION", "Choose an active cash or bank asset account for deposits.", 422
        )

    balance_date = max(
        business_today(business),
        _coerce_date(doc.get("accounting_date"), business_today(business)),
    )
    outstanding_base = _invoice_open_balance(db, bid, document_id, balance_date)
    if outstanding_base <= Decimal("0.00"):
        raise DomainError("ERR_CONFLICT", "This invoice is already fully paid.", 409)

    doc_ccy = str(doc["document_currency"] or business.currency).upper()
    fx_rate = Decimal(str(doc["fx_rate"] or "1"))
    max_link_amount = (
        (outstanding_base / fx_rate).quantize(Decimal("0.01"))
        if doc["foreign_total"] is not None and fx_rate > 0 and doc_ccy != business.currency
        else outstanding_base
    )
    if data.custom_amount:
        link_amount = _q2(data.custom_amount)
        if link_amount > max_link_amount:
            raise DomainError(
                "ERR_VALIDATION",
                (
                    "Payment link amount cannot exceed the open balance "
                    f"({doc_ccy} {max_link_amount:.2f})."
                ),
                422,
            )
    else:
        link_amount = max_link_amount

    if link_amount <= Decimal("0.00"):
        raise DomainError("ERR_VALIDATION", "Payment link amount must be positive.", 422)

    link_id = uuid4()
    public_token = secrets.token_urlsafe(24)
    if data.provider == "stripe":
        provider_ref, checkout_url, mode = _create_stripe_checkout_session(
            settings,
            business_id=bid,
            link_id=link_id,
            invoice_number=str(doc["number"]),
            currency=doc_ccy,
            amount=link_amount,
            public_token=public_token,
        )
    elif data.provider == "safepay":
        provider_ref, checkout_url, mode = _create_safepay_session(
            settings,
            invoice_number=str(doc["number"]),
            currency=doc_ccy,
            amount=link_amount,
            public_token=public_token,
        )
    else:
        provider_ref, checkout_url, mode = _create_payfast_session(
            settings,
            invoice_number=str(doc["number"]),
            currency=doc_ccy,
            amount=link_amount,
            public_token=public_token,
        )

    expires_at = datetime.now(UTC) + timedelta(days=data.expires_in_days)
    row = (
        db.execute(
            text(
                """
                INSERT INTO app.invoice_payment_links (
                    id, business_id, document_id, provider, mode, currency, amount,
                    deposit_bank_account_id, fee_account_id, provider_reference,
                    checkout_url, public_token, status, expires_at, created_by
                ) VALUES (
                    :id, :bid, :did, :prov, :mode, :ccy, :amt,
                    :bank, :fee, :pref,
                    :url, :tok, 'active', :exp, :uid
                )
                RETURNING *
                """
            ),
            {
                "id": link_id,
                "bid": bid,
                "did": document_id,
                "prov": data.provider,
                "mode": mode,
                "ccy": doc_ccy,
                "amt": link_amount,
                "bank": data.deposit_bank_account_id,
                "fee": data.fee_account_id,
                "pref": provider_ref,
                "url": checkout_url,
                "tok": public_token,
                "exp": expires_at,
                "uid": who.user.id,
            },
        )
        .mappings()
        .one()
    )
    record(db, who.user.id, "payment_link.created", bid, link_id)
    out = dict(row)
    out["invoice_number"] = str(doc["number"])
    out["customer_name"] = str(doc["customer_name"] or "")
    return _serialize_link(out)


def cancel_payment_link(
    db: Session,
    who: Principal,
    bid: UUID,
    link_id: UUID,
) -> dict[str, Any]:
    authorize(db, who, bid, {"owner", "accountant", "bookkeeper"})
    row = (
        db.execute(
            text(
                """
                UPDATE app.invoice_payment_links
                SET status = 'cancelled', updated_at = now()
                WHERE business_id = :bid AND id = :id AND status = 'active'
                RETURNING *
                """
            ),
            {"bid": bid, "id": link_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise DomainError("ERR_CONFLICT", "Only an active payment link can be cancelled.", 409)
    record(db, who.user.id, "payment_link.cancelled", bid, link_id)
    return _serialize_link(row)


def _principal_for_actor(db: Session, actor_id: UUID) -> Principal:
    user = db.get(User, actor_id)
    if user is None:
        raise DomainError("ERR_NOT_FOUND", "Workspace actor not found.", 404)
    sess = AuthSession(
        id=uuid4(),
        user_id=user.id,
        csrf_hash="payment-link-webhook",
        password_version=user.password_version,
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
        last_seen_at=datetime.now(UTC),
        mfa=True,
    )
    return Principal(user=user, family=sess)


def settle_payment_link(
    db: Session,
    who: Principal,
    bid: UUID,
    link_id: UUID,
    *,
    provider_event_id: str,
    event_type: str,
    paid_amount: Decimal | None = None,
    gateway_fee: Decimal = Decimal("0.00"),
    raw_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Idempotently settle a payment link and post balanced Payment + Allocation to the ledger."""
    link = (
        db.execute(
            text(
                """
                SELECT * FROM app.invoice_payment_links
                WHERE business_id = :bid AND id = :id
                FOR UPDATE
                """
            ),
            {"bid": bid, "id": link_id},
        )
        .mappings()
        .one_or_none()
    )
    if link is None:
        raise DomainError("ERR_NOT_FOUND", "Payment link not found.", 404)

    # Idempotency check on provider_event_id
    inserted_evt = db.execute(
        text(
            """
            INSERT INTO app.payment_link_events (
                id, business_id, payment_link_id, provider, provider_event_id,
                event_type, amount, currency, status, payload_json
            ) VALUES (
                :id, :bid, :lid, :prov, :peid,
                :etype, :amt, :ccy, 'received', CAST(:pl AS jsonb)
            )
            ON CONFLICT (provider, provider_event_id) DO NOTHING
            RETURNING id
            """
        ),
        {
            "id": uuid4(),
            "bid": bid,
            "lid": link_id,
            "prov": str(link["provider"]),
            "peid": provider_event_id[:160],
            "etype": event_type[:64],
            "amt": paid_amount if paid_amount is not None else Decimal(str(link["amount"])),
            "ccy": str(link["currency"]),
            "pl": json.dumps(raw_payload or {}),
        },
    ).scalar_one_or_none()

    if str(link["status"]) == "paid" or inserted_evt is None:
        return {
            "idempotent_replay": True,
            "link": _serialize_link(link),
            "payment_id": str(link["payment_id"]) if link.get("payment_id") else None,
        }

    business = get_business(db, bid, lock=True)
    doc = (
        db.execute(
            text(
                """
                SELECT id, party_id, control_account_id, accounting_date, total,
                       document_currency, fx_rate
                FROM app.trade_documents
                WHERE business_id = :bid AND id = :did
                """
            ),
            {"bid": bid, "did": link["document_id"]},
        )
        .mappings()
        .one_or_none()
    )
    if doc is None:
        raise DomainError("ERR_NOT_FOUND", "Linked sales invoice not found.", 404)

    doc_uuid = UUID(str(doc["id"]))
    settlement_date = max(
        business_today(business),
        _coerce_date(doc.get("accounting_date"), business_today(business)),
    )
    outstanding_base = _invoice_open_balance(db, bid, doc_uuid, settlement_date)
    if outstanding_base <= Decimal("0.00"):
        raise DomainError("ERR_CONFLICT", "Linked invoice is already paid.", 409)

    link_ccy = str(link["currency"]).upper()
    settled_amt = (
        paid_amount.quantize(Decimal("0.01"))
        if paid_amount is not None and paid_amount > 0
        else Decimal(str(link["amount"])).quantize(Decimal("0.01"))
    )
    # Clamp allocation amount cleanly to base outstanding when same currency
    if link_ccy == business.currency and settled_amt > outstanding_base:
        settled_amt = outstanding_base

    fee_dec = gateway_fee.quantize(Decimal("0.01")) if gateway_fee > 0 else Decimal("0.00")
    fee_account_id = UUID(str(link["fee_account_id"])) if link.get("fee_account_id") else None
    if fee_dec > 0 and fee_account_id is None:
        fee_dec = Decimal("0.00")

    fx_rate_str = (
        str(Decimal(str(doc["fx_rate"] or "1"))) if link_ccy != business.currency else None
    )
    alloc_base = (
        min(
            outstanding_base,
            (settled_amt * Decimal(fx_rate_str)).quantize(Decimal("0.01")),
        )
        if fx_rate_str is not None
        else settled_amt
    )

    payment_cmd = PaymentCreate(
        idempotency_key=f"paylink-{link_id}",
        expected_version=business.version,
        kind="receipt",
        party_id=UUID(str(doc["party_id"])),
        accounting_date=settlement_date,
        bank_account_id=UUID(str(link["deposit_bank_account_id"])),
        control_account_id=UUID(str(doc["control_account_id"])),
        amount=f"{alloc_base:.2f}",
        fee_amount=f"{fee_dec:.2f}",
        fee_account_id=fee_account_id if fee_dec > 0 else None,
        payment_currency=link_ccy if link_ccy != business.currency else None,
        fx_rate=fx_rate_str,
        allocations=[
            AllocationCreate(
                document_id=doc_uuid,
                amount=f"{alloc_base:.2f}",
            )
        ],
    )
    posted = trade_service.create_payment(db, who, bid, payment_cmd)
    payment_uuid = UUID(str(posted["id"]))

    updated = (
        db.execute(
            text(
                """
                UPDATE app.invoice_payment_links
                SET status = 'paid',
                    payment_id = :pid,
                    paid_amount = :amt,
                    gateway_fee = :fee,
                    paid_at = now(),
                    updated_at = now()
                WHERE business_id = :bid AND id = :id
                RETURNING *
                """
            ),
            {
                "bid": bid,
                "id": link_id,
                "pid": payment_uuid,
                "amt": settled_amt,
                "fee": fee_dec,
            },
        )
        .mappings()
        .one()
    )
    db.execute(
        text("UPDATE app.payment_link_events SET status = 'processed' WHERE id = :id"),
        {"id": inserted_evt},
    )
    record(db, who.user.id, "payment_link.settled", bid, link_id)
    return {
        "idempotent_replay": False,
        "link": _serialize_link(updated),
        "payment_id": str(payment_uuid),
        "journal_id": str(posted.get("journal_id") or ""),
    }


def handle_stripe_checkout_completed(
    db: Session,
    settings: Settings,
    event: dict[str, Any],
) -> dict[str, Any] | None:
    """Reconcile a Stripe checkout.session.completed event for an invoice payment link."""
    data_obj = (event.get("data") or {}).get("object") or {}
    meta = data_obj.get("metadata") or {}
    if meta.get("ledgerpilot_kind") != "invoice_payment_link":
        return None
    session_ref = str(data_obj.get("id") or "")
    resolved = (
        db.execute(
            text("SELECT * FROM app.resolve_payment_link_by_reference('stripe', :ref)"),
            {"ref": session_ref},
        )
        .mappings()
        .first()
    )
    if resolved is None:
        return None
    bid = UUID(str(resolved["business_id"]))
    lid = UUID(str(resolved["link_id"]))
    actor_id = UUID(str(resolved["actor_id"]))
    set_context(db, actor_id, bid)
    who = _principal_for_actor(db, actor_id)
    amt_total = data_obj.get("amount_total")
    paid_dec = (
        (Decimal(int(amt_total)) / Decimal("100")).quantize(Decimal("0.01"))
        if isinstance(amt_total, int) and amt_total > 0
        else None
    )
    return settle_payment_link(
        db,
        who,
        bid,
        lid,
        provider_event_id=str(event.get("id") or f"evt_{session_ref}"),
        event_type="checkout.session.completed",
        paid_amount=paid_dec,
        raw_payload={"stripe_session_id": session_ref},
    )


def verify_safepay_signature(raw_body: bytes, header_sig: str | None, settings: Settings) -> None:
    secret = (
        settings.safepay_webhook_secret.get_secret_value().strip()
        if settings.safepay_webhook_secret
        else ""
    )
    if not secret or not header_sig:
        raise DomainError("ERR_AUTH", "Invalid Safepay webhook signature.", 401)
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected.lower(), header_sig.strip().lower()):
        raise DomainError("ERR_AUTH", "Invalid Safepay webhook signature.", 401)


def verify_payfast_validation_hash(
    *,
    basket_id: str,
    err_code: str,
    validation_hash: str,
    settings: Settings,
) -> None:
    merchant_id = settings.payfast_merchant_id.strip()
    secured_key = (
        settings.payfast_secured_key.get_secret_value().strip()
        if settings.payfast_secured_key
        else ""
    )
    if not merchant_id or not secured_key or not validation_hash:
        raise DomainError("ERR_AUTH", "Invalid PayFast Pakistan validation hash.", 401)
    raw = f"{basket_id}|{secured_key}|{merchant_id}|{err_code}"
    expected = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    if not hmac.compare_digest(expected.lower(), validation_hash.strip().lower()):
        raise DomainError("ERR_AUTH", "Invalid PayFast Pakistan validation hash.", 401)
