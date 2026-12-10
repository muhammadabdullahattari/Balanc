"""Automatic, scrub-safe server error capture for the Platform Admin Error Logs view."""

from __future__ import annotations

import contextlib
import json
import re
import traceback
from typing import Any
from uuid import UUID, uuid4

from fastapi import Request
from sqlalchemy import text

from ledgerpilot.identity.dependencies import ACCESS_COOKIE
from ledgerpilot.identity.security import decode_access
from ledgerpilot.shared.telemetry import current_identity_context

_BUSINESS_ID_RE = re.compile(
    r"/businesses/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-+/=]+"), r"\1[REDACTED]"),
    (re.compile(r"\b(?:sk|rk|pk|gsk|whsec|xoxb|xoxp|EAA)[A-Za-z0-9_\-]{10,}\b"), "[REDACTED_KEY]"),
    (
        re.compile(r"(?i)(password|secret|token|api[_-]?key|authorization)\s*[:=]\s*['\"]?[^\s,'\"&}]+"),
        r"\1=[REDACTED]",
    ),
    (re.compile(r"postgresql(?:\+\w+)?://[^\s'\"]+"), "postgresql://[REDACTED]"),
)

_FEATURE_RULES: tuple[tuple[str, str], ...] = (
    ("/supplier-portals", "Supplier Portals"),
    ("/supplier-payments", "Supplier Payments"),
    ("/beneficiaries", "Supplier Payments"),
    ("/reminders", "WhatsApp / Reminders"),
    ("/whatsapp", "WhatsApp / Reminders"),
    ("/slack", "Slack / Reminders"),
    ("/channels", "WhatsApp / Reminders"),
    ("/helper/", "Pilo Helper"),
    ("/billing", "Billing & Subscriptions"),
    ("/stripe", "Billing & Subscriptions"),
    ("/onboarding", "Onboarding & Plans"),
    ("/auth/", "Authentication"),
    ("/sales", "Sales & Invoices"),
    ("/invoices", "Sales & Invoices"),
    ("/estimates", "Sales & Invoices"),
    ("/payment-links", "Payment Links"),
    ("/recurring", "Recurring Schedules"),
    ("/purchases", "Purchases & Bills"),
    ("/bills", "Purchases & Bills"),
    ("/purchase-orders", "Purchase Orders"),
    ("/collections", "Collections"),
    ("/refunds", "Payments & Refunds"),
    ("/payments", "Payments & Refunds"),
    ("/advances", "Advances"),
    ("/banking", "Banking"),
    ("/bank", "Banking"),
    ("/reconciliation", "Reconciliation"),
    ("/rules", "Bank Rules"),
    ("/review", "Quick Review"),
    ("/accounts", "Chart of Accounts"),
    ("/parties", "Contacts"),
    ("/loans", "Loans"),
    ("/projects", "Projects"),
    ("/prepaids", "Prepaid Expenses"),
    ("/openings", "Opening Balances"),
    ("/ledger", "General Ledger"),
    ("/journals", "General Ledger"),
    ("/reports", "Financial Reports"),
    ("/tax", "Tax Returns"),
    ("/close", "Month-End Close"),
    ("/periods", "Month-End Close"),
    ("/audit", "Financial Audit"),
    ("/ai/", "AI Assistant"),
    ("/ai-", "AI Assistant"),
    ("/autonomous", "Autonomous Office"),
    ("/inventory", "Inventory"),
    ("/evidence", "Documents & Evidence"),
    ("/documents", "Documents & Evidence"),
    ("/drafts", "Draft Review"),
    ("/capture", "Receipt Capture"),
    ("/connectors", "Connectors"),
    ("/quickbooks", "QuickBooks"),
    ("/xero", "Xero"),
    ("/webhooks", "Webhooks"),
    ("/public-api", "Developer API"),
    ("/developer", "Developer API"),
    ("/members", "Settings & Team"),
    ("/invitations", "Settings & Team"),
    ("/privacy", "Settings & Privacy"),
    ("/dashboard", "Overview Dashboard"),
    ("/businesses", "Workspaces"),
)


def scrub_text(value: str | None, max_len: int = 1200) -> str:
    if not value:
        return ""
    cleaned = value
    for pattern, repl in _SECRET_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    return cleaned[:max_len]


def infer_feature(path: str) -> str:
    lower = (path or "/").lower()
    for needle, label in _FEATURE_RULES:
        if needle in lower:
            return label
    return "General API"


def _normalize_source_file(raw_path: str) -> str:
    normalized = raw_path.replace("\\", "/")
    marker = "ledgerpilot/"
    idx = normalized.find(marker)
    if idx >= 0:
        return normalized[idx:]
    parts = normalized.split("/")
    return "/".join(parts[-3:]) if len(parts) >= 3 else normalized


