"""Tier 2 Sprint 6: 2-Way WhatsApp Webhook & Workspace API Router."""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import text

from ledgerpilot.config import Settings
from ledgerpilot.database import set_context
from ledgerpilot.identity.dependencies import DB, Identity
from ledgerpilot.shared.containment import operation_allowed
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.tenancy.service import authorize, get_business
from ledgerpilot.workspace import whatsapp_two_way as svc
from ledgerpilot.workspace.p3_automation import _load_workspace_channel_config

router = APIRouter(tags=["whatsapp-two-way"])
_wa_router_log = logging.getLogger("ledgerpilot.operations")


@router.get("/webhooks/whatsapp", response_class=PlainTextResponse)
def whatsapp_webhook_verify(
    request: Request,
    hub_mode: str | None = Query(default=None, alias="hub.mode"),
    hub_verify_token: str | None = Query(default=None, alias="hub.verify_token"),
    hub_challenge: str | None = Query(default=None, alias="hub.challenge"),
) -> PlainTextResponse:
    """Meta WhatsApp Cloud API webhook verification challenge."""
    settings: Settings = request.app.state.settings
    challenge = svc.verify_meta_challenge(
        mode=hub_mode,
        verify_token=hub_verify_token,
        challenge=hub_challenge,
        settings=settings,
    )
    return PlainTextResponse(challenge, status_code=200)


@router.post("/webhooks/whatsapp", status_code=200)
async def whatsapp_webhook_receive(
    request: Request,
    db: DB,
    x_hub_signature_256: str | None = Header(default=None),
) -> dict[str, Any]:
    """HMAC-SHA256 verified inbound Meta WhatsApp Cloud API event receiver."""
    settings: Settings = request.app.state.settings
    raw_body = await request.body()
    svc.verify_meta_signature(raw_body, x_hub_signature_256, settings)

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except ValueError as exc:
        raise DomainError("ERR_VALIDATION", "Malformed WhatsApp JSON payload.", 422) from exc

    processed: list[dict[str, Any]] = []
    unmatched = 0
    status_updates = 0
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            metadata = value.get("metadata") or {}
            phone_number_id = str(metadata.get("phone_number_id") or "")
            for st in value.get("statuses") or []:
                status_updates += 1
                st_val = str(st.get("status") or "")
                recip = str(st.get("recipient_id") or "")
                if st_val == "failed":
                    errs = st.get("errors") or []
                    first_err = errs[0] if errs and isinstance(errs[0], dict) else {}
                    _wa_router_log.warning(
                        "whatsapp.delivery_status_failed recipient_last4=%s "
                        "code=%s title=%s details=%s",
                        recip[-4:],
                        first_err.get("code"),
                        str(first_err.get("title") or "")[:120],
                        str((first_err.get("error_data") or {}).get("details") or "")[:200],
                    )
                else:
                    _wa_router_log.info(
                        "whatsapp.delivery_status recipient_last4=%s status=%s",
                        recip[-4:],
                        st_val,
                    )
            for msg in value.get("messages") or []:
                sender_raw = str(msg.get("from") or "")
                try:
                    sender_digits = svc.normalize_phone_digits(sender_raw)
                except DomainError:
                    unmatched += 1
                    continue
                resolved = (
                    db.execute(
                        text("SELECT * FROM app.resolve_whatsapp_binding(:pnid, :digits)"),
                        {"pnid": phone_number_id, "digits": sender_digits},
                    )
                    .mappings()
                    .first()
                )
                if resolved is None:
                    unmatched += 1
                    continue
                bid = UUID(str(resolved["business_id"]))
                uid = UUID(str(resolved["user_id"]))
                loc_raw = str(resolved["locale"] or "en")
                loc: svc.WhatsAppLocale = (
                    loc_raw if loc_raw in ("en", "ur", "ur-Latn") else "en"  # type: ignore[assignment]
                )
                set_context(db, uid, bid)
                mtype = str(msg.get("type") or "text")
                body_text = ""
                media_id = ""
                media_mime = "application/pdf"
                media_filename = ""
                if mtype == "text":
                    body_text = str((msg.get("text") or {}).get("body") or "")
                elif mtype == "image":
                    img = msg.get("image") or {}
                    media_id = str(img.get("id") or "")
                    media_mime = str(img.get("mime_type") or "image/jpeg")
                    body_text = str(img.get("caption") or "")
                    media_filename = f"whatsapp-{media_id[:10]}.jpg"
                elif mtype == "document":
                    doc_obj = msg.get("document") or {}
                    media_id = str(doc_obj.get("id") or "")
                    media_mime = str(doc_obj.get("mime_type") or "application/pdf")
                    body_text = str(doc_obj.get("caption") or "")
                    media_filename = str(doc_obj.get("filename") or f"whatsapp-{media_id[:10]}.pdf")
                out = svc.process_inbound_message(
                    db,
                    settings,
                    business_id=bid,
                    user_id=uid,
                    locale=loc,
                    provider_message_id=str(msg.get("id") or f"wamid.{uuid4().hex[:16]}"),
                    from_phone=sender_digits,
                    to_phone=phone_number_id or "whatsapp",
                    message_type=mtype,
                    body_text=body_text,
                    media_id=media_id,
                    media_filename=media_filename,
                    media_mime=media_mime,
                )
                processed.append(out)

    _wa_router_log.info(
        "whatsapp.webhook_received processed=%d unmatched=%d statuses=%d",
        len(processed),
        unmatched,
        status_updates,
    )
    return {
        "received": True,
        "processed_count": len(processed),
        "unmatched": unmatched,
        "status_updates_count": status_updates,
        "results": processed,
    }


