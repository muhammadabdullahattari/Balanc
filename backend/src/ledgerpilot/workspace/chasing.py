"""Email-first missing-receipt & document chasing with single-use signed upload links (Phase L1)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from ledgerpilot.config import Settings
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.workspace.auto_post import should_auto_post


def _token_secret(settings: Settings) -> bytes:
    return hashlib.sha256(
        f"chase-upload:{settings.session_signing_key.get_secret_value()}".encode()
    ).digest()


def create_signed_upload_token(
    settings: Settings,
    *,
    business_id: UUID,
    chase_event_id: UUID,
    ttl_days: int = 7,
) -> tuple[str, datetime]:
    """Create a URL-safe HMAC-SHA256 signed upload token valid for ttl_days (default 7)."""
    expires_at = datetime.now(UTC) + timedelta(days=ttl_days)
    payload = {
        "b": str(business_id),
        "c": str(chase_event_id),
        "exp": int(expires_at.timestamp()),
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(_token_secret(settings), b64.encode("ascii"), hashlib.sha256).hexdigest()[:32]
    return f"{b64}.{sig}", expires_at


def verify_signed_upload_token(settings: Settings, token: str) -> tuple[UUID, UUID]:
    """Verify HMAC signature and expiry of a chase upload token."""
    if "." not in token:
        raise DomainError("ERR_INVALID_TOKEN", "Upload link is invalid.", 400)
    b64, sig = token.rsplit(".", 1)
    expected = hmac.new(_token_secret(settings), b64.encode("ascii"), hashlib.sha256).hexdigest()[
        :32
    ]
    if not hmac.compare_digest(sig, expected):
        raise DomainError("ERR_INVALID_TOKEN", "Upload link signature is invalid.", 403)
    padded = b64 + "=" * (-len(b64) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        exp = int(payload["exp"])
        bid = UUID(payload["b"])
        cid = UUID(payload["c"])
    except Exception as exc:
        raise DomainError("ERR_INVALID_TOKEN", "Upload link payload is malformed.", 400) from exc
    if datetime.now(UTC).timestamp() > exp:
        raise DomainError("ERR_TOKEN_EXPIRED", "This upload link has expired.", 410)
    return bid, cid


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_document_chase(
    db: Session,
    settings: Settings,
    business_id: UUID,
    *,
    recipient_email: str,
    bank_transaction_id: UUID | None = None,
    channel: str = "email",
    transaction_summary: str = "",
    actor_id: UUID | None = None,
) -> dict[str, Any]:
    """Chase the teammate/owner via Email, WhatsApp, or Slack with a one-time upload link."""
    norm_channel = (channel or "email").strip().lower()
    if norm_channel not in {"email", "whatsapp", "slack"}:
        raise DomainError(
            "ERR_VALIDATION",
            "Unsupported chase channel. Choose email, whatsapp, or slack.",
            422,
        )
    if norm_channel == "email" and (not recipient_email or "@" not in recipient_email):
        raise DomainError("ERR_VALIDATION", "A valid recipient email address is required.", 422)
    if bank_transaction_id is None:
        raise DomainError(
            "ERR_VALIDATION", "Name the bank transaction whose receipt is missing.", 422
        )
    row = (
        db.execute(
            text(
                "SELECT id, description FROM app.bank_rows WHERE business_id = :bid AND id = :rid"
            ),
            {"bid": business_id, "rid": bank_transaction_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise DomainError("ERR_NOT_FOUND", "Bank transaction not found.", 404)

    attempt = (
        int(
            db.execute(
                text(
                    "SELECT count(*) FROM app.document_chase_events "
                    "WHERE business_id = :bid AND bank_transaction_id = :rid"
                ),
                {"bid": business_id, "rid": bank_transaction_id},
            ).scalar_one()
        )
        + 1
    )

    cid = uuid4()
    upload_token, token_expires_at = create_signed_upload_token(
        settings,
        business_id=business_id,
        chase_event_id=cid,
        ttl_days=7,
    )
    upload_hash = token_digest(upload_token)
    frontend_origin = (settings.allowed_origins[0] if settings.allowed_origins else "").rstrip("/")
    upload_link = f"{frontend_origin}/upload/{upload_token}" if frontend_origin else ""

    summary = transaction_summary.strip() or str(row["description"])
    clean_contact = recipient_email.strip()
    email_subject = "Balanc — Receipt needed for a recent business transaction"
    chase_body = (
        f"Hi,\n\nWe need the receipt or invoice for: {summary}.\n"
        + (
            f"Upload it securely using this one-time link (valid 7 days):\n{upload_link}\n\n"
            if upload_link
            else ""
        )
        + (
            "Or reply directly to this email with the document attached.\n\n"
            if norm_channel == "email"
            else "Or forward the receipt photo/PDF right here on WhatsApp.\n\n"
            if norm_channel == "whatsapp"
            else ""
        )
        + "Thank you,\nBalanc"
    )

    channel_db = norm_channel.upper()
    recorded_contact = clean_contact.lower() if norm_channel == "email" else clean_contact

    # Deliver synchronously first so a row marked SENT means the message really left.
    if norm_channel == "email":
        from ledgerpilot.identity.mail import (
            deliver_workspace_email,
            format_mail_error_for_user,
            is_email_suppressed,
        )

        if is_email_suppressed(db, recorded_contact):
            raise DomainError(
                "ERR_EMAIL_DELIVERY_FAILED",
                f"Could not email {recorded_contact}. This address is suppressed after a bounce.",
                502,
            )
        ok, _provider, errors = deliver_workspace_email(
            settings,
            recorded_contact,
            email_subject,
            chase_body,
            tag="receipt_chase",
        )
        if not ok:
            raise DomainError(
                "ERR_EMAIL_DELIVERY_FAILED",
                f"Could not email {recorded_contact}. {format_mail_error_for_user(errors)}",
                502,
            )
    elif norm_channel == "whatsapp":
        from ledgerpilot.workspace.p3_automation import (
            _load_workspace_channel_config,
            _platform_messaging,
            _reminder_delivered,
            _send_whatsapp_cloud_message,
        )

        ws_cfg = _load_workspace_channel_config(db, settings, business_id)
        digits = "".join(ch for ch in clean_contact if ch.isdigit())
        wa_phone = (
            clean_contact
            if 7 <= len(digits) <= 15 and all(ch.isdigit() or ch in "+- ()" for ch in clean_contact)
            else ""
        )
        if not wa_phone:
            wa_phone = ws_cfg.get("default_whatsapp_recipient", "").strip() or _platform_messaging(
                settings, "whatsapp_default_recipient", "WHATSAPP_DEFAULT_RECIPIENT"
            )
        if not wa_phone:
            bound_phone = db.execute(
                text(
                    """
                    SELECT phone_e164 FROM app.whatsapp_bindings
                    WHERE business_id = :bid AND active = true
                    ORDER BY (user_id = :uid) DESC,
                             COALESCE(last_inbound_at, updated_at, created_at) DESC
                    LIMIT 1
                    """
                ),
                {"bid": business_id, "uid": actor_id},
            ).scalar_one_or_none()
            wa_phone = str(bound_phone or "").strip()
        _mid, wa_resp = _send_whatsapp_cloud_message(
            settings,
            wa_phone,
            chase_body,
            override_token=ws_cfg.get("whatsapp_access_token", ""),
            override_phone_id=ws_cfg.get("whatsapp_phone_number_id", ""),
        )
        if not _reminder_delivered(settings, wa_resp):
            raise DomainError(
                "ERR_REMINDER_NOT_DELIVERED",
                "Could not send WhatsApp receipt chase. Check your WhatsApp connection.",
                502,
            )
        recorded_contact = wa_phone
    else:
        from ledgerpilot.workspace.p3_automation import (
            _load_workspace_channel_config,
            _platform_messaging,
            _reminder_delivered,
            _send_slack_reminder_message,
        )

        ws_cfg = _load_workspace_channel_config(db, settings, business_id)
        slack_ch = (
            clean_contact
            if clean_contact.startswith("#")
            else (
                ws_cfg.get("default_slack_channel", "").strip()
                or _platform_messaging(settings, "slack_default_channel", "SLACK_DEFAULT_CHANNEL")
                or "#general"
            )
        )
        _mid, slack_resp = _send_slack_reminder_message(
            settings,
            slack_ch,
            chase_body,
            override_webhook_url=ws_cfg.get("slack_webhook_url", ""),
            override_bot_token=ws_cfg.get("slack_bot_token", ""),
        )
        if not _reminder_delivered(settings, slack_resp):
            raise DomainError(
                "ERR_REMINDER_NOT_DELIVERED",
                "Could not send Slack receipt chase. Check your Slack connection in Settings.",
                502,
            )
        recorded_contact = slack_ch

    db.execute(
        text(
            """
            INSERT INTO app.document_chase_events
                (id, business_id, bank_transaction_id, channel_used, attempt_number,
                 status, recipient_contact, upload_token_sha256, upload_token_expires_at,
                 chase_metadata)
            VALUES
                (:id, :bid, :rid, :ch, :attempt, 'SENT', :rec, :thash, :texp,
                 CAST(:meta AS jsonb))
            """
        ),
        {
            "id": cid,
            "bid": business_id,
            "rid": bank_transaction_id,
            "ch": channel_db,
            "attempt": attempt,
            "rec": recorded_contact[:255],
            "thash": upload_hash,
            "texp": token_expires_at,
            "meta": json.dumps({"summary": summary[:500]}),
        },
    )
    return {
        "id": str(cid),
        "bank_transaction_id": str(bank_transaction_id),
        "channel_used": channel_db,
        "recipient_contact": recorded_contact,
        "status": "SENT",
        "attempt_number": attempt,
        "upload_link_expires_at": token_expires_at.isoformat(),
        "reply_with_attachment": norm_channel == "email",
    }


def list_document_chases(db: Session, business_id: UUID) -> list[dict[str, Any]]:
    rows = (
        db.execute(
            text(
                """
                SELECT id, bank_transaction_id, channel_used, recipient_contact,
                       status, attempt_number, chase_metadata, created_at, responded_at
                FROM app.document_chase_events
                WHERE business_id = :bid
                ORDER BY created_at DESC
                LIMIT 200
                """
            ),
            {"bid": business_id},
        )
        .mappings()
        .all()
    )
    return [
        {
            "id": str(r["id"]),
            "bank_transaction_id": str(r["bank_transaction_id"]),
            "channel_used": r["channel_used"],
            "recipient_contact": r["recipient_contact"],
            "status": r["status"],
            "attempt_number": int(r["attempt_number"]),
            "summary": dict(r["chase_metadata"] or {}).get("summary", ""),
            "created_at": r["created_at"].isoformat(),
            "responded_at": r["responded_at"].isoformat() if r["responded_at"] else None,
        }
        for r in rows
    ]


def match_chased_receipt(
    db: Session | None,
    business_id: UUID,
    *,
    expected_amount: Decimal,
    extracted_amount: Decimal,
    expected_vendor: str,
    extracted_vendor: str,
) -> dict[str, Any]:
    """Score a chased receipt against its bank transaction; auto-link if >95% confidence."""
    exp_amt = abs(expected_amount).quantize(Decimal("0.01"))
    ext_amt = abs(extracted_amount).quantize(Decimal("0.01"))
    amt_diff = abs(exp_amt - ext_amt)
    amt_score = (
        Decimal("1.00")
        if amt_diff == Decimal("0.00")
        else (Decimal("0.90") if amt_diff <= Decimal("0.05") else Decimal("0.20"))
    )
    v1 = "".join(c for c in expected_vendor.lower() if c.isalnum())
    v2 = "".join(c for c in extracted_vendor.lower() if c.isalnum())
    vendor_score = Decimal("1.00") if v1 and v2 and (v1 in v2 or v2 in v1) else Decimal("0.50")
    confidence = ((amt_score * Decimal("0.75")) + (vendor_score * Decimal("0.25"))).quantize(
        Decimal("0.01")
    )
    auto_linked = confidence > Decimal("0.95")
    auto_posted = False
    if auto_linked and db is not None:
        allowed, _ = should_auto_post(db, business_id, "receipt_auto_match", exp_amt)
        auto_posted = allowed
    return {
        "confidence": str(confidence),
        "auto_linked": auto_linked,
        "auto_posted": auto_posted,
        "amount_difference": str(amt_diff),
    }