def extract_error_location(
    error: BaseException,
) -> tuple[str | None, int | None, str | None, str | None, str | None]:
    """Return (source_file, source_line, source_function, code_line, scrubbed_traceback)."""
    tb = error.__traceback__
    if tb is None:
        return None, None, None, None, None
    frames = traceback.extract_tb(tb)
    chosen = None
    # Prefer the deepest frame inside our own ledgerpilot application package.
    for frame in reversed(frames):
        norm = frame.filename.replace("\\", "/")
        if "/ledgerpilot/" in norm and not norm.endswith("/shared/errors.py"):
            chosen = frame
            break
    if chosen is None and frames:
        chosen = frames[-1]

    formatted_tb = "".join(traceback.format_exception(type(error), error, tb))
    scrubbed_tb = scrub_text(formatted_tb, max_len=12000)

    if chosen is None:
        return None, None, None, None, scrubbed_tb

    return (
        _normalize_source_file(chosen.filename),
        chosen.lineno,
        chosen.name,
        scrub_text(chosen.line, max_len=400) or None,
        scrubbed_tb,
    )


def _extract_request_identities(request: Request) -> tuple[UUID | None, UUID | None]:
    ctx_uid, ctx_bid = current_identity_context()
    raw_uid = getattr(request.state, "user_id", None) or ctx_uid
    raw_bid = getattr(request.state, "business_id", None) or ctx_bid

    user_id: UUID | None = None
    if raw_uid:
        with contextlib.suppress(ValueError):
            user_id = UUID(str(raw_uid))

    # Fallback: safely inspect access cookie's JWT sub so even early 422/403/500 errors
    # still attach the logged-in user's email!
    if user_id is None:
        with contextlib.suppress(Exception):
            settings = request.app.state.settings
            token = request.cookies.get(ACCESS_COOKIE, "")
            if token:
                decoded_uid, _ = decode_access(settings, token)
                user_id = decoded_uid

    business_id: UUID | None = None
    if raw_bid:
        with contextlib.suppress(ValueError):
            business_id = UUID(str(raw_bid))
    if business_id is None:
        match = _BUSINESS_ID_RE.search(request.url.path or "")
        if match:
            with contextlib.suppress(ValueError):
                business_id = UUID(match.group(1))

    return user_id, business_id


def should_skip_error(request: Request, status_code: int, error_code: str) -> bool:
    """Filter out benign expected noise (unauthenticated /auth/me probe, stealth admin 404)."""
    path = request.url.path or ""
    settings = getattr(request.app.state, "settings", None)
    admin_prefix = (getattr(settings, "admin_api_prefix", "/_platform/v1") or "").rstrip("/")
    if admin_prefix and path.startswith(admin_prefix) and status_code == 404:
        return True
    if request.method == "GET" and path.endswith("/auth/me") and status_code == 401:
        return True
    return bool(error_code == "ERR_AUTH" and status_code == 401 and path.endswith("/auth/refresh"))


def capture_request_error(
    request: Request,
    *,
    error: BaseException,
    status_code: int,
    error_code: str,
    message: str,
    extra_details: dict[str, Any] | None = None,
) -> None:
    """Persist an error event in an independent DB transaction; never breaks the request."""
    if should_skip_error(request, status_code, error_code):
        return
    sessions = getattr(request.app.state, "sessions", None)
    if sessions is None or type(sessions).__name__ == "MagicMock":
        return

    source_file, source_line, source_fn, code_line, tb_text = extract_error_location(error)
    user_id, business_id = _extract_request_identities(request)
    path = request.url.path or "/"
    severity = "error" if status_code >= 500 else "warning"
    fwd = request.headers.get("x-forwarded-for", "")
    client_ip = (
        fwd.split(",")[0].strip()
        if fwd
        else (request.client.host if request.client else "unknown")
    )
    query_params = {
        k: scrub_text(v, max_len=120)
        for k, v in request.query_params.items()
        if k.lower() not in {"token", "password", "secret", "code", "key"}
    }
    details: dict[str, Any] = {
        "ip_address": client_ip[:64],
        "user_agent": scrub_text(request.headers.get("user-agent", ""), max_len=200),
        "query": query_params,
    }
    if extra_details:
        details.update(extra_details)

    with contextlib.suppress(Exception), sessions.begin() as db:
        db.execute(
            text(
                """
                SELECT app.record_platform_error(
                    :id, :req_id, :sev, :status, :code, :etype, :msg,
                    :feat, :method, :path, :uid, :uemail, :bid,
                    :sfile, :sline, :sfn, :cline, :tb, CAST(:details AS jsonb)
                )
                """
            ),
            {
                "id": uuid4(),
                "req_id": str(getattr(request.state, "request_id", "") or ""),
                "sev": severity,
                "status": int(status_code),
                "code": scrub_text(error_code, max_len=80),
                "etype": type(error).__name__[:120],
                "msg": scrub_text(message, max_len=1200),
                "feat": infer_feature(path),
                "method": request.method[:16],
                "path": path[:320],
                "uid": user_id,
                "uemail": None,
                "bid": business_id,
                "sfile": source_file,
                "sline": source_line,
                "sfn": source_fn,
                "cline": code_line,
                "tb": tb_text,
                "details": json.dumps(details, default=str),
            },
        )