@router.get("/businesses/{business_id}/whatsapp/status")
def get_whatsapp_two_way_status(
    business_id: UUID,
    request: Request,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id)
    settings: Settings = request.app.state.settings
    base_url = str(request.base_url).rstrip("/")
    webhook_url = f"{base_url}{settings.api_v1_prefix}/webhooks/whatsapp"
    bindings = svc.list_bindings(db, business_id)
    ws_cfg = _load_workspace_channel_config(db, settings, business_id)
    workspace_live = bool(
        ws_cfg.get("whatsapp_access_token") and ws_cfg.get("whatsapp_phone_number_id")
    )
    shared_allowed = operation_allowed(settings, "shared_messaging_credentials")
    shared_live = bool(
        shared_allowed and settings.whatsapp_access_token and settings.whatsapp_phone_number_id
    )
    cloud_ready = workspace_live or shared_live
    return {
        "webhook_url": webhook_url,
        "verify_token_configured": bool(settings.whatsapp_verify_token),
        "app_secret_configured": bool(settings.whatsapp_app_secret),
        "cloud_token_configured": cloud_ready,
        "shared_credentials_allowed": shared_allowed,
        "mode": ("live" if (cloud_ready and settings.whatsapp_app_secret) else "sandbox"),
        "binding_count": len(bindings),
    }


@router.get("/businesses/{business_id}/whatsapp/bindings")
def list_whatsapp_bindings(
    business_id: UUID,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id)
    return {"items": svc.list_bindings(db, business_id)}


@router.post("/businesses/{business_id}/whatsapp/bindings", status_code=201)
def create_whatsapp_binding(
    business_id: UUID,
    data: svc.WhatsAppBindingCreate,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    return svc.upsert_binding(db, identity, business_id, data)


@router.patch("/businesses/{business_id}/whatsapp/bindings/{binding_id}")
def patch_whatsapp_binding(
    business_id: UUID,
    binding_id: UUID,
    data: svc.WhatsAppBindingUpdate,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    return svc.update_binding(db, identity, business_id, binding_id, data)


@router.get("/businesses/{business_id}/whatsapp/messages")
def list_whatsapp_messages(
    business_id: UUID,
    identity: Identity,
    db: DB,
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    authorize(db, identity, business_id)
    return {"items": svc.list_messages(db, business_id, limit=limit)}


@router.post("/businesses/{business_id}/whatsapp/send-invoice")
def send_invoice_whatsapp(
    business_id: UUID,
    data: svc.WhatsAppSendInvoiceInput,
    request: Request,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    return svc.send_invoice_via_whatsapp(
        db, request.app.state.settings, identity, business_id, data
    )


@router.post("/businesses/{business_id}/whatsapp/send-digest-now")
def send_weekly_digest_now(
    business_id: UUID,
    request: Request,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, {"owner", "accountant"})
    get_business(db, business_id)
    count, summary = svc.run_weekly_whatsapp_digest(
        db, request.app.state.settings, business_id, identity.user.id
    )
    return {"dispatched": count, **summary}


@router.post("/businesses/{business_id}/whatsapp/simulate-inbound", status_code=201)
def simulate_whatsapp_inbound(
    business_id: UUID,
    data: svc.WhatsAppSimulateInboundInput,
    request: Request,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    """$0 Sandbox Simulator exercising the exact same 2-way WhatsApp handler."""
    authorize(db, identity, business_id, {"owner", "accountant", "bookkeeper"})
    settings: Settings = request.app.state.settings
    digits = svc.normalize_phone_digits(data.from_phone)
    binding = (
        db.execute(
            text(
                """
                SELECT locale FROM app.whatsapp_bindings
                WHERE business_id = :bid
                  AND regexp_replace(phone_e164, '[^0-9]', '', 'g') = :d
                LIMIT 1
                """
            ),
            {"bid": business_id, "d": digits},
        )
        .mappings()
        .first()
    )
    loc_raw = str(binding["locale"]) if binding else str(identity.user.preferred_locale or "en")
    loc: svc.WhatsAppLocale = (
        loc_raw if loc_raw in ("en", "ur", "ur-Latn") else "en"  # type: ignore[assignment]
    )
    media_bytes = svc.decode_sandbox_media(data.media_base64)
    if data.message_type in {"image", "document"} and media_bytes is None:
        media_bytes = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n" + (
            data.body_text or "Sandbox WhatsApp Receipt"
        ).encode("utf-8")
    return svc.process_inbound_message(
        db,
        settings,
        business_id=business_id,
        user_id=identity.user.id,
        locale=loc,
        provider_message_id=f"wamid.sim.{uuid4().hex[:16]}",
        from_phone=digits,
        to_phone="sandbox-wa",
        message_type=data.message_type,
        body_text=data.body_text,
        media_bytes=media_bytes,
        media_filename=data.filename
        or ("sandbox-receipt.pdf" if data.message_type != "text" else ""),
        media_mime=data.media_mime,
        linked_entity_type=data.linked_entity_type,
        linked_entity_id=data.linked_entity_id,
    )
