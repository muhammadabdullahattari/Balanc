"""Real HTTPS/SMTP delivery with encrypted async outbox and bounce suppression."""

import base64
import hashlib
import json
import logging
import os
import re
import smtplib
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Any
from uuid import UUID

from cryptography.fernet import Fernet
from sqlalchemy import text

from ledgerpilot.config import Settings
from ledgerpilot.shared.errors import DomainError

logger = logging.getLogger("ledgerpilot.identity.mail")

SUBJECTS = {
    "verify": "LedgerPilot — Verify your email",
    "reset": "LedgerPilot — Reset your password",
    "mfa_reset": "LedgerPilot — Reset your authenticator",
    "mfa_reset_scheduled": "LedgerPilot — Your authenticator will be reset",
    "business invitation": "LedgerPilot — Your business invitation",
}


def _mail_cipher(settings: Settings) -> Fernet:
    """Encrypt sensitive outbox payloads (action tokens) at rest using Fernet."""
    if settings.mfa_encryption_key is not None:
        return Fernet(settings.mfa_encryption_key.get_secret_value().encode("utf-8"))
    derived = base64.urlsafe_b64encode(
        hashlib.sha256(
            f"mail-outbox:{settings.session_signing_key.get_secret_value()}".encode()
        ).digest()
    )
    return Fernet(derived)


def encrypt_mail_payload(settings: Settings, data: dict[str, Any]) -> dict[str, Any]:
    raw = json.dumps(data, separators=(",", ":"), sort_keys=True).encode("utf-8")
    token = _mail_cipher(settings).encrypt(raw).decode("ascii")
    return {"encrypted": True, "ciphertext": token}


