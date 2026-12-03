"""Tier 2 Sprint 8: Real Shopify, WooCommerce & Daraz HMAC Webhooks + Sandbox Simulator.

Verifies real platform signatures (X-Shopify-Hmac-Sha256, X-WC-Webhook-Signature,
X-Daraz-Signature), resolves tenant context via narrow SECURITY DEFINER lookup,
deduplicates events, and creates DocumentCreate-compliant drafts in /drafts.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Header, Request
from pydantic import Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from ledgerpilot.audit.service import record
from ledgerpilot.config import Settings
from ledgerpilot.database import set_context
from ledgerpilot.identity.dependencies import DB, Identity
from ledgerpilot.public_api.router import _cipher
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.schemas import Schema
from ledgerpilot.tenancy.service import authorize, business_today, get_business
from ledgerpilot.workspace.p3_automation import _insert_document_create_draft

EcommerceProvider = Literal["shopify", "woocommerce", "daraz"]

router = APIRouter(tags=["ecommerce-webhooks"])


class EcommerceWebhookConnectionCreate(Schema):
    provider: EcommerceProvider
    store_name: str = Field(min_length=2, max_length=160)
    store_domain: str = Field(default="", max_length=240)
    custom_secret: str = Field(default="", max_length=160)


class EcommerceWebhookConnectionUpdate(Schema):
    store_name: str | None = Field(default=None, min_length=2, max_length=160)
    store_domain: str | None = Field(default=None, max_length=240)
    active: bool | None = None


class EcommerceWebhookSimulateInput(Schema):
    topic: str = Field(default="orders/paid", max_length=64)
    order_number: str = Field(default="", max_length=80)
    customer_name: str = Field(default="Online Store Customer", max_length=140)
    gross_amount: str = Field(default="12500.00", max_length=32)
    fee_amount: str = Field(default="350.00", max_length=32)
    currency: str = Field(default="", max_length=3)


def _q2(raw: Any, default: str = "0.00") -> Decimal:
    if raw is None or str(raw).strip() == "":
        return Decimal(default)
    try:
        val = Decimal(str(raw).strip().replace(",", ""))
        return abs(val).quantize(Decimal("0.01"))
    except InvalidOperation:
        return Decimal(default)


def compute_provider_signature(provider: EcommerceProvider, secret: str, raw_body: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).digest()
    if provider in {"shopify", "woocommerce"}:
        return base64.b64encode(digest).decode("ascii")
    return digest.hex()


def verify_provider_signature(
    provider: EcommerceProvider,
    secret: str,
    raw_body: bytes,
    provided_signature: str | None,
) -> None:
    if not secret or not provided_signature:
        raise DomainError("ERR_AUTH", f"Missing or invalid {provider} webhook signature.", 401)
    expected = compute_provider_signature(provider, secret, raw_body)
    if not hmac.compare_digest(expected, provided_signature.strip()):
        raise DomainError("ERR_AUTH", f"Invalid {provider} webhook signature.", 401)


def normalize_storefront_event(
    provider: EcommerceProvider,
    topic: str,
    payload: dict[str, Any],
    fallback_currency: str,
    fallback_date: date | None = None,
) -> dict[str, Any]:
    """Normalize Shopify, WooCommerce, or Daraz webhook JSON into exact order/fee fields.

    fallback_date is used when the event carries no date: pass the business's own date.
    """
    if provider == "shopify":
        ext_id = str(payload.get("id") or payload.get("order_id") or uuid4().hex[:14])
        order_num = str(
            payload.get("name") or payload.get("order_number") or f"SHP-{ext_id[-6:]}"
        ).lstrip("#")
        gross = _q2(payload.get("total_price") or payload.get("current_total_price") or "0.00")
        fee = _q2(payload.get("processing_fee") or "0.00")
        ccy = str(payload.get("currency") or fallback_currency).upper()[:3]
        cust = payload.get("customer") or {}
        customer_name = f"{cust.get('first_name', '')} {cust.get('last_name', '')}".strip() or str(
            payload.get("email") or "Shopify Customer"
        )
        raw_dt = str(payload.get("created_at") or "")[:10]
    elif provider == "woocommerce":
        ext_id = str(payload.get("id") or payload.get("order_key") or uuid4().hex[:14])
        order_num = str(payload.get("number") or f"WC-{ext_id[-6:]}")
        gross = _q2(payload.get("total") or "0.00")
        fee = _q2(payload.get("payment_fee") or "0.00")
        ccy = str(payload.get("currency") or fallback_currency).upper()[:3]
        billing = payload.get("billing") or {}
        customer_name = (
            f"{billing.get('first_name', '')} {billing.get('last_name', '')}".strip()
            or str(billing.get("company") or billing.get("email") or "WooCommerce Customer")
        )
        raw_dt = str(payload.get("date_created") or "")[:10]
    else:
        raw_data = payload.get("data")
        data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else payload
        ext_id = str(data.get("trade_order_id") or data.get("order_id") or uuid4().hex[:14])
        order_num = str(data.get("order_number") or f"DRZ-{ext_id[-6:]}")
        gross = _q2(
            data.get("price") or data.get("gross_amount") or data.get("total_amount") or "0.00"
        )
        fee = _q2(data.get("commission_fee") or data.get("fee_amount") or "0.00")
        ccy = str(data.get("currency") or fallback_currency).upper()[:3]
        customer_name = str(data.get("buyer_name") or data.get("customer_name") or "Daraz Buyer")
        raw_dt = str(data.get("created_at") or "")[:10]

    when_missing = fallback_date or date.today()
    try:
        acc_dt = date.fromisoformat(raw_dt) if len(raw_dt) == 10 else when_missing
    except ValueError:
        acc_dt = when_missing

    net = max(Decimal("0.00"), (gross - fee).quantize(Decimal("0.01")))
    is_refund = "refund" in topic.lower()
    return {
        "external_event_id": f"{topic}:{ext_id}"[:160],
        "order_number": f"{provider[:3].upper()}-{order_num}"[:80],
        "gross_amount": gross,
        "fee_amount": fee,
        "net_amount": net,
        "currency": ccy if len(ccy) == 3 and ccy.isalpha() else fallback_currency,
        "customer_name": customer_name[:120],
        "accounting_date": acc_dt,
        "draft_kind": "bill" if is_refund else "invoice",
    }


def ingest_storefront_webhook_event(
    db: Session,
    *,
    business_id: UUID,
    connection_id: UUID,
    actor_id: UUID,
    provider: EcommerceProvider,
    topic: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Idempotently record webhook event and prepare a DocumentCreate-compliant draft."""
    business = get_business(db, business_id)
    norm = normalize_storefront_event(
        provider, topic, payload, business.currency, business_today(business)
    )

    existing = (
        db.execute(
            text(
                """
                SELECT id, source_draft_id, status
                FROM app.ecommerce_webhook_events
                WHERE business_id = :bid AND provider = :prov AND external_event_id = :eid
                """
            ),
            {"bid": business_id, "prov": provider, "eid": norm["external_event_id"]},
        )
        .mappings()
        .first()
    )
    if existing is not None:
        return {
            "duplicate": True,
            "event_id": str(existing["id"]),
            "source_draft_id": str(existing["source_draft_id"])
            if existing["source_draft_id"]
            else None,
            "status": str(existing["status"]),
        }

    draft_id: UUID | None = None
    if norm["gross_amount"] > Decimal("0.00"):
        safe_idem = f"ecom-{provider}-{uuid4().hex[:16]}"
        draft_id = _insert_document_create_draft(
            db=db,
            business_id=business_id,
            actor_id=actor_id,
            kind=norm["draft_kind"],
            party_name=norm["customer_name"],
            number=norm["order_number"],
            total_amount=norm["gross_amount"],
            accounting_date=norm["accounting_date"],
            due_date=norm["accounting_date"],
            description=(
                f"{provider.title()} {topic} #{norm['order_number']} "
                f"(gross {norm['currency']} {norm['gross_amount']}, "
                f"fee {norm['fee_amount']}, net {norm['net_amount']})"
            ),
            idempotency_key=safe_idem,
        )

    ev_uuid = uuid4()
    db.execute(
        text(
            """
            INSERT INTO app.ecommerce_webhook_events (
                id, business_id, connection_id, provider, external_event_id, topic,
                order_number, gross_amount, fee_amount, net_amount, currency,
                status, source_draft_id, payload_json
            ) VALUES (
                :id, :bid, :cid, :prov, :eid, :topic,
                :onum, :gross, :fee, :net, :ccy,
                :st, :did, CAST(:pl AS jsonb)
            )
            """
        ),
        {
            "id": ev_uuid,
            "bid": business_id,
            "cid": connection_id,
            "prov": provider,
            "eid": norm["external_event_id"],
            "topic": topic[:64],
            "onum": norm["order_number"],
            "gross": norm["gross_amount"],
            "fee": norm["fee_amount"],
            "net": norm["net_amount"],
            "ccy": norm["currency"],
            "st": "draft_created" if draft_id else "recorded",
            "did": draft_id,
            "pl": json.dumps(payload),
        },
    )
    db.execute(
        text(
            """
            UPDATE app.ecommerce_webhook_connections
            SET last_event_at = now(), updated_at = now()
            WHERE business_id = :bid AND id = :cid
            """
        ),
        {"bid": business_id, "cid": connection_id},
    )
    record(db, actor_id, f"ecommerce.{provider}.webhook_received", business_id, ev_uuid)
    return {
        "duplicate": False,
        "event_id": str(ev_uuid),
        "provider": provider,
        "topic": topic,
        "order_number": norm["order_number"],
        "gross_amount": f"{norm['gross_amount']:.2f}",
        "fee_amount": f"{norm['fee_amount']:.2f}",
        "net_amount": f"{norm['net_amount']:.2f}",
        "currency": norm["currency"],
        "source_draft_id": str(draft_id) if draft_id else None,
        "status": "draft_created" if draft_id else "recorded",
        "human_review_required": True,
    }


