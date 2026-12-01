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
    """Email the teammate/owner asking for the receipt behind one bank transaction."""
    if channel != "email":
        raise DomainError(
            "ERR_FEATURE_UNAVAILABLE",
            "Only email chasing is available. Slack and WhatsApp chasing are not built yet.",
            409,
        )
    if not recipient_email or "@" not in recipient_email:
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
    clean_recipient = recipient_email.strip().lower()
    email_subject = "Receipt needed for a recent business transaction"
    email_body = (
        f"Hi,\n\nWe need the receipt or invoice for: {summary}.\n"
        + (
            f"Upload it securely using this one-time link (valid 7 days):\n{upload_link}\n\n"
            if upload_link
            else ""
        )
        + "Or reply directly to this email with the document attached.\n\n"
        "Thank you,\nLedgerPilot"
    )

    use_async = bool(getattr(settings, "email_async_outbox", False) and actor_id is not None)
    if use_async:
        from ledgerpilot.identity.mail import enqueue_workspace_email

        db.execute(
            text(
                """
                INSERT INTO app.document_chase_events
                    (id, business_id, bank_transaction_id, channel_used, attempt_number,
                     status, recipient_contact, upload_token_sha256, upload_token_expires_at,
                     chase_metadata)
                VALUES
                    (:id, :bid, :rid, 'EMAIL', :attempt, 'PENDING', :rec, :thash, :texp,
                     CAST(:meta AS jsonb))
                """
            ),
            {
                "id": cid,
                "bid": business_id,
                "rid": bank_transaction_id,
                "attempt": attempt,
                "rec": clean_recipient[:255],
                "thash": upload_hash,
                "texp": token_expires_at,
                "meta": json.dumps({"summary": summary[:500]}),
            },
        )
        assert actor_id is not None
        ok, _prov, errors, job_id = enqueue_workspace_email(
            db,
            settings,
            business_id=business_id,
            actor_id=actor_id,
            recipient=clean_recipient,
            subject=email_subject,
            body_text=email_body,
            tag="receipt_chase",
            idempotency_key=f"chase:{cid.hex}",
            status_target={"table": "document_chase_events", "id": str(cid)},
        )
        if not ok:
            raise DomainError(
                "ERR_EMAIL_DELIVERY_FAILED",
                f"Could not queue email to {clean_recipient}: {' | '.join(errors)}",
                502,
            )
        return {
            "id": str(cid),
            "bank_transaction_id": str(bank_transaction_id),
            "channel_used": "EMAIL",
            "recipient_contact": clean_recipient,
            "status": "PENDING",
            "attempt_number": attempt,
            "upload_link_expires_at": token_expires_at.isoformat(),
            "job_id": str(job_id) if job_id else None,
            "reply_with_attachment": True,
        }

    # Sync path: send first so a row marked SENT means the message really left.
    from ledgerpilot.identity.mail import _deliver_raw

    errors = _deliver_raw(
        settings,
        clean_recipient,
        email_subject,
        email_body,
        tag="receipt_chase",
    )
    if errors:
        raise DomainError(
            "ERR_EMAIL_DELIVERY_FAILED",
            f"Could not email {clean_recipient}. Nothing was recorded.",
            502,
        )

    db.execute(
        text(
            """
            INSERT INTO app.document_chase_events
                (id, business_id, bank_transaction_id, channel_used, attempt_number,
                 status, recipient_contact, upload_token_sha256, upload_token_expires_at,
                 chase_metadata)
            VALUES
                (:id, :bid, :rid, 'EMAIL', :attempt, 'SENT', :rec, :thash, :texp,
                 CAST(:meta AS jsonb))
            """
        ),
        {
            "id": cid,
            "bid": business_id,
            "rid": bank_transaction_id,
            "attempt": attempt,
            "rec": clean_recipient[:255],
            "thash": upload_hash,
            "texp": token_expires_at,
            "meta": json.dumps({"summary": summary[:500]}),
        },
    )
    return {
        "id": str(cid),
        "bank_transaction_id": str(bank_transaction_id),
        "channel_used": "EMAIL",
        "recipient_contact": clean_recipient,
        "status": "SENT",
        "attempt_number": attempt,
        "upload_link_expires_at": token_expires_at.isoformat(),
        "reply_with_attachment": True,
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