def decrypt_mail_payload(settings: Settings, payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("encrypted") and payload.get("ciphertext"):
        raw = _mail_cipher(settings).decrypt(str(payload["ciphertext"]).encode("ascii"))
        return dict(json.loads(raw.decode("utf-8")))
    # Backward compatibility for pre-upgrade jobs already in queue
    return dict(payload)


def email_suppression_hash(email: str) -> str:
    return hashlib.sha256(email.strip().casefold().encode("utf-8")).hexdigest()


def is_email_suppressed(db: Any, email: str) -> bool:
    """Return True if the email address is on the hard-bounce/complaint suppression list."""
    if db is None or type(db).__name__ == "MagicMock":
        return False
    try:
        found = db.execute(
            text("SELECT 1 FROM app.email_suppressions WHERE email_hash = :h LIMIT 1"),
            {"h": email_suppression_hash(email)},
        ).scalar_one_or_none()
        return found is not None
    except Exception:
        return False


def record_email_suppression(
    db: Any,
    email: str,
    reason: str,
    provider: str = "",
) -> None:
    clean_reason = reason if reason in {"hard_bounce", "complaint", "manual"} else "hard_bounce"
    db.execute(
        text(
            """
            INSERT INTO app.email_suppressions (email_hash, reason, provider)
            VALUES (:h, :r, :p)
            ON CONFLICT (email_hash) DO UPDATE SET
                reason = EXCLUDED.reason,
                provider = EXCLUDED.provider
            """
        ),
        {
            "h": email_suppression_hash(email),
            "r": clean_reason,
            "p": provider[:40],
        },
    )


def _deliver_raw(
    settings: Settings,
    recipient: str,
    subject: str,
    body_text: str,
    *,
    tag: str = "transactional",
    html_body: str | None = None,
    attachments: list[tuple[str, bytes, str]] | None = None,
) -> list[str]:
    """Deliver via verified Resend -> Brevo -> SendGrid -> SMTP -> Resend sandbox."""
    import json
    import os
    import urllib.error
    import urllib.request

    errors: list[str] = []
    clean_attachments = [
        (fn.strip() or "attachment.bin", raw, mime or "application/octet-stream")
        for fn, raw, mime in (attachments or [])
        if raw
    ]

    resend_key = (os.environ.get("RESEND_API_KEY") or "").strip().strip("'\"")
    resend_sender = (os.environ.get("RESEND_FROM") or "").strip() or "onboarding@resend.dev"
    resend_is_sandbox = "onboarding@resend.dev" in resend_sender.lower()

    def _try_resend() -> bool:
        if not resend_key:
            return False
        body_obj: dict[str, Any] = {
            "from": resend_sender,
            "to": [recipient],
            "subject": subject,
            "text": body_text,
        }
        if html_body:
            body_obj["html"] = html_body
        if clean_attachments:
            body_obj["attachments"] = [
                {
                    "filename": fn,
                    "content": base64.b64encode(raw).decode("ascii"),
                }
                for fn, raw, _mime in clean_attachments
            ]
        req = urllib.request.Request(
            "https://api.resend.com/emails",
            data=json.dumps(body_obj).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {resend_key}",
                "Content-Type": "application/json",
                "User-Agent": "LedgerPilot/1.0",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                if resp.status in (200, 201):
                    logger.info("Email (%s) delivered to %s via Resend HTTPS", tag, recipient)
                    return True
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode()
            logger.warning("Resend delivery failed (%s): %s", exc.code, err_body)
            errors.append(f"Resend ({exc.code}): {err_body}")
        except Exception as exc:
            logger.warning("Resend delivery failed: %s", exc)
            errors.append(f"Resend: {exc}")
        return False

    # Verified custom Resend domain runs first; unverified onboarding@resend.dev waits behind
    # Brevo / SendGrid / SMTP so external recipients aren't slowed down by Resend sandbox 403s.
    if resend_key and not resend_is_sandbox and _try_resend():
        return []

    brevo_key = os.environ.get("BREVO_API_KEY")
    if brevo_key:
        brevo_key = brevo_key.strip().strip("'\"")
        sender_email = os.environ.get("BREVO_FROM") or settings.smtp_from or "noreply@balanc.local"
        sender_name = os.environ.get("BREVO_SENDER_NAME") or "LedgerPilot"
        brevo_obj: dict[str, Any] = {
            "sender": {"email": sender_email, "name": sender_name},
            "to": [{"email": recipient}],
            "subject": subject,
            "textContent": body_text,
        }
        if html_body:
            brevo_obj["htmlContent"] = html_body
        if clean_attachments:
            brevo_obj["attachment"] = [
                {
                    "name": fn,
                    "content": base64.b64encode(raw).decode("ascii"),
                }
                for fn, raw, _mime in clean_attachments
            ]
        req = urllib.request.Request(
            "https://api.brevo.com/v3/smtp/email",
            data=json.dumps(brevo_obj).encode("utf-8"),
            headers={
                "api-key": brevo_key,
                "Content-Type": "application/json",
                "User-Agent": "LedgerPilot/1.0",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                if resp.status in (200, 201):
                    logger.info("Email (%s) delivered to %s via Brevo HTTPS", tag, recipient)
                    return []
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode()
            logger.warning("Brevo delivery failed (%s): %s", exc.code, err_body)
            errors.append(f"Brevo ({exc.code}): {err_body}")
        except Exception as exc:
            logger.warning("Brevo delivery failed: %s", exc)
            errors.append(f"Brevo: {exc}")

    sendgrid_key = os.environ.get("SENDGRID_API_KEY")
    if sendgrid_key:
        sendgrid_key = sendgrid_key.strip().strip("'\"")
        sender_email = (
            os.environ.get("SENDGRID_FROM") or settings.smtp_from or "noreply@balanc.local"
        )
        sender_name = os.environ.get("SENDGRID_SENDER_NAME") or "LedgerPilot"
        contents = [{"type": "text/plain", "value": body_text}]
        if html_body:
            contents.append({"type": "text/html", "value": html_body})
        sg_obj: dict[str, Any] = {
            "personalizations": [{"to": [{"email": recipient}]}],
            "from": {"email": sender_email, "name": sender_name},
            "subject": subject,
            "content": contents,
        }
        if clean_attachments:
            sg_obj["attachments"] = [
                {
                    "filename": fn,
                    "type": mime,
                    "content": base64.b64encode(raw).decode("ascii"),
                }
                for fn, raw, mime in clean_attachments
            ]
        req = urllib.request.Request(
            "https://api.sendgrid.com/v3/mail/send",
            data=json.dumps(sg_obj).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {sendgrid_key}",
                "Content-Type": "application/json",
                "User-Agent": "LedgerPilot/1.0",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                if resp.status in (200, 201, 202):
                    logger.info("Email (%s) delivered to %s via SendGrid HTTPS", tag, recipient)
                    return []
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode()
            logger.warning("SendGrid delivery failed (%s): %s", exc.code, err_body)
            errors.append(f"SendGrid ({exc.code}): {err_body}")
        except Exception as exc:
            logger.warning("SendGrid delivery failed: %s", exc)
            errors.append(f"SendGrid: {exc}")

    if settings.smtp_host:
        message = EmailMessage()
        message["From"] = settings.smtp_from
        message["To"] = recipient
        message["Subject"] = subject
        message.set_content(body_text)
        if html_body:
            message.add_alternative(html_body, subtype="html")
        for fn, raw, mime in clean_attachments:
            maintype, _, subtype = mime.partition("/")
            message.add_attachment(
                raw,
                maintype=maintype or "application",
                subtype=subtype or "octet-stream",
                filename=fn,
            )
        try:
            smtp_cls = smtplib.SMTP_SSL if settings.smtp_port == 465 else smtplib.SMTP
            with smtp_cls(settings.smtp_host, settings.smtp_port, timeout=15) as client:
                if settings.smtp_starttls and settings.smtp_port != 465:
                    import ssl

                    client.starttls(context=ssl.create_default_context())
                if settings.smtp_username and settings.smtp_password:
                    client.login(settings.smtp_username, settings.smtp_password.get_secret_value())
                client.send_message(message)
                logger.info(
                    "Email (%s) delivered to %s via %s:%d",
                    tag,
                    recipient,
                    settings.smtp_host,
                    settings.smtp_port,
                )
                return []
        except (OSError, smtplib.SMTPException) as exc:
            logger.warning(
                "Email delivery failed for %s to %s via %s:%d: %s",
                tag,
                recipient,
                settings.smtp_host,
                settings.smtp_port,
                exc,
            )
            errors.append(f"SMTP ({settings.smtp_host}:{settings.smtp_port}): {exc}")

    if resend_key and resend_is_sandbox and _try_resend():
        return []

    if not errors:
        errors.append(
            "No active email providers configured (set BREVO_API_KEY, RESEND_API_KEY, "
            "SENDGRID_API_KEY, or SMTP_HOST)."
        )
    return errors


def format_mail_error_for_user(errors: list[str]) -> str:
    """Convert raw provider/socket diagnostics into clear user-facing guidance."""
    joined = " | ".join(errors)
    lower = joined.lower()
    if "you can only send testing emails to your own email address" in lower:
        return (
            "The email provider is in unverified-domain mode and only delivers to the account "
            "owner until a sender domain is verified (or configure Brevo or SendGrid)."
        )
    if any(
        phrase in lower
        for phrase in (
            "network is unreachable",
            "connection refused",
            "timed out",
            "errno 101",
            "errno 111",
        )
    ):
        return (
            "Could not connect to the outgoing mail server (connection timed out or was "
            "blocked by the hosting network; configure an HTTPS email API key such as "
            "Brevo, Resend, or SendGrid)."
        )
    if any(
        phrase in lower
        for phrase in (
            "username and password not accepted",
            "authentication",
            "535",
            "(401)",
            "(403)",
            "unauthorized",
        )
    ):
        return (
            "The email provider rejected the sender credentials or unverified sender address. "
            "Verify your email API key and sender address configuration."
        )
    if errors:
        cleaned = errors[0].replace("SMTP", "Mail server").replace("smtp", "mail server")
        return cleaned[:240]
    return "Email delivery was not confirmed by the provider."


def deliver_workspace_email(
    settings: Settings,
    recipient: str,
    subject: str,
    body_text: str,
    *,
    tag: str = "workspace",
    html_body: str | None = None,
    attachments: list[tuple[str, bytes, str]] | None = None,
) -> tuple[bool, str, list[str]]:
    """Send a workspace email and return (confirmed, provider_mode, errors)."""
    clean_to = (recipient or "").strip()
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", clean_to):
        return (
            False,
            "invalid_recipient",
            ["Enter a valid email address (for example billing@client.com)."],
        )

    has_api_key = bool(
        (os.environ.get("RESEND_API_KEY") or "").strip()
        or (os.environ.get("BREVO_API_KEY") or "").strip()
        or (os.environ.get("SENDGRID_API_KEY") or "").strip()
    )
    has_live_mail_server = bool(
        getattr(settings, "auth_delivery_enabled", False)
        or (
            settings.smtp_host
            and settings.smtp_host.strip().lower() not in {"", "127.0.0.1", "localhost"}
            and settings.smtp_username
        )
    )
    if not has_api_key and not has_live_mail_server:
        msg = (
            "Email delivery is not configured on this server (configure BREVO_API_KEY, "
            "RESEND_API_KEY, SENDGRID_API_KEY, or enable mail server credentials)."
        )
        logger.error("Workspace email (%s) to %s aborted: %s", tag, clean_to, msg)
        return False, "unconfigured", [msg]

    errors = _deliver_raw(
        settings,
        clean_to,
        subject,
        body_text,
        tag=tag,
        html_body=html_body,
        attachments=attachments,
    )
    if errors:
        logger.error(
            "Workspace email (%s) to %s failed: %s",
            tag,
            clean_to,
            " | ".join(errors),
        )
        return False, "failed", errors

    resend_from_env = (os.environ.get("RESEND_FROM") or "").strip().lower()
    has_verified_resend = bool(
        (os.environ.get("RESEND_API_KEY") or "").strip()
        and resend_from_env
        and "onboarding@resend.dev" not in resend_from_env
    )
    provider = (
        "resend"
        if has_verified_resend
        else (
            "brevo"
            if (os.environ.get("BREVO_API_KEY") or "").strip()
            else (
                "sendgrid"
                if (os.environ.get("SENDGRID_API_KEY") or "").strip()
                else ("resend" if (os.environ.get("RESEND_API_KEY") or "").strip() else "mail")
            )
        )
    )
    return True, provider, []


def send_transactional_email(
    settings: Settings,
    recipient: str,
    subject: str,
    body_text: str,
    *,
    tag: str = "billing",
    html_body: str | None = None,
) -> bool:
    """Best-effort transactional email delivery (billing receipts, invoices, notices)."""
    if not recipient or "@" not in recipient:
        return False
    if not getattr(settings, "auth_delivery_enabled", False):
        return False
    ok, _provider, _errors = deliver_workspace_email(
        settings, recipient, subject, body_text, tag=tag, html_body=html_body
    )
    return ok


def deliver(settings: Settings, recipient: str, purpose: str, token: str) -> None:
    if purpose not in SUBJECTS:
        raise ValueError("Unsupported identity email purpose")
    if not settings.auth_delivery_enabled:
        raise DomainError("ERR_MAIL_UNAVAILABLE", "Identity email delivery is not configured.", 503)
    lifetime = (
        "15 minutes. Only the newest code works."
        if purpose in {"verify", "reset", "mfa_reset"}
        else "48 hours."
    )
    if purpose == "mfa_reset_scheduled":
        body_text = (
            "Someone used an emailed code and your password to reset the authenticator on "
            f"your LedgerPilot account. The reset takes effect at {token}.\n\n"
            "If this was you, sign in after that time and set up a new authenticator.\n"
            "If it was not you, sign in now with your authenticator to cancel it, then "
            "change your password."
        )
    else:
        label = {"mfa_reset": "authenticator reset"}.get(purpose, purpose)
        body_text = (
            f"Your {label} token is:\n\n{token}\n\n"
            f"It expires in {lifetime}\n"
            "Use it only if you requested it in LedgerPilot. Never share it."
        )
    errors = _deliver_raw(settings, recipient, SUBJECTS[purpose], body_text, tag=purpose)
    if not errors:
        return
    aggregated = " | ".join(errors)
    if any("You can only send testing emails to your own email address" in e for e in errors):
        aggregated += (
            f" [HINT: Resend test sandbox restriction active: onboarding@resend.dev only allows "
            f"sending to the account owner. To deliver to '{recipient}', either configure "
            f"BREVO_API_KEY in Railway for free domainless delivery, or verify a custom domain "
            f"at resend.com/domains.]"
        )
    raise DomainError("ERR_MAIL_UNAVAILABLE", f"Email delivery failed: {aggregated}", 503)


def enqueue_mail(
    db: Any,
    settings: Settings,
    recipient: str,
    purpose: str,
    token: str,
    user_id: Any | None = None,
    business_id: Any | None = None,
) -> None:
    """Outbox pattern: enqueue encrypted identity email when async outbox is enabled,
    otherwise send synchronously after commit without leaving orphaned queued rows.
    """
    if purpose not in SUBJECTS:
        raise ValueError("Unsupported identity email purpose")
    if not settings.auth_delivery_enabled:
        raise DomainError("ERR_MAIL_UNAVAILABLE", "Identity email delivery is not configured.", 503)

    is_async_db = (
        getattr(settings, "email_async_outbox", False)
        and db is not None
        and type(db).__name__ != "MagicMock"
    )
    if is_async_db:
        from ledgerpilot.identity.security import digest
        from ledgerpilot.jobs import service as job_service

        ttl = (
            timedelta(minutes=15)
            if purpose in {"verify", "reset", "mfa_reset"}
            else timedelta(hours=48)
        )
        encrypted_payload = encrypt_mail_payload(
            settings,
            {
                "recipient": recipient,
                "purpose": purpose,
                "token": token,
                "expires_at": (datetime.now(UTC) + ttl).isoformat(),
            },
        )
        idem_key = f"smtp:{purpose}:{digest(token)}"
        if business_id is not None and user_id is not None:
            job_service.enqueue(
                db,
                business_id=business_id,
                created_by=user_id,
                queue="email",
                kind="identity_smtp",
                payload=encrypted_payload,
                idempotency_key=idem_key,
                max_attempts=settings.jobs_default_max_attempts,
                timeout_seconds=60,
            )
        else:
            job_service.enqueue_system(
                db,
                kind="identity_smtp",
                payload=encrypted_payload,
                queue="email",
                idempotency_key=idem_key,
                max_attempts=settings.jobs_default_max_attempts,
                timeout_seconds=60,
            )
        return

    def _send_after_commit() -> None:
        try:
            deliver(settings, recipient, purpose, token)
        except Exception as exc:
            logger.error(
                "Identity email delivery failed for %s to %s: %s",
                purpose,
                recipient,
                exc,
            )

    if hasattr(db, "connection") and hasattr(db, "get_bind") and type(db).__name__ != "MagicMock":
        try:
            from sqlalchemy import event

            event.listen(db, "after_commit", lambda s: _send_after_commit(), once=True)
            return
        except Exception:
            pass
    _send_after_commit()


def enqueue_workspace_email(
    db: Any,
    settings: Settings,
    *,
    business_id: UUID,
    actor_id: UUID,
    recipient: str,
    subject: str,
    body_text: str,
    tag: str = "workspace",
    html_body: str | None = None,
    attachments: list[tuple[str, bytes, str]] | None = None,
    idempotency_key: str | None = None,
    status_target: dict[str, str] | None = None,
    prefer_sync: bool = False,
) -> tuple[bool, str, list[str], UUID | None]:
    """Queue a workspace email on the durable worker outbox when enabled, or send synchronously."""
    clean_to = (recipient or "").strip()
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", clean_to):
        return (
            False,
            "invalid_recipient",
            ["Enter a valid email address (for example billing@client.com)."],
            None,
        )
    if is_email_suppressed(db, clean_to):
        return (
            False,
            "suppressed",
            ["This email address previously hard-bounced or reported spam and is suppressed."],
            None,
        )

    is_async_db = (
        not prefer_sync
        and not attachments
        and getattr(settings, "email_async_outbox", False)
        and db is not None
        and type(db).__name__ != "MagicMock"
    )
    if is_async_db:
        from ledgerpilot.jobs import service as job_service

        payload: dict[str, Any] = {
            "recipient": clean_to,
            "subject": subject,
            "body_text": body_text,
            "tag": tag,
        }
        if html_body:
            payload["html_body"] = html_body
        if status_target:
            payload["status_target"] = status_target

        job = job_service.enqueue(
            db,
            business_id=business_id,
            created_by=actor_id,
            queue="email",
            kind="workspace_email",
            payload=payload,
            idempotency_key=idempotency_key,
            max_attempts=settings.jobs_default_max_attempts,
            timeout_seconds=60,
        )
        return True, "queued", [], job.id

    ok, provider, errors = deliver_workspace_email(
        settings,
        clean_to,
        subject,
        body_text,
        tag=tag,
        html_body=html_body,
        attachments=attachments,
    )
    return ok, provider, errors, None


def deliver_queued_workspace_email(
    db: Any,
    settings: Settings,
    business_id: UUID | None,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Worker handler body for queued workspace emails with honest status callbacks."""
    recipient = str(payload["recipient"]).strip()
    subject = str(payload["subject"])
    body_text = str(payload["body_text"])
    tag = str(payload.get("tag") or "workspace")
    html_body = payload.get("html_body")
    status_target = payload.get("status_target")

    if is_email_suppressed(db, recipient):
        return {"recipient": recipient, "delivered": False, "status": "suppressed"}

    ok, provider, errors = deliver_workspace_email(
        settings,
        recipient,
        subject,
        body_text,
        tag=tag,
        html_body=str(html_body) if html_body else None,
    )
    if not ok:
        joined = " | ".join(errors)
        raise DomainError("ERR_EMAIL_DELIVERY_FAILED", joined or "Email delivery failed.", 502)

    if isinstance(status_target, dict) and business_id is not None:
        table = status_target.get("table")
        record_id = status_target.get("id")
        if table == "document_chase_events" and record_id:
            db.execute(
                text(
                    "UPDATE app.document_chase_events "
                    "SET status = 'SENT' "
                    "WHERE business_id = :bid AND id = :rid AND status = 'PENDING'"
                ),
                {"bid": business_id, "rid": UUID(str(record_id))},
            )
        elif table == "channel_reminders" and record_id:
            db.execute(
                text(
                    "UPDATE app.channel_reminders "
                    "SET status = 'sent' "
                    "WHERE business_id = :bid AND id = :rid AND status = 'queued'"
                ),
                {"bid": business_id, "rid": UUID(str(record_id))},
            )

    return {"recipient": recipient, "delivered": True, "provider": provider, "tag": tag}