@router.post("/webhooks/ecommerce/{provider}/{short_id}", status_code=200)
async def receive_ecommerce_webhook(
    provider: EcommerceProvider,
    short_id: str,
    request: Request,
    db: DB,
    x_shopify_hmac_sha256: str | None = Header(default=None),
    x_shopify_topic: str | None = Header(default=None),
    x_wc_webhook_signature: str | None = Header(default=None),
    x_wc_webhook_topic: str | None = Header(default=None),
    x_daraz_signature: str | None = Header(default=None),
    x_daraz_topic: str | None = Header(default=None),
) -> dict[str, Any]:
    """HMAC-verified inbound Shopify / WooCommerce / Daraz storefront webhook."""
    settings: Settings = request.app.state.settings
    raw_body = await request.body()
    target = (
        db.execute(
            text("SELECT * FROM app.resolve_ecommerce_webhook_target(:prov, :sid)"),
            {"prov": provider, "sid": short_id.strip()[:16]},
        )
        .mappings()
        .first()
    )
    if target is None:
        raise DomainError("ERR_NOT_FOUND", "Storefront webhook connection not found.", 404)

    decrypted_secret = (
        _cipher(settings)
        .decrypt(str(target["webhook_secret_encrypted"]).encode("utf-8"))
        .decode("utf-8")
    )
    sig_header = (
        x_shopify_hmac_sha256
        if provider == "shopify"
        else (x_wc_webhook_signature if provider == "woocommerce" else x_daraz_signature)
    )
    verify_provider_signature(provider, decrypted_secret, raw_body, sig_header)

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except ValueError as exc:
        raise DomainError("ERR_VALIDATION", "Malformed storefront webhook JSON.", 422) from exc

    topic = (
        (x_shopify_topic or "orders/paid")
        if provider == "shopify"
        else (
            (x_wc_webhook_topic or "order.completed")
            if provider == "woocommerce"
            else (x_daraz_topic or "order.delivered")
        )
    )
    bid = UUID(str(target["business_id"]))
    cid = UUID(str(target["connection_id"]))
    actor_id = UUID(str(target["actor_id"]))
    set_context(db, actor_id, bid)
    return ingest_storefront_webhook_event(
        db,
        business_id=bid,
        connection_id=cid,
        actor_id=actor_id,
        provider=provider,
        topic=topic,
        payload=payload if isinstance(payload, dict) else {},
    )


