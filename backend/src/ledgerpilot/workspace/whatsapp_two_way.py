"""Tier 2 Sprint 6: 2-Way WhatsApp-Native Bookkeeping (Meta Cloud API + Sandbox).

Supports:
- Meta webhook GET challenge & HMAC-SHA256 (X-Hub-Signature-256) verification
- Receipt photo/PDF forwarding -> S3 -> Cloudmersive scan -> OCR -> DocumentCreate draft bill
- 2FA TOTP payment-run approval ("APPROVE 123456 [run_id]") honoring dual-approval
- Clarification replies ("what was this?" / "REF <kind>:<id> ...") -> app.transaction_comments
- Ledger-verified cash & runway replies ("BALANCE" / "CASH" / "حساب")
- Outbound invoice & payment-link delivery + scheduled weekly EN / Roman Urdu / Urdu digest
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from ledgerpilot.audit.service import record
from ledgerpilot.config import Settings
from ledgerpilot.documents import storage as doc_storage
from ledgerpilot.identity.dependencies import Principal
from ledgerpilot.identity.models import AuthSession, MFAFactor, User
from ledgerpilot.identity.security import mfa_secret, totp_counter
from ledgerpilot.notifications.cash_warning import WarningLocale, evaluate_cash_warnings
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.schemas import Schema
from ledgerpilot.tenancy.service import authorize, business_today, get_business
from ledgerpilot.trade import fraud_shield
from ledgerpilot.trade import repository as trade_repo
from ledgerpilot.workspace import comments as comments_service
from ledgerpilot.workspace.models import Evidence, EvidenceJob
from ledgerpilot.workspace.p3_automation import (
    _insert_document_create_draft,
    _load_workspace_channel_config,
    _send_whatsapp_cloud_message,
)

WhatsAppLocale = Literal["en", "ur", "ur-Latn"]

_APPROVE_RE = re.compile(
    r"^\s*(?:APPROVE|MANZOOR|منظور)\s+(\d{6})(?:\s+([0-9a-fA-F-]{6,36}))?\s*$", re.I
)
_REF_COMMENT_RE = re.compile(
    r"^\s*(?:REF|NOTE|REPLY|COMMENT)\s+"
    r"(journal|trade_document|bank_transaction|evidence|estimate):([0-9a-fA-F-]{36})\s+(.+)$",
    re.I | re.S,
)
_AMOUNT_RE = re.compile(
    r"(?:PKR|AED|SAR|USD|GBP|EUR|RS\.?|\$)?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)", re.I
)


class WhatsAppBindingCreate(Schema):
    phone_e164: str = Field(min_length=7, max_length=32)
    display_name: str = Field(default="", max_length=120)
    phone_number_id: str = Field(default="", max_length=64)
    locale: WhatsAppLocale = "en"
    weekly_digest_enabled: bool = True
    digest_day_of_week: int = Field(default=1, ge=0, le=6)


class WhatsAppBindingUpdate(Schema):
    display_name: str | None = Field(default=None, max_length=120)
    locale: WhatsAppLocale | None = None
    weekly_digest_enabled: bool | None = None
    digest_day_of_week: int | None = Field(default=None, ge=0, le=6)
    active: bool | None = None


class WhatsAppSendInvoiceInput(Schema):
    document_id: UUID
    recipient_phone: str = Field(min_length=7, max_length=32)
    payment_link_url: str = Field(default="", max_length=500)
    locale: WhatsAppLocale = "en"
    custom_note: str = Field(default="", max_length=400)


class WhatsAppSimulateInboundInput(Schema):
    from_phone: str = Field(min_length=7, max_length=32)
    message_type: Literal["text", "image", "document"] = "text"
    body_text: str = Field(default="", max_length=2000)
    filename: str = Field(default="", max_length=160)
    media_base64: str = Field(default="", max_length=2_500_000)
    media_mime: str = Field(default="application/pdf", max_length=100)
    linked_entity_type: comments_service.ResourceKind | None = None
    linked_entity_id: UUID | None = None


def normalize_phone_digits(raw: str) -> str:
    digits = "".join(ch for ch in (raw or "") if ch.isdigit())
    if len(digits) < 7 or len(digits) > 15:
        raise DomainError(
            "ERR_VALIDATION",
            "Enter a valid phone number in international format (e.g. +923001234567).",
            422,
        )
    return digits


def format_e164(raw: str) -> str:
    return "+" + normalize_phone_digits(raw)


def verify_meta_challenge(
    *,
    mode: str | None,
    verify_token: str | None,
    challenge: str | None,
    settings: Settings,
) -> str:
    expected = (
        settings.whatsapp_verify_token.get_secret_value().strip()
        if settings.whatsapp_verify_token
        else ""
    )
    if (
        mode != "subscribe"
        or not expected
        or not verify_token
        or not challenge
        or not hmac.compare_digest(verify_token.strip(), expected)
    ):
        raise DomainError("ERR_AUTH", "Invalid WhatsApp webhook verification token.", 403)
    return challenge


def verify_meta_signature(raw_body: bytes, header_sig: str | None, settings: Settings) -> None:
    secret = (
        settings.whatsapp_app_secret.get_secret_value().strip()
        if settings.whatsapp_app_secret
        else ""
    )
    if not secret or not header_sig or not header_sig.startswith("sha256="):
        raise DomainError("ERR_AUTH", "Invalid WhatsApp webhook signature.", 401)
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, header_sig.strip()):
        raise DomainError("ERR_AUTH", "Invalid WhatsApp webhook signature.", 401)


def _principal_for_user(db: Session, user_id: UUID, *, mfa_verified: bool = False) -> Principal:
    user = db.get(User, user_id)
    if user is None:
        raise DomainError("ERR_NOT_FOUND", "Workspace user not found.", 404)
    session = AuthSession(
        id=uuid4(),
        user_id=user.id,
        csrf_hash="whatsapp",
        password_version=user.password_version,
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
        last_seen_at=datetime.now(UTC),
        mfa=mfa_verified,
    )
    return Principal(user=user, family=session)


def _send_outbound_whatsapp(
    db: Session,
    settings: Settings,
    bid: UUID,
    *,
    to_phone: str,
    body_text: str,
    intent: str,
    linked_entity_type: str | None = None,
    linked_entity_id: UUID | None = None,
) -> dict[str, Any]:
    conn = _load_workspace_channel_config(db, settings, bid)
    wa_token = str(conn.get("whatsapp_access_token") or "")
    wa_phone_id = str(conn.get("whatsapp_phone_number_id") or "")
    provider_msg_id, meta = _send_whatsapp_cloud_message(
        settings,
        to_phone,
        body_text,
        override_token=wa_token,
        override_phone_id=wa_phone_id,
    )
    mid = uuid4()
    db.execute(
        text(
            """
            INSERT INTO app.whatsapp_messages (
                id, business_id, provider_message_id, direction, from_phone, to_phone,
                message_type, body_text, intent, linked_entity_type, linked_entity_id,
                status, metadata_json
            ) VALUES (
                :id, :bid, :pmid, 'outbound', :from_p, :to_p,
                'text', :body, :intent, :etype, :eid,
                :st, CAST(:meta AS jsonb)
            )
            ON CONFLICT (business_id, provider_message_id) DO NOTHING
            """
        ),
        {
            "id": mid,
            "bid": bid,
            "pmid": provider_msg_id[:160],
            "from_p": wa_phone_id or "balanc",
            "to_p": format_e164(to_phone),
            "body": body_text,
            "intent": intent,
            "etype": linked_entity_type,
            "eid": linked_entity_id,
            "st": "delivered" if meta.get("mode", "").endswith("_live") else "sandbox_sent",
            "meta": json.dumps(meta),
        },
    )
    return {"id": str(mid), "provider_message_id": provider_msg_id, "delivery": meta}


def list_bindings(db: Session, bid: UUID) -> list[dict[str, Any]]:
    rows = (
        db.execute(
            text(
                """
                SELECT wb.id, wb.user_id, u.email AS user_email, wb.phone_e164,
                       wb.phone_number_id, wb.display_name, wb.locale,
                       wb.weekly_digest_enabled, wb.digest_day_of_week,
                       wb.active, wb.last_inbound_at, wb.created_at
                FROM app.whatsapp_bindings wb
                LEFT JOIN app.users u ON u.id = wb.user_id
                WHERE wb.business_id = :bid
                ORDER BY wb.created_at DESC
                LIMIT 100
                """
            ),
            {"bid": bid},
        )
        .mappings()
        .all()
    )
    return [
        {
            "id": str(r["id"]),
            "user_id": str(r["user_id"]),
            "user_email": str(r["user_email"] or ""),
            "phone_e164": str(r["phone_e164"]),
            "phone_number_id": str(r["phone_number_id"] or ""),
            "display_name": str(r["display_name"] or ""),
            "locale": str(r["locale"] or "en"),
            "weekly_digest_enabled": bool(r["weekly_digest_enabled"]),
            "digest_day_of_week": int(r["digest_day_of_week"]),
            "active": bool(r["active"]),
            "last_inbound_at": r["last_inbound_at"].isoformat() if r["last_inbound_at"] else None,
            "created_at": r["created_at"].isoformat(),
        }
        for r in rows
    ]


def upsert_binding(
    db: Session,
    who: Principal,
    bid: UUID,
    data: WhatsAppBindingCreate,
) -> dict[str, Any]:
    authorize(db, who, bid, {"owner", "accountant", "bookkeeper"})
    phone = format_e164(data.phone_e164)
    row = (
        db.execute(
            text(
                """
                INSERT INTO app.whatsapp_bindings (
                    id, business_id, user_id, phone_e164, phone_number_id,
                    display_name, locale, weekly_digest_enabled, digest_day_of_week, active
                ) VALUES (
                    :id, :bid, :uid, :phone, :pnid,
                    :dname, :loc, :dig, :dow, true
                )
                ON CONFLICT (business_id, phone_e164) DO UPDATE SET
                    user_id = EXCLUDED.user_id,
                    phone_number_id = CASE
                        WHEN EXCLUDED.phone_number_id <> '' THEN EXCLUDED.phone_number_id
                        ELSE app.whatsapp_bindings.phone_number_id
                    END,
                    display_name = EXCLUDED.display_name,
                    locale = EXCLUDED.locale,
                    weekly_digest_enabled = EXCLUDED.weekly_digest_enabled,
                    digest_day_of_week = EXCLUDED.digest_day_of_week,
                    active = true,
                    updated_at = now()
                RETURNING id, user_id, phone_e164, phone_number_id, display_name, locale,
                          weekly_digest_enabled, digest_day_of_week, active,
                          last_inbound_at, created_at
                """
            ),
            {
                "id": uuid4(),
                "bid": bid,
                "uid": who.user.id,
                "phone": phone,
                "pnid": data.phone_number_id.strip(),
                "dname": data.display_name.strip() or who.user.email.split("@")[0],
                "loc": data.locale,
                "dig": data.weekly_digest_enabled,
                "dow": data.digest_day_of_week,
            },
        )
        .mappings()
        .one()
    )
    # Ensure scheduled job exists when weekly digest is enabled
    if data.weekly_digest_enabled:
        from ledgerpilot.jobs.scheduler import upsert_scheduled_job

        business = get_business(db, bid)
        upsert_scheduled_job(
            db,
            business_id=bid,
            actor_id=who.user.id,
            job_kind="whatsapp_weekly_digest",
            timezone=business.timezone,
            enabled=True,
        )
    record(db, who.user.id, "whatsapp.binding_saved", bid, UUID(str(row["id"])))
    return {
        "id": str(row["id"]),
        "user_id": str(row["user_id"]),
        "user_email": who.user.email,
        "phone_e164": str(row["phone_e164"]),
        "phone_number_id": str(row["phone_number_id"] or ""),
        "display_name": str(row["display_name"] or ""),
        "locale": str(row["locale"] or "en"),
        "weekly_digest_enabled": bool(row["weekly_digest_enabled"]),
        "digest_day_of_week": int(row["digest_day_of_week"]),
        "active": bool(row["active"]),
        "last_inbound_at": row["last_inbound_at"].isoformat() if row["last_inbound_at"] else None,
        "created_at": row["created_at"].isoformat(),
    }


def update_binding(
    db: Session,
    who: Principal,
    bid: UUID,
    binding_id: UUID,
    data: WhatsAppBindingUpdate,
) -> dict[str, Any]:
    authorize(db, who, bid, {"owner", "accountant", "bookkeeper"})
    existing = (
        db.execute(
            text("SELECT * FROM app.whatsapp_bindings WHERE business_id = :bid AND id = :id"),
            {"bid": bid, "id": binding_id},
        )
        .mappings()
        .one_or_none()
    )
    if existing is None:
        raise DomainError("ERR_NOT_FOUND", "WhatsApp binding not found.", 404)
    row = (
        db.execute(
            text(
                """
                UPDATE app.whatsapp_bindings
                SET display_name = :dname,
                    locale = :loc,
                    weekly_digest_enabled = :dig,
                    digest_day_of_week = :dow,
                    active = :act,
                    updated_at = now()
                WHERE business_id = :bid AND id = :id
                RETURNING id, user_id, phone_e164, phone_number_id, display_name, locale,
                          weekly_digest_enabled, digest_day_of_week, active,
                          last_inbound_at, created_at
                """
            ),
            {
                "bid": bid,
                "id": binding_id,
                "dname": (
                    data.display_name.strip()
                    if data.display_name is not None
                    else str(existing["display_name"] or "")
                ),
                "loc": data.locale if data.locale is not None else str(existing["locale"]),
                "dig": (
                    data.weekly_digest_enabled
                    if data.weekly_digest_enabled is not None
                    else bool(existing["weekly_digest_enabled"])
                ),
                "dow": (
                    data.digest_day_of_week
                    if data.digest_day_of_week is not None
                    else int(existing["digest_day_of_week"])
                ),
                "act": data.active if data.active is not None else bool(existing["active"]),
            },
        )
        .mappings()
        .one()
    )
    record(db, who.user.id, "whatsapp.binding_updated", bid, binding_id)
    return {
        "id": str(row["id"]),
        "user_id": str(row["user_id"]),
        "phone_e164": str(row["phone_e164"]),
        "phone_number_id": str(row["phone_number_id"] or ""),
        "display_name": str(row["display_name"] or ""),
        "locale": str(row["locale"] or "en"),
        "weekly_digest_enabled": bool(row["weekly_digest_enabled"]),
        "digest_day_of_week": int(row["digest_day_of_week"]),
        "active": bool(row["active"]),
        "last_inbound_at": row["last_inbound_at"].isoformat() if row["last_inbound_at"] else None,
        "created_at": row["created_at"].isoformat(),
    }


def list_messages(db: Session, bid: UUID, *, limit: int = 50) -> list[dict[str, Any]]:
    rows = (
        db.execute(
            text(
                """
                SELECT id, provider_message_id, direction, from_phone, to_phone,
                       message_type, body_text, media_id, intent,
                       linked_entity_type, linked_entity_id, status, reply_text,
                       metadata_json, created_at
                FROM app.whatsapp_messages
                WHERE business_id = :bid
                ORDER BY created_at DESC
                LIMIT :lim
                """
            ),
            {"bid": bid, "lim": max(1, min(limit, 200))},
        )
        .mappings()
        .all()
    )
    return [
        {
            "id": str(r["id"]),
            "provider_message_id": str(r["provider_message_id"]),
            "direction": str(r["direction"]),
            "from_phone": str(r["from_phone"] or ""),
            "to_phone": str(r["to_phone"] or ""),
            "message_type": str(r["message_type"]),
            "body_text": str(r["body_text"] or ""),
            "media_id": str(r["media_id"] or ""),
            "intent": str(r["intent"] or ""),
            "linked_entity_type": str(r["linked_entity_type"]) if r["linked_entity_type"] else None,
            "linked_entity_id": str(r["linked_entity_id"]) if r["linked_entity_id"] else None,
            "status": str(r["status"]),
            "reply_text": str(r["reply_text"] or ""),
            "metadata": r["metadata_json"] or {},
            "created_at": r["created_at"].isoformat(),
        }
        for r in rows
    ]


def build_weekly_digest_text(
    db: Session,
    bid: UUID,
    *,
    locale: WarningLocale = "en",
    as_of: date | None = None,
) -> tuple[str, dict[str, Any]]:
    business = get_business(db, bid)
    report = evaluate_cash_warnings(db, bid, as_of=as_of or date.today(), locale=locale)
    cur_cash = report.get("current_cash", "0.00")
    min_proj = report.get("lowest_projected_cash", "0.00")
    headline = report.get("headline", "")
    summary = report.get("summary", "")
    invoices = report.get("invoices_to_chase") or []
    bills = report.get("bills_to_defer") or []

    if locale == "ur":
        lines = [
            f"*{business.name}* — ہفتہ وار کیش فلو خلاصہ ({business.currency})",
            f"موجودہ کیش: {business.currency} {cur_cash}",
            f"کم از کم متوقع کیش: {business.currency} {min_proj}",
            f"حیثیت: {headline}",
            summary,
        ]
        if invoices:
            top = invoices[0]
            lines.append(
                f"وصولی کے لیے انوائس: {top.get('number')} "
                f"({business.currency} {top.get('outstanding')})"
            )
        lines.append("جواب دیں: BALANCE | APPROVE 123456 | رسید کی تصویر بھیجیں")
    elif locale == "ur-Latn":
        lines = [
            f"*{business.name}* — Haftawar Cash-Flow Digest ({business.currency})",
            f"Maujooda Cash: {business.currency} {cur_cash}",
            f"Lowest Projected Cash: {business.currency} {min_proj}",
            f"Status: {headline}",
            summary,
        ]
        if invoices:
            top = invoices[0]
            lines.append(
                f"Chase Invoice: {top.get('number')} ({business.currency} {top.get('outstanding')})"
            )
        lines.append("Reply karein: BALANCE | APPROVE 123456 | Receipt photo bhejein")
    else:
        lines = [
            f"*{business.name}* — Weekly Cash-Flow Digest ({business.currency})",
            f"Current cash: {business.currency} {cur_cash}",
            f"Lowest projected balance: {business.currency} {min_proj}",
            f"Status: {headline}",
            summary,
        ]
        if invoices:
            inv_list = ", ".join(
                f"{i.get('number')} ({business.currency} {i.get('outstanding')})"
                for i in invoices[:3]
            )
            lines.append(f"Invoices to chase: {inv_list}")
        if bills:
            bill_list = ", ".join(
                f"{b.get('number')} ({business.currency} {b.get('outstanding')})" for b in bills[:2]
            )
            lines.append(f"Bills to watch: {bill_list}")
        lines.append("Commands: BALANCE | APPROVE <6-digit TOTP> | Forward receipt photo/PDF")

    return "\n".join(line for line in lines if line), report


def send_invoice_via_whatsapp(
    db: Session,
    settings: Settings,
    who: Principal,
    bid: UUID,
    data: WhatsAppSendInvoiceInput,
) -> dict[str, Any]:
    authorize(db, who, bid, {"owner", "accountant", "bookkeeper"})
    business = get_business(db, bid)
    doc = (
        db.execute(
            text(
                """
                SELECT d.id, d.number, d.total, d.document_currency, d.foreign_total,
                       d.fx_rate, d.due_date, p.name AS party_name
                FROM app.trade_documents d
                LEFT JOIN app.parties p ON p.business_id = d.business_id AND p.id = d.party_id
                WHERE d.business_id = :bid AND d.id = :did AND d.kind = 'invoice'
                """
            ),
            {"bid": bid, "did": data.document_id},
        )
        .mappings()
        .one_or_none()
    )
    if doc is None:
        raise DomainError("ERR_NOT_FOUND", "Issued sales invoice not found.", 404)

    ccy = str(doc["document_currency"] or business.currency).upper()
    open_bal_base = trade_repo.due_snapshots(db, bid, [date.max], [data.document_id])[date.max].get(
        data.document_id, Decimal("0")
    )
    fx_rate = Decimal(str(doc["fx_rate"] or "1"))
    if open_bal_base > Decimal("0"):
        amt = (
            (open_bal_base / fx_rate).quantize(Decimal("0.01"))
            if doc["foreign_total"] is not None and fx_rate > 0 and ccy != business.currency
            else open_bal_base.quantize(Decimal("0.01"))
        )
    else:
        amt = Decimal(
            str(doc["foreign_total"] if doc["foreign_total"] is not None else doc["total"])
        )
    amt_str = f"{amt.quantize(Decimal('0.01')):,.2f}"
    due_str = (
        doc["due_date"].isoformat()
        if hasattr(doc["due_date"], "isoformat")
        else str(doc["due_date"])
    )
    customer = str(doc["party_name"] or "Customer")
    pay_line = (
        f"\nPay online: {data.payment_link_url.strip()}" if data.payment_link_url.strip() else ""
    )
    note_line = f"\nNote: {data.custom_note.strip()}" if data.custom_note.strip() else ""

    if data.locale == "ur":
        msg = (
            f"السلام علیکم {customer}،\n"
            f"*{business.name}* کی طرف سے انوائس #{doc['number']} جاری کی گئی ہے۔\n"
            f"رقم: {ccy} {amt_str}\nآخری تاریخ: {due_str}{pay_line}{note_line}"
        )
    elif data.locale == "ur-Latn":
        msg = (
            f"Assalam-o-Alaikum {customer},\n"
            f"*{business.name}* ki taraf se Invoice #{doc['number']} jari ki gayi hai.\n"
            f"Raqam: {ccy} {amt_str}\nDue date: {due_str}{pay_line}{note_line}"
        )
    else:
        msg = (
            f"Hello {customer},\n"
            f"Invoice #{doc['number']} from *{business.name}* is ready.\n"
            f"Amount due: {ccy} {amt_str}\nDue date: {due_str}{pay_line}{note_line}"
        )

    sent = _send_outbound_whatsapp(
        db,
        settings,
        bid,
        to_phone=data.recipient_phone,
        body_text=msg,
        intent="invoice_send",
        linked_entity_type="trade_document",
        linked_entity_id=data.document_id,
    )
    record(db, who.user.id, "whatsapp.invoice_sent", bid, data.document_id)
    recipient_digits = normalize_phone_digits(data.recipient_phone)
    wa_me_url = f"https://wa.me/{recipient_digits}?text={urllib.parse.quote(msg)}"
    return {
        "invoice_id": str(data.document_id),
        "invoice_number": str(doc["number"]),
        "recipient_phone": format_e164(data.recipient_phone),
        "message_preview": msg,
        "wa_me_url": wa_me_url,
        **sent,
    }


def run_weekly_whatsapp_digest(
    db: Session,
    settings: Settings,
    bid: UUID,
    actor_id: UUID,
    as_of: date | None = None,
) -> tuple[int, dict[str, Any]]:
    bindings = (
        db.execute(
            text(
                """
                SELECT id, phone_e164, locale
                FROM app.whatsapp_bindings
                WHERE business_id = :bid AND active = true AND weekly_digest_enabled = true
                ORDER BY created_at ASC
                LIMIT 50
                """
            ),
            {"bid": bid},
        )
        .mappings()
        .all()
    )
    if not bindings:
        return 0, {"sent": 0, "reason": "no_active_bindings"}
    sent_count = 0
    previews: list[dict[str, Any]] = []
    for b in bindings:
        loc_raw = str(b["locale"] or "en")
        loc: WarningLocale = loc_raw if loc_raw in ("en", "ur", "ur-Latn") else "en"  # type: ignore[assignment]
        body, _report = build_weekly_digest_text(db, bid, locale=loc, as_of=as_of)
        res = _send_outbound_whatsapp(
            db,
            settings,
            bid,
            to_phone=str(b["phone_e164"]),
            body_text=body,
            intent="weekly_digest",
        )
        sent_count += 1
        previews.append(
            {"phone_e164": str(b["phone_e164"]), "locale": loc, "delivery": res["delivery"]}
        )
    record(db, actor_id, "whatsapp.weekly_digest_sent", bid)
    return sent_count, {"sent": sent_count, "recipients": previews}


def _download_meta_media(settings: Settings, token: str, media_id: str) -> tuple[bytes, str, str]:
    """Download media bytes from Meta Graph API v22.0 when live token is configured."""
    if not token or not media_id or settings.app_env == "test":
        raise DomainError("ERR_MEDIA_UNAVAILABLE", "Live WhatsApp media download unavailable.", 503)
    meta_req = urllib.request.Request(
        f"https://graph.facebook.com/v22.0/{media_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    with urllib.request.urlopen(meta_req, timeout=10) as resp:
        info = json.loads(resp.read().decode("utf-8"))
    media_url = str(info.get("url") or "")
    mime = str(info.get("mime_type") or "application/pdf")
    if not media_url.startswith("https://"):
        raise DomainError("ERR_MEDIA_UNAVAILABLE", "Invalid WhatsApp media URL.", 502)
    bin_req = urllib.request.Request(media_url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(bin_req, timeout=15) as resp:
        raw = resp.read(settings.evidence_max_bytes + 1)
    if len(raw) > settings.evidence_max_bytes:
        raise DomainError("ERR_QUOTA", "WhatsApp receipt exceeds maximum upload size.", 413)
    ext = ".pdf" if "pdf" in mime else (".png" if "png" in mime else ".jpg")
    return raw, mime, f"whatsapp-receipt-{media_id[:12]}{ext}"


def _extract_caption_amount(caption: str) -> Decimal:
    match = _AMOUNT_RE.search(caption or "")
    if not match:
        return Decimal("100.00")
    try:
        val = Decimal(match.group(1).replace(",", ""))
        return val.quantize(Decimal("0.01")) if val > 0 else Decimal("100.00")
    except InvalidOperation:
        return Decimal("100.00")


def _ingest_whatsapp_receipt(
    db: Session,
    settings: Settings,
    bid: UUID,
    actor_id: UUID,
    *,
    raw_bytes: bytes,
    filename: str,
    mime_type: str,
    caption: str,
    provider_message_id: str,
) -> tuple[UUID, UUID]:
    """Store receipt via S3/local storage, enqueue malware+OCR scan, and create a draft bill."""
    ev_id = uuid4()
    digest = hashlib.sha256(raw_bytes).hexdigest()
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", filename or f"wa-{ev_id.hex[:8]}.pdf")[:150]
    stored_key = doc_storage.put(settings, bid, ev_id, raw_bytes)
    ev = Evidence(
        id=ev_id,
        business_id=bid,
        filename=safe_name,
        content_hash=digest,
        media_type=mime_type[:100] or "application/pdf",
        size=len(raw_bytes),
        status="quarantined",
        scan_version=None,
        object_key=stored_key,
        created_by=actor_id,
    )
    db.add(ev)
    db.flush()

    # Queue for balanc-worker Cloudmersive scan + embedded OCR (same path as /evidence/upload)
    db.add(
        EvidenceJob(
            id=uuid4(),
            business_id=bid,
            evidence_id=ev_id,
            created_by=actor_id,
            state="queued",
            attempts=0,
        )
    )
    db.flush()

    # Also prepare a reviewable DocumentCreate-compliant draft bill immediately (never auto-posted)
    amt = _extract_caption_amount(caption)
    vendor = (caption.split("-")[0].strip() if caption else "WhatsApp Receipt Vendor")[:120]
    today = business_today(get_business(db, bid))
    draft_id = _insert_document_create_draft(
        db=db,
        business_id=bid,
        actor_id=actor_id,
        kind="bill",
        party_name=vendor or "WhatsApp Receipt Vendor",
        number=f"WA-{ev_id.hex[:8].upper()}",
        total_amount=amt,
        accounting_date=today,
        due_date=today,
        description=f"WhatsApp receipt ({safe_name}): {caption[:180]}"
        if caption
        else f"WhatsApp receipt ({safe_name})",
        idempotency_key=f"wa-rcpt-{provider_message_id[:40]}".replace(":", "-"),
    )
    record(db, actor_id, "whatsapp.receipt_ingested", bid, ev_id)
    return ev_id, draft_id


def _handle_whatsapp_approve(
    db: Session,
    settings: Settings,
    bid: UUID,
    user_id: UUID,
    *,
    totp_code: str,
    run_prefix: str | None,
) -> tuple[str, UUID | None, str]:
    factor = db.scalar(select(MFAFactor).where(MFAFactor.user_id == user_id))
    if factor is None or not factor.verified:
        return (
            "rejected_mfa",
            None,
            "2FA authenticator must be enabled on your account before approving via WhatsApp.",
        )
    secret = mfa_secret(settings, factor)
    try:
        new_counter = totp_counter(secret, totp_code, factor.last_counter)
    except DomainError as exc:
        return "rejected_mfa", None, exc.message
    factor.last_counter = new_counter
    db.flush()

    runs = (
        db.execute(
            text(
                """
                SELECT id, name, total_amount, currency
                FROM app.payment_runs
                WHERE business_id = :bid AND status IN ('draft', 'pending_approval')
                ORDER BY created_at ASC
                LIMIT 20
                """
            ),
            {"bid": bid},
        )
        .mappings()
        .all()
    )
    target = None
    if run_prefix:
        clean = run_prefix.lower()
        for r in runs:
            if str(r["id"]).lower().startswith(clean):
                target = r
                break
    elif runs:
        target = runs[0]
    if target is None:
        return "no_pending_run", None, "No payment run is currently awaiting approval."

    who = _principal_for_user(db, user_id, mfa_verified=True)
    run_uuid = UUID(str(target["id"]))
    try:
        approved = fraud_shield.approve_payment_run(
            db,
            who,
            bid,
            run_uuid,
            fraud_shield.PaymentRunApproveInput(notes="Approved via WhatsApp 2FA TOTP"),
        )
    except DomainError as exc:
        return "rejected_policy", run_uuid, exc.message

    return (
        "approved",
        run_uuid,
        f"Approved payment run '{approved['name']}' "
        f"({approved['currency']} {approved['total_amount']}) with 2FA verification.",
    )


def _resolve_comment_target(
    db: Session,
    bid: UUID,
    explicit_kind: comments_service.ResourceKind | None,
    explicit_id: UUID | None,
    body_text: str,
) -> tuple[comments_service.ResourceKind | None, UUID | None, str]:
    if explicit_kind and explicit_id:
        return explicit_kind, explicit_id, body_text.strip()
    ref_match = _REF_COMMENT_RE.match(body_text or "")
    if ref_match:
        rk_raw = ref_match.group(1).lower()
        rk: comments_service.ResourceKind = rk_raw  # type: ignore[assignment]
        return rk, UUID(ref_match.group(2)), ref_match.group(3).strip()

    # Fall back to the latest outbound clarification prompt or recent bank row / trade doc
    recent_prompt = (
        db.execute(
            text(
                """
                SELECT linked_entity_type, linked_entity_id
                FROM app.whatsapp_messages
                WHERE business_id = :bid
                  AND direction = 'outbound'
                  AND linked_entity_type IN (
                      'journal', 'trade_document', 'bank_transaction', 'evidence', 'estimate'
                  )
                  AND linked_entity_id IS NOT NULL
                ORDER BY created_at DESC
                LIMIT 1
                """
            ),
            {"bid": bid},
        )
        .mappings()
        .first()
    )
    if recent_prompt:
        rk2: comments_service.ResourceKind = str(recent_prompt["linked_entity_type"])  # type: ignore[assignment]
        return rk2, UUID(str(recent_prompt["linked_entity_id"])), body_text.strip()

    bank_row = db.scalar(
        text(
            "SELECT id FROM app.bank_rows "
            "WHERE business_id = :bid ORDER BY accounting_date DESC LIMIT 1"
        ),
        {"bid": bid},
    )
    if bank_row:
        return "bank_transaction", UUID(str(bank_row)), body_text.strip()

    doc_id = db.scalar(
        text(
            "SELECT id FROM app.trade_documents "
            "WHERE business_id = :bid ORDER BY accounting_date DESC LIMIT 1"
        ),
        {"bid": bid},
    )
    if doc_id:
        return "trade_document", UUID(str(doc_id)), body_text.strip()

    return None, None, body_text.strip()


def process_inbound_message(
    db: Session,
    settings: Settings,
    *,
    business_id: UUID,
    user_id: UUID,
    locale: WhatsAppLocale,
    provider_message_id: str,
    from_phone: str,
    to_phone: str,
    message_type: str,
    body_text: str = "",
    media_id: str = "",
    media_bytes: bytes | None = None,
    media_filename: str = "",
    media_mime: str = "application/pdf",
    linked_entity_type: comments_service.ResourceKind | None = None,
    linked_entity_id: UUID | None = None,
) -> dict[str, Any]:
    """Process one verified inbound WhatsApp message idempotently inside tenant RLS."""
    existing = (
        db.execute(
            text(
                """
                SELECT id, intent, status, reply_text, linked_entity_type, linked_entity_id
                FROM app.whatsapp_messages
                WHERE business_id = :bid AND provider_message_id = :pmid
                """
            ),
            {"bid": business_id, "pmid": provider_message_id[:160]},
        )
        .mappings()
        .first()
    )
    if existing is not None:
        return {
            "id": str(existing["id"]),
            "duplicate": True,
            "intent": str(existing["intent"]),
            "status": str(existing["status"]),
            "reply_text": str(existing["reply_text"] or ""),
        }

    db.execute(
        text(
            """
            UPDATE app.whatsapp_bindings
            SET last_inbound_at = now(), updated_at = now()
            WHERE business_id = :bid
              AND regexp_replace(phone_e164, '[^0-9]', '', 'g') = :digits
            """
        ),
        {"bid": business_id, "digits": normalize_phone_digits(from_phone)},
    )

    clean_text = (body_text or "").strip()
    intent = "general"
    status = "processed"
    reply_text = ""
    out_entity_type: str | None = linked_entity_type
    out_entity_id: UUID | None = linked_entity_id
    extra_meta: dict[str, Any] = {}

    media_unavailable = False
    if message_type in {"image", "document"} or media_bytes is not None or media_id:
        intent = "receipt_upload"
        raw = media_bytes
        fname = media_filename
        mime = media_mime
        if raw is None and media_id:
            conn = _load_workspace_channel_config(db, settings, business_id)
            wa_token = str(conn.get("whatsapp_access_token") or "") or (
                settings.whatsapp_access_token.get_secret_value()
                if settings.whatsapp_access_token
                else ""
            )
            try:
                raw, mime, fname = _download_meta_media(settings, wa_token, media_id)
            except DomainError:
                # Never store a stand-in file as evidence: ask the sender to try again.
                media_unavailable = True
    if media_unavailable:
        status = "media_unavailable"
        reply_text = (
            "We couldn't download that file from WhatsApp, so nothing was saved. "
            "Please send the receipt again."
        )
    elif message_type in {"image", "document"} or media_bytes is not None or media_id:
        if raw is None:
            raw = (clean_text or "WhatsApp receipt attachment").encode("utf-8")
            mime = "text/plain"
            fname = fname or "whatsapp-receipt.txt"
        ev_id, draft_id = _ingest_whatsapp_receipt(
            db,
            settings,
            business_id,
            user_id,
            raw_bytes=raw,
            filename=fname or "whatsapp-receipt.pdf",
            mime_type=mime,
            caption=clean_text,
            provider_message_id=provider_message_id,
        )
        out_entity_type = "evidence"
        out_entity_id = ev_id
        extra_meta = {"evidence_id": str(ev_id), "source_draft_id": str(draft_id)}
        reply_text = (
            f"Receipt received ({fname or 'receipt'}). Queued for malware scan + OCR and "
            "prepared as a reviewable draft bill in /drafts (never auto-posted)."
        )
    elif (approve_m := _APPROVE_RE.match(clean_text)) is not None:
        intent = "payment_approval_2fa"
        status, run_uuid, reply_text = _handle_whatsapp_approve(
            db,
            settings,
            business_id,
            user_id,
            totp_code=approve_m.group(1),
            run_prefix=approve_m.group(2),
        )
        if run_uuid is not None:
            out_entity_type = "payment_run"
            out_entity_id = run_uuid
    elif clean_text.upper() in {"BALANCE", "CASH", "SUMMARY", "STATUS", "حساب", "بیلنس"}:
        intent = "cash_balance_query"
        reply_text, _report = build_weekly_digest_text(db, business_id, locale=locale)
    elif clean_text.upper() in {"HI", "HELLO", "HEY", "HELP", "MENU", "SALAM", "ASSALAM"}:
        intent = "help"
        reply_text = (
            "LedgerPilot WhatsApp commands:\n"
            "- Send a receipt photo/PDF -> creates a reviewable draft bill\n"
            "- BALANCE -> verified cash & runway summary\n"
            "- APPROVE <6-digit TOTP> -> approve pending payment run\n"
            "- Reply to any clarification prompt -> saved on the entry"
        )
    elif clean_text:
        rk, rid, comment_body = _resolve_comment_target(
            db, business_id, linked_entity_type, linked_entity_id, clean_text
        )
        if rk is not None and rid is not None and comment_body:
            intent = "clarification_comment"
            who = _principal_for_user(db, user_id, mfa_verified=True)
            created = comments_service.create_comment(
                db,
                settings,
                who,
                business_id,
                comments_service.CommentCreate(
                    resource_kind=rk,
                    resource_id=rid,
                    body=f"[WhatsApp {format_e164(from_phone)}] {comment_body}",
                ),
            )
            out_entity_type = rk
            out_entity_id = rid
            extra_meta = {"comment_id": created["id"]}
            reply_text = (
                f"Saved your note on {rk.replace('_', ' ')} ({str(rid)[:8]}). "
                "Visible in the workspace comment drawer."
            )
        else:
            intent = "help"
            reply_text = (
                "LedgerPilot WhatsApp commands:\n"
                "- Send a receipt photo/PDF -> creates a reviewable draft bill\n"
                "- BALANCE -> verified cash & runway summary\n"
                "- APPROVE <6-digit TOTP> -> approve pending payment run\n"
                "- Reply to any clarification prompt -> saved on the entry"
            )
    else:
        intent = "help"
        reply_text = "Send a receipt photo/PDF, type BALANCE, or APPROVE <6-digit TOTP>."

    msg_id = uuid4()
    db.execute(
        text(
            """
            INSERT INTO app.whatsapp_messages (
                id, business_id, provider_message_id, direction, from_phone, to_phone,
                message_type, body_text, media_id, intent, linked_entity_type,
                linked_entity_id, status, reply_text, metadata_json
            ) VALUES (
                :id, :bid, :pmid, 'inbound', :fp, :tp,
                :mtype, :body, :mid, :intent, :etype,
                :eid, :st, :reply, CAST(:meta AS jsonb)
            )
            """
        ),
        {
            "id": msg_id,
            "bid": business_id,
            "pmid": provider_message_id[:160],
            "fp": format_e164(from_phone),
            "tp": to_phone[:32],
            "mtype": message_type[:24],
            "body": clean_text,
            "mid": media_id[:160],
            "intent": intent,
            "etype": out_entity_type,
            "eid": out_entity_id,
            "st": status,
            "reply": reply_text,
            "meta": json.dumps(extra_meta),
        },
    )

    outbound_res = _send_outbound_whatsapp(
        db,
        settings,
        business_id,
        to_phone=from_phone,
        body_text=reply_text,
        intent=f"reply:{intent}",
        linked_entity_type=out_entity_type,
        linked_entity_id=out_entity_id,
    )
    return {
        "id": str(msg_id),
        "duplicate": False,
        "intent": intent,
        "status": status,
        "reply_text": reply_text,
        "linked_entity_type": out_entity_type,
        "linked_entity_id": str(out_entity_id) if out_entity_id else None,
        "metadata": extra_meta,
        "outbound": outbound_res,
    }


def decode_sandbox_media(media_base64: str) -> bytes | None:
    if not media_base64.strip():
        return None
    raw_b64 = media_base64.strip()
    if "," in raw_b64 and raw_b64.startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    try:
        return base64.b64decode(raw_b64, validate=True)
    except Exception as exc:
        raise DomainError("ERR_VALIDATION", "Invalid base64 media payload.", 422) from exc