@router.get("/businesses/{business_id}/connectors/ecommerce-webhooks")
def list_ecommerce_webhook_connections(
    business_id: UUID,
    request: Request,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id)
    settings: Settings = request.app.state.settings
    base_url = str(request.base_url).rstrip("/")

    conns = (
        db.execute(
            text(
                """
                SELECT id, provider, short_id, store_name, store_domain,
                       active, last_event_at, created_at
                FROM app.ecommerce_webhook_connections
                WHERE business_id = :bid
                ORDER BY created_at DESC
                LIMIT 50
                """
            ),
            {"bid": business_id},
        )
        .mappings()
        .all()
    )
    events = (
        db.execute(
            text(
                """
                SELECT id, connection_id, provider, external_event_id, topic,
                       order_number, gross_amount, fee_amount, net_amount, currency,
                       status, source_draft_id, received_at
                FROM app.ecommerce_webhook_events
                WHERE business_id = :bid
                ORDER BY received_at DESC
                LIMIT 50
                """
            ),
            {"bid": business_id},
        )
        .mappings()
        .all()
    )
    return {
        "connections": [
            {
                "id": str(c["id"]),
                "provider": str(c["provider"]),
                "short_id": str(c["short_id"]),
                "store_name": str(c["store_name"]),
                "store_domain": str(c["store_domain"] or ""),
                "webhook_url": (
                    f"{base_url}{settings.api_v1_prefix}/webhooks/ecommerce/"
                    f"{c['provider']}/{c['short_id']}"
                ),
                "signature_header": (
                    "X-Shopify-Hmac-Sha256"
                    if c["provider"] == "shopify"
                    else (
                        "X-WC-Webhook-Signature"
                        if c["provider"] == "woocommerce"
                        else "X-Daraz-Signature"
                    )
                ),
                "active": bool(c["active"]),
                "last_event_at": c["last_event_at"].isoformat() if c["last_event_at"] else None,
                "created_at": c["created_at"].isoformat(),
            }
            for c in conns
        ],
        "events": [
            {
                "id": str(e["id"]),
                "connection_id": str(e["connection_id"]),
                "provider": str(e["provider"]),
                "topic": str(e["topic"]),
                "order_number": str(e["order_number"]),
                "gross_amount": f"{Decimal(str(e['gross_amount'])):.2f}",
                "fee_amount": f"{Decimal(str(e['fee_amount'])):.2f}",
                "net_amount": f"{Decimal(str(e['net_amount'])):.2f}",
                "currency": str(e["currency"]),
                "status": str(e["status"]),
                "source_draft_id": str(e["source_draft_id"]) if e["source_draft_id"] else None,
                "received_at": e["received_at"].isoformat(),
            }
            for e in events
        ],
    }


@router.post("/businesses/{business_id}/connectors/ecommerce-webhooks", status_code=201)
def create_ecommerce_webhook_connection(
    business_id: UUID,
    data: EcommerceWebhookConnectionCreate,
    request: Request,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, {"owner", "accountant"})
    settings: Settings = request.app.state.settings
    raw_secret = data.custom_secret.strip() or f"whsec_{secrets.token_urlsafe(24)}"
    enc_secret = _cipher(settings).encrypt(raw_secret.encode("utf-8")).decode("utf-8")
    short_id = secrets.token_hex(6)
    cid = uuid4()
    row = (
        db.execute(
            text(
                """
                INSERT INTO app.ecommerce_webhook_connections (
                    id, business_id, provider, short_id, store_name, store_domain,
                    webhook_secret_encrypted, active, created_by
                ) VALUES (
                    :id, :bid, :prov, :sid, :sname, :sdom, :enc, true, :uid
                )
                RETURNING id, provider, short_id, store_name, store_domain, active, created_at
                """
            ),
            {
                "id": cid,
                "bid": business_id,
                "prov": data.provider,
                "sid": short_id,
                "sname": data.store_name.strip(),
                "sdom": data.store_domain.strip(),
                "enc": enc_secret,
                "uid": identity.user.id,
            },
        )
        .mappings()
        .one()
    )
    record(db, identity.user.id, "ecommerce.webhook_connection_created", business_id, cid)
    base_url = str(request.base_url).rstrip("/")
    return {
        "id": str(row["id"]),
        "provider": str(row["provider"]),
        "short_id": str(row["short_id"]),
        "store_name": str(row["store_name"]),
        "store_domain": str(row["store_domain"] or ""),
        "webhook_url": (
            f"{base_url}{settings.api_v1_prefix}/webhooks/ecommerce/"
            f"{row['provider']}/{row['short_id']}"
        ),
        "signing_secret_once": raw_secret,
        "active": bool(row["active"]),
        "created_at": row["created_at"].isoformat(),
    }


@router.patch("/businesses/{business_id}/connectors/ecommerce-webhooks/{connection_id}")
def update_ecommerce_webhook_connection(
    business_id: UUID,
    connection_id: UUID,
    data: EcommerceWebhookConnectionUpdate,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, {"owner", "accountant"})
    existing = (
        db.execute(
            text(
                """
                SELECT * FROM app.ecommerce_webhook_connections
                WHERE business_id = :bid AND id = :id
                """
            ),
            {"bid": business_id, "id": connection_id},
        )
        .mappings()
        .one_or_none()
    )
    if existing is None:
        raise DomainError("ERR_NOT_FOUND", "Storefront webhook connection not found.", 404)
    row = (
        db.execute(
            text(
                """
                UPDATE app.ecommerce_webhook_connections
                SET store_name = :sname,
                    store_domain = :sdom,
                    active = :act,
                    updated_at = now()
                WHERE business_id = :bid AND id = :id
                RETURNING id, provider, short_id, store_name, store_domain, active, created_at
                """
            ),
            {
                "bid": business_id,
                "id": connection_id,
                "sname": (
                    data.store_name.strip()
                    if data.store_name is not None
                    else str(existing["store_name"])
                ),
                "sdom": (
                    data.store_domain.strip()
                    if data.store_domain is not None
                    else str(existing["store_domain"] or "")
                ),
                "act": data.active if data.active is not None else bool(existing["active"]),
            },
        )
        .mappings()
        .one()
    )
    return {
        "id": str(row["id"]),
        "provider": str(row["provider"]),
        "short_id": str(row["short_id"]),
        "store_name": str(row["store_name"]),
        "store_domain": str(row["store_domain"] or ""),
        "active": bool(row["active"]),
    }


@router.post(
    "/businesses/{business_id}/connectors/ecommerce-webhooks/{connection_id}/simulate",
    status_code=201,
)
def simulate_ecommerce_webhook_order(
    business_id: UUID,
    connection_id: UUID,
    data: EcommerceWebhookSimulateInput,
    request: Request,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    """$0 Sandbox Simulator: signs payload with the real provider HMAC and verifies it."""
    authorize(db, identity, business_id, {"owner", "accountant", "bookkeeper"})
    settings: Settings = request.app.state.settings
    business = get_business(db, business_id)
    conn = (
        db.execute(
            text(
                """
                SELECT id, provider, webhook_secret_encrypted
                FROM app.ecommerce_webhook_connections
                WHERE business_id = :bid AND id = :id AND active = true
                """
            ),
            {"bid": business_id, "id": connection_id},
        )
        .mappings()
        .one_or_none()
    )
    if conn is None:
        raise DomainError("ERR_NOT_FOUND", "Active storefront webhook connection not found.", 404)

    provider: EcommerceProvider = str(conn["provider"])  # type: ignore[assignment]
    secret = (
        _cipher(settings)
        .decrypt(str(conn["webhook_secret_encrypted"]).encode("utf-8"))
        .decode("utf-8")
    )
    ccy = (data.currency.strip().upper() or business.currency)[:3]
    order_no = data.order_number.strip() or f"ORD-{uuid4().hex[:6].upper()}"
    today_iso = date.today().isoformat()
    if provider == "shopify":
        sample: dict[str, Any] = {
            "id": int(uuid4().int % 10_000_000_000),
            "name": f"#{order_no}",
            "total_price": data.gross_amount,
            "processing_fee": data.fee_amount,
            "currency": ccy,
            "created_at": f"{today_iso}T10:00:00Z",
            "customer": {"first_name": data.customer_name, "last_name": ""},
        }
    elif provider == "woocommerce":
        sample = {
            "id": int(uuid4().int % 10_000_000),
            "number": order_no,
            "total": data.gross_amount,
            "payment_fee": data.fee_amount,
            "currency": ccy,
            "date_created": f"{today_iso}T10:00:00",
            "billing": {"first_name": data.customer_name, "last_name": ""},
        }
    else:
        sample = {
            "data": {
                "trade_order_id": f"DRZ{uuid4().hex[:8].upper()}",
                "order_number": order_no,
                "price": data.gross_amount,
                "commission_fee": data.fee_amount,
                "currency": ccy,
                "buyer_name": data.customer_name,
                "created_at": f"{today_iso}T10:00:00Z",
            }
        }

    raw_bytes = json.dumps(sample, separators=(",", ":")).encode("utf-8")
    sig = compute_provider_signature(provider, secret, raw_bytes)
    verify_provider_signature(provider, secret, raw_bytes, sig)

    res = ingest_storefront_webhook_event(
        db,
        business_id=business_id,
        connection_id=connection_id,
        actor_id=identity.user.id,
        provider=provider,
        topic=data.topic.strip() or "orders/paid",
        payload=sample,
    )
    return {**res, "hmac_verified": True}
