"""Guarded Workspace Action Layer for the 2-Way WhatsApp LangGraph Agent.

Supports natural-language commands with strict 2-step confirmation (Preview -> YES) and full
accounting/RBAC/tenant guardrails (ZERO auto-posting to the ledger):
1. create_accounts      — Create 1..10 Chart of Accounts entries atomically (owner/accountant)
2. send_report          — Build & send PDF visual report on WhatsApp and/or Email
3. create_contact       — Add customer/supplier/lender/borrower contact (deduped)
4. create_draft         — Create reviewable draft invoice or bill in /drafts (never auto-posted)
5. create_journal_draft — Create balanced status='draft' journal entry (never auto-posted)
6. create_payment_draft — Create balanced status='draft' receipt/payment journal (never auto-posted)
7. send_reminder        — Send a reminder via WhatsApp, Slack, or Email
8. create_project       — Create a customer project
9. unsupported_action   — Explicitly refuse unsafe actions (delete/void/auto-post/close period)
"""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from ledgerpilot.accounting import drafts as accounting_drafts
from ledgerpilot.accounting.models import Account
from ledgerpilot.accounting.schemas import AccountCreate, DraftCreate, LineCreate
from ledgerpilot.ai.tools import _verify_rls_scope
from ledgerpilot.audit.service import record
from ledgerpilot.config import Settings
from ledgerpilot.identity.dependencies import Principal
from ledgerpilot.identity.mail import (
    deliver_workspace_email,
    format_mail_error_for_user,
    is_email_suppressed,
)
from ledgerpilot.reports import visuals as report_visuals
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.tenancy.service import authorize, get_business
from ledgerpilot.trade import service as trade_service
from ledgerpilot.trade.schemas import PartyCreate
from ledgerpilot.workspace import projects as projects_service
from ledgerpilot.workspace.p3_automation import (
    ReminderDispatchInput,
    _insert_document_create_draft,
    _load_workspace_channel_config,
    _send_whatsapp_cloud_document,
    dispatch_multichannel_reminder,
)

logger = logging.getLogger("ledgerpilot.operations")

ActionType = Literal[
    "create_accounts",
    "send_report",
    "create_contact",
    "create_draft",
    "create_journal_draft",
    "create_payment_draft",
    "send_reminder",
    "create_project",
    "unsupported_action",
]

VALID_ACTION_TYPES: frozenset[str] = frozenset(
    {
        "create_accounts",
        "send_report",
        "create_contact",
        "create_draft",
        "create_journal_draft",
        "create_payment_draft",
        "send_reminder",
        "create_project",
        "unsupported_action",
    }
)

PROPOSAL_TTL_MINUTES = 20

CONFIRM_WORDS: frozenset[str] = frozenset(
    {
        "YES",
        "Y",
        "YEP",
        "YEAH",
        "CONFIRM",
        "CONFIRMED",
        "PROCEED",
        "GO AHEAD",
        "DO IT",
        "OK",
        "OKAY",
        "SURE",
        "HAAN",
        "HAN",
        "JI",
        "JEE",
        "THEEK HAI",
        "KAR DO",
        "KARDO",
        "APPROVE IT",
        "SEND IT",
        "CREATE IT",
    }
)

CANCEL_WORDS: frozenset[str] = frozenset(
    {
        "NO",
        "N",
        "NOPE",
        "CANCEL",
        "STOP",
        "ABORT",
        "DISCARD",
        "NEVERMIND",
        "NEVER MIND",
        "NAHI",
        "NAHIN",
        "MAT KARO",
        "REHNE DO",
    }
)

_FORBIDDEN_ACTION_RE = re.compile(
    r"\b(?:delete|remove|erase|drop|wipe|destroy|purge|void)\b.{0,35}"
    r"\b(?:journal|entry|entries|invoice|invoices|bill|bills|account|accounts|"
    r"ledger|payment|payments|contact|contacts|workspace|all)\b|"
    r"\b(?:auto[- ]?post|post\s+directly|bypass\s+approval|force\s+post)\b|"
    r"\b(?:close|lock|unlock|reopen)\s+(?:the\s+)?"
    r"(?:accounting\s+|financial\s+|current\s+|last\s+|this\s+)?"
    r"(?:period|month|books|fiscal\s+year)\b",
    re.I,
)

_ACCOUNT_CREATE_RE = re.compile(
    r"\b(?:create|add|make|open|setup|set\s+up|new|banao|bana\s+do)\b.{0,45}"
    r"\b(?:accounts?|ledger\s+accounts?|coa|chart\s+of\s+accounts?)\b",
    re.I,
)
_REPORT_SEND_RE = re.compile(
    r"\b(?:send|email|mail|share|export|generate|bhej|bhejo|bhej\s+do)\b.{0,45}"
    r"\b(?:report|pdf|p&l|pnl|profit\s*(?:and|&)\s*loss|balance\s*sheet|statement|summary)\b|"
    r"\bgive\b.{0,30}\b(?:report|pdf)\b",
    re.I,
)
_CONTACT_CREATE_RE = re.compile(
    r"\b(?:create|add|new|register|save|banao|bana\s+do)\b.{0,30}"
    r"\b(?:customer|client|supplier|vendor|contact|party|borrower|lender)\b",
    re.I,
)
_JOURNAL_DRAFT_RE = re.compile(
    r"\b(?:create|make|draft|record|log|enter|book|pass)\b.{0,35}"
    r"\b(?:journal|jv|entry|loan\s+(?:given|received|taken)|expense\s+entry)\b",
    re.I,
)
_PAYMENT_DRAFT_RE = re.compile(
    r"\b(?:record|log|draft|create|enter)\b.{0,30}"
    r"\b(?:payment|receipt|paid|received)\b",
    re.I,
)
_REMINDER_SEND_RE = re.compile(
    r"\b(?:send|dispatch|shoot|post)\b.{0,35}\b(?:reminder|alert|follow[- ]?up|chase)\b",
    re.I,
)
_PROJECT_CREATE_RE = re.compile(
    r"\b(?:create|add|new|start)\b.{0,25}\b(?:project)\b",
    re.I,
)
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_AMOUNT_RE = re.compile(
    r"(?:PKR|USD|AED|SAR|GBP|EUR|RS\.?|\$)?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
    re.I,
)


def _fmt_money(amount: Decimal | str | int | float, currency: str) -> str:
    try:
        dec = Decimal(str(amount)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        dec = Decimal("0.00")
    return f"{currency} {dec:,.2f}"


def is_forbidden_action(message: str) -> bool:
    return bool(_FORBIDDEN_ACTION_RE.search((message or "").strip()))


def is_confirm_reply(message: str) -> bool:
    clean = re.sub(r"[.!?,]+$", "", (message or "").strip()).strip().upper()
    return clean in CONFIRM_WORDS


def is_cancel_reply(message: str) -> bool:
    clean = re.sub(r"[.!?,]+$", "", (message or "").strip()).strip().upper()
    return clean in CANCEL_WORDS


def load_pending_proposal(
    db: Session | None,
    bid: UUID,
    from_phone: str,
) -> dict[str, Any] | None:
    """Return the latest active, unresolved action proposal for (business_id, from_phone)."""
    if db is None or not from_phone:
        return None
    try:
        rows = (
            db.execute(
                text(
                    """
                    SELECT metadata_json, created_at
                    FROM app.whatsapp_messages
                    WHERE business_id = :bid
                      AND direction = 'inbound'
                      AND from_phone = :fp
                      AND created_at >= now() - interval '30 minutes'
                    ORDER BY created_at DESC
                    LIMIT 12
                    """
                ),
                {"bid": bid, "fp": from_phone},
            )
            .mappings()
            .all()
        )
    except Exception:
        return None

    resolved_ids: set[str] = set()
    now_utc = datetime.now(UTC)
    for r in rows:
        meta = r["metadata_json"]
        if isinstance(meta, str):
            try:
                meta = json.loads(meta)
            except ValueError:
                meta = {}
        if not isinstance(meta, dict):
            continue
        res_id = str(meta.get("resolved_proposal_id") or "").strip()
        if res_id:
            resolved_ids.add(res_id)
        prop = meta.get("pending_proposal")
        if isinstance(prop, dict):
            pid = str(prop.get("proposal_id") or "").strip()
            if not pid or pid in resolved_ids:
                continue
            exp_raw = str(prop.get("expires_at") or "").strip()
            if exp_raw:
                try:
                    exp_dt = datetime.fromisoformat(exp_raw)
                    if exp_dt.tzinfo is None:
                        exp_dt = exp_dt.replace(tzinfo=UTC)
                    if exp_dt < now_utc:
                        return None
                except ValueError:
                    pass
            return prop
    return None


def load_workspace_accounts(db: Session | None, bid: UUID) -> list[dict[str, Any]]:
    if db is None:
        return []
    try:
        rows = (
            db.execute(
                text(
                    """
                    SELECT id, code, name, kind, control, active
                    FROM app.accounts
                    WHERE business_id = :bid AND active = true
                    ORDER BY code ASC
                    LIMIT 150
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
                "code": str(r["code"]),
                "name": str(r["name"]),
                "kind": str(r["kind"]),
                "control": str(r["control"]) if r["control"] else None,
            }
            for r in rows
        ]
    except Exception:
        return []


def _infer_account_kind_and_control(
    text_blob: str,
) -> tuple[
    Literal["asset", "liability", "equity", "income", "expense"],
    Literal["ar", "ap", "loan_receivable", "loan_payable", "tax", "clearing"] | None,
]:
    low = (text_blob or "").lower()
    if any(
        w in low for w in ("loan receivable", "loan recieveable", "loans receivable", "loan given")
    ):
        return "asset", "loan_receivable"
    if any(w in low for w in ("loan payable", "loans payable", "loan taken", "bank loan")):
        return "liability", "loan_payable"
    if any(w in low for w in ("accounts receivable", "receivable", "recieveable", "debtors")):
        return "asset", "ar"
    if any(w in low for w in ("accounts payable", "payable", "creditors")):
        return "liability", "ap"
    if any(w in low for w in ("tax payable", "vat payable", "gst payable", "sales tax")):
        return "liability", "tax"
    if any(w in low for w in ("input tax", "tax receivable", "withholding tax asset")):
        return "asset", "tax"
    if "clearing" in low:
        return "asset", "clearing"
    if any(
        w in low
        for w in (
            "cash",
            "bank",
            "asset",
            "inventory",
            "prepaid",
            "equipment",
            "vehicle",
            "furniture",
            "deposit",
        )
    ):
        return "asset", None
    if any(
        w in low for w in ("liability", "accrued", "unearned", "deferred revenue", "credit card")
    ):
        return "liability", None
    if any(w in low for w in ("equity", "capital", "owner draw", "retained", "share")):
        return "equity", None
    if any(
        w in low for w in ("income", "revenue", "sales", "commission income", "interest income")
    ):
        return "income", None
    return "expense", None


def _base_code_for_account(kind: str, control: str | None) -> int:
    if control == "loan_receivable":
        return 1250
    if control == "ar":
        return 1150
    if control == "clearing":
        return 1090
    if control == "loan_payable":
        return 2250
    if control == "ap":
        return 2050
    if control == "tax":
        return 2150 if kind == "liability" else 1350
    return {
        "asset": 1300,
        "liability": 2300,
        "equity": 3100,
        "income": 4100,
        "expense": 5100,
    }.get(kind, 1300)


def allocate_free_account_codes(
    existing_codes: set[str],
    specs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Assign unique, valid account codes to any proposed account that lacks one."""
    taken_lower = {c.lower() for c in existing_codes if c}
    resolved: list[dict[str, Any]] = []
    for raw in specs[:10]:
        name = str(raw.get("name") or "").strip()[:120]
        if not name:
            continue
        raw_kind = str(raw.get("kind") or "").strip().lower()
        raw_ctrl = raw.get("control")
        ctrl_str = str(raw_ctrl).strip().lower() if raw_ctrl else None
        kind: str
        if raw_kind not in {"asset", "liability", "equity", "income", "expense"}:
            inferred_kind, inferred_ctrl = _infer_account_kind_and_control(name)
            kind = inferred_kind
            ctrl = (
                ctrl_str
                if ctrl_str in {"ar", "ap", "loan_receivable", "loan_payable", "tax", "clearing"}
                else inferred_ctrl
            )
        else:
            kind = raw_kind
            ctrl = (
                ctrl_str
                if ctrl_str in {"ar", "ap", "loan_receivable", "loan_payable", "tax", "clearing"}
                else None
            )

        # Ensure control is compatible with kind (enforce AccountCreate invariant)
        compat = {
            "ar": {"asset"},
            "ap": {"liability"},
            "loan_receivable": {"asset"},
            "loan_payable": {"liability"},
            "tax": {"asset", "liability"},
            "clearing": {"asset"},
        }
        if ctrl and kind not in compat.get(ctrl, set()):
            ctrl = None

        req_code = re.sub(r"[^A-Za-z0-9_.-]", "", str(raw.get("code") or "").strip())[:30]
        if req_code and req_code.lower() not in taken_lower:
            code = req_code
        else:
            base = _base_code_for_account(kind, ctrl)
            candidate = base
            while str(candidate).lower() in taken_lower:
                candidate += 1
            code = str(candidate)
        taken_lower.add(code.lower())
        resolved.append({"code": code, "name": name, "kind": kind, "control": ctrl})
    return resolved


def fallback_detect_action(
    message: str,
    known_parties: list[str],
    *,
    default_email: str = "",
) -> dict[str, Any] | None:
    """Deterministic fallback detector for workspace creation/sending commands."""
    clean = (message or "").strip()
    low = clean.lower()

    if _FORBIDDEN_ACTION_RE.search(clean):
        return {
            "action_type": "unsupported_action",
            "reason": (
                "For accounting safety, WhatsApp cannot delete posted ledger records, "
                "close accounting periods, or bypass Draft review to auto-post entries. "
                "Please use Credit Notes/Reversals or approve drafts inside Balanc."
            ),
        }

    # 1. Create Chart of Accounts (single or multiple, e.g. "create 2 accounts for loan receivable")
    if _ACCOUNT_CREATE_RE.search(clean):
        cnt_match = re.search(r"\b(\d{1,2})\s+(?:new\s+)?(?:ledger\s+)?accounts?\b", low)
        word_counts = {"two": 2, "three": 3, "four": 4, "five": 5}
        count = int(cnt_match.group(1)) if cnt_match else 1
        if not cnt_match:
            for w, n in word_counts.items():
                if re.search(rf"\b{w}\s+(?:new\s+)?(?:ledger\s+)?accounts?\b", low):
                    count = n
                    break
        count = max(1, min(10, count))
        kind, ctrl = _infer_account_kind_and_control(clean)

        # Extract topic after "for" / "named" / "called"
        topic = ""
        m_topic = re.search(
            r"\b(?:for|named|called|of)\s+(?:the\s+)?([A-Za-z0-9 &/'-]{2,80})",
            clean,
            re.I,
        )
        if m_topic:
            topic = m_topic.group(1).strip(" .?!,-")
            # Normalize common typo "recieveable" -> "Receivable"
            topic = re.sub(r"\brecieveable\b", "Receivable", topic, flags=re.I)
            topic = re.sub(r"\brecievable\b", "Receivable", topic, flags=re.I)
            topic = " ".join(w.capitalize() if w.islower() else w for w in topic.split())
        if not topic:
            topic = (
                "Loan Receivable"
                if ctrl == "loan_receivable"
                else ("Loan Payable" if ctrl == "loan_payable" else f"{kind.title()} Account")
            )

        # Check if explicit comma/"and"-separated names were provided (e.g. "named A and B")
        accounts: list[dict[str, Any]] = []
        if re.search(r"\b(?:named|called)\b", low) and (" and " in topic.lower() or "," in topic):
            parts = [p.strip() for p in re.split(r",|\band\b", topic, flags=re.I) if p.strip()]
            for p in parts[:10]:
                accounts.append({"name": p, "kind": kind, "control": ctrl})
        elif count > 1:
            for idx in range(1, count + 1):
                accounts.append({"name": f"{topic} {idx}", "kind": kind, "control": ctrl})
        else:
            accounts.append({"name": topic, "kind": kind, "control": ctrl})

        return {"action_type": "create_accounts", "accounts": accounts}

    # 2. Send visual report PDF on WhatsApp and/or Email
    if _REPORT_SEND_RE.search(clean):
        if any(w in low for w in ("balance sheet", "assets", "liabilities")):
            rtype = "balance-sheet"
        elif any(w in low for w in ("profit", "loss", "p&l", "pnl", "income statement")):
            rtype = "profit-loss"
        elif any(w in low for w in ("yearly", "annual", "year")):
            rtype = "yearly-summary"
        else:
            rtype = "monthly-summary"

        email_match = _EMAIL_RE.search(clean)
        wants_email = bool(email_match) or any(w in low for w in ("email", "mail", "gmail"))
        wants_wa = any(w in low for w in ("whatsapp", "here", "chat", "both")) or not wants_email
        delivery = (
            "both" if (wants_email and wants_wa) else ("email" if wants_email else "whatsapp")
        )
        return {
            "action_type": "send_report",
            "report_type": rtype,
            "delivery": delivery,
            "recipient_email": email_match.group(0)
            if email_match
            else (default_email if wants_email else ""),
        }

    # 3. Add contact (customer / supplier / lender / borrower)
    if _CONTACT_CREATE_RE.search(clean):
        roles: list[str] = []
        if any(w in low for w in ("customer", "client")):
            roles.append("customer")
        if any(w in low for w in ("supplier", "vendor")):
            roles.append("supplier")
        if "lender" in low:
            roles.append("lender")
        if "borrower" in low:
            roles.append("borrower")
        if not roles:
            roles = ["customer"]
        email_m = _EMAIL_RE.search(clean)
        name_clean = clean
        if email_m:
            name_clean = name_clean.replace(email_m.group(0), "")
        m_name = re.search(
            r"\b(?:customer|client|supplier|vendor|contact|party|borrower|lender)\b\s*"
            r"(?:named|called|:)?\s*([A-Za-z0-9 &.,'-]{2,80})",
            name_clean,
            re.I,
        )
        cname = m_name.group(1).strip(" .?!,-()") if m_name else ""
        cname = re.sub(r"\s+(?:with\s+)?(?:e-?mail|mail|phone)\s*$", "", cname, flags=re.I).strip(
            " .?!,-()"
        )
        return {
            "action_type": "create_contact",
            "name": cname,
            "roles": roles,
            "email": email_m.group(0) if email_m else "",
        }

    # 4. Send a reminder via WhatsApp / Slack / Email
    if _REMINDER_SEND_RE.search(clean):
        email_m = _EMAIL_RE.search(clean)
        channel: str = (
            "slack"
            if "slack" in low
            else (
                "email"
                if (email_m or "email" in low or "mail" in low)
                else ("whatsapp" if "whatsapp" in low else "auto")
            )
        )
        matched_party = next((p for p in known_parties if len(p) >= 3 and p.lower() in low), "")
        return {
            "action_type": "send_reminder",
            "channel": channel,
            "recipient_email": email_m.group(0) if email_m else "",
            "recipient_key": email_m.group(0) if email_m else (matched_party or "finance-team"),
            "target_label": clean[:140],
            "custom_message": clean[:400],
        }

    # 5. Create project
    if _PROJECT_CREATE_RE.search(clean):
        matched_party = next((p for p in known_parties if len(p) >= 3 and p.lower() in low), "")
        m_proj = re.search(
            r"\bproject\s+(?:named|called)?\s*([A-Za-z0-9 &.,'-]{2,80}?)(?:\s+for\b|$)",
            clean,
            re.I,
        )
        return {
            "action_type": "create_project",
            "project_name": m_proj.group(1).strip(" .?!,-") if m_proj else "",
            "customer_name": matched_party,
        }

    # 6. Draft journal entry or payment/receipt draft
    if _JOURNAL_DRAFT_RE.search(clean) or _PAYMENT_DRAFT_RE.search(clean):
        amt = ""
        for m in _AMOUNT_RE.finditer(clean):
            raw = m.group(1).replace(",", "")
            try:
                if Decimal(raw) > 0:
                    amt = raw
                    break
            except InvalidOperation:
                continue
        if _PAYMENT_DRAFT_RE.search(clean) and not _JOURNAL_DRAFT_RE.search(clean):
            direction = (
                "receipt"
                if any(w in low for w in ("receipt", "received", "from customer", "paid us"))
                else "payment"
            )
            matched_party = next((p for p in known_parties if len(p) >= 3 and p.lower() in low), "")
            return {
                "action_type": "create_payment_draft",
                "direction": direction,
                "party_name": matched_party,
                "amount": amt,
                "memo": clean[:240],
            }
        dr_hint = ""
        cr_hint = ""
        m_dr = re.search(
            r"\bdebit\s+([A-Za-z0-9 &/'-]{2,60}?)"
            r"(?:\s+(?:PKR|USD|AED|SAR|GBP|EUR|RS\.?|\$)?\s*[0-9]|\s+credit\b|$)",
            clean,
            re.I,
        )
        m_cr = re.search(
            r"\bcredit\s+([A-Za-z0-9 &/'-]{2,60}?)"
            r"(?:\s+(?:PKR|USD|AED|SAR|GBP|EUR|RS\.?|\$)?\s*[0-9]|$)",
            clean,
            re.I,
        )
        if m_dr:
            dr_hint = m_dr.group(1).strip(" .,-:")
        if m_cr:
            cr_hint = m_cr.group(1).strip(" .,-:")
        if not dr_hint and not cr_hint and "loan" in low:
            if any(w in low for w in ("loan taken", "loan received", "borrowed")):
                dr_hint = "cash"
                cr_hint = "loan payable"
            else:
                dr_hint = "loan receivable"
                cr_hint = "cash"
        return {
            "action_type": "create_journal_draft",
            "amount": amt,
            "memo": clean[:240],
            "debit_account_hint": dr_hint,
            "credit_account_hint": cr_hint,
        }

    return None


def _find_account_by_hint(
    accounts: list[dict[str, Any]],
    hint: str,
    *,
    preferred_kinds: tuple[str, ...] = (),
    preferred_controls: tuple[str, ...] = (),
) -> dict[str, Any] | None:
    low = (hint or "").strip().lower()
    if low:
        for a in accounts:
            if a["code"].lower() == low or a["name"].lower() == low:
                return a
        for a in accounts:
            if low in a["name"].lower() or a["name"].lower() in low:
                return a
        # Token overlap match
        tokens = [t for t in re.split(r"[^a-z0-9]+", low) if len(t) >= 3]
        if tokens:
            scored = sorted(
                accounts,
                key=lambda a: sum(1 for t in tokens if t in a["name"].lower()),
                reverse=True,
            )
            if scored and sum(1 for t in tokens if t in scored[0]["name"].lower()) > 0:
                return scored[0]
    if preferred_controls:
        for ctrl in preferred_controls:
            for a in accounts:
                if a.get("control") == ctrl:
                    return a
    if preferred_kinds:
        for k in preferred_kinds:
            for a in accounts:
                if a["kind"] == k and not a.get("control"):
                    return a
            for a in accounts:
                if a["kind"] == k:
                    return a
    return None


def _match_party_record(
    db: Session | None,
    bid: UUID,
    raw_name: str,
    expected_role: str | None = None,
) -> dict[str, Any] | None:
    cleaned = (raw_name or "").strip()
    if db is None or not cleaned:
        return None
    try:
        rows = (
            db.execute(
                text(
                    """
                    SELECT id, name, email, roles
                    FROM app.parties
                    WHERE business_id = :bid AND active = true
                    ORDER BY name ASC
                    LIMIT 200
                    """
                ),
                {"bid": bid},
            )
            .mappings()
            .all()
        )
    except Exception:
        return None
    low = cleaned.lower()
    for r in rows:
        name = str(r["name"] or "")
        roles = r["roles"] if isinstance(r["roles"], list) else []
        if name.lower() == low and (not expected_role or expected_role in roles):
            return {"id": str(r["id"]), "name": name, "email": r["email"], "roles": roles}
    for r in rows:
        name = str(r["name"] or "")
        roles = r["roles"] if isinstance(r["roles"], list) else []
        if (not expected_role or expected_role in roles) and (
            low in name.lower() or name.lower() in low
        ):
            return {"id": str(r["id"]), "name": name, "email": r["email"], "roles": roles}
    return None


def prepare_action_proposal(
    *,
    db: Session,
    settings: Settings,
    actor_principal: Principal,
    business_id: UUID,
    business_name: str,
    currency: str,
    today: date,
    start_date: date,
    end_date: date,
    period_label: str,
    action_spec: dict[str, Any],
    previous_proposal_id: str = "",
) -> dict[str, Any]:
    """Validate an action spec against real workspace rules & build a 2-step YES preview card."""
    _verify_rls_scope(db, business_id)
    action_type = str(action_spec.get("action_type") or "").strip()
    if action_type not in VALID_ACTION_TYPES:
        return {
            "reply_text": (
                "I couldn't tell which workspace action you wanted. Try:\n"
                '- "Create 2 accounts for Loan Receivable"\n'
                '- "Send me the Profit & Loss PDF report"\n'
                '- "Add customer Acme Motors"\n'
                '- "Create draft invoice for <Customer> for 25000 consulting"'
            ),
            "result_intent": "action_needs_info",
            "result_status": "needs_info",
            "extra_meta": (
                {"resolved_proposal_id": previous_proposal_id} if previous_proposal_id else {}
            ),
        }

    if action_type == "unsupported_action":
        reason = str(
            action_spec.get("reason")
            or "For accounting safety, WhatsApp cannot delete posted records, close periods, "
            "or auto-post ledger entries without review in Balanc."
        )
        return {
            "reply_text": f"*Action Blocked (Accounting Guardrail)*\n{reason}",
            "result_intent": "action_blocked_policy",
            "result_status": "rejected_policy",
            "extra_meta": (
                {"resolved_proposal_id": previous_proposal_id} if previous_proposal_id else {}
            ),
        }

    # Check RBAC upfront so unauthorized users never see a misleading confirmation prompt
    try:
        if action_type == "create_accounts":
            authorize(db, actor_principal, business_id, {"owner", "accountant"})
        elif action_type == "send_report":
            authorize(db, actor_principal, business_id)
        else:
            authorize(db, actor_principal, business_id, {"owner", "accountant", "bookkeeper"})
    except DomainError as exc:
        return {
            "reply_text": f"Cannot perform this action: {exc.message}",
            "result_intent": "action_denied",
            "result_status": "rejected_policy",
            "extra_meta": (
                {"resolved_proposal_id": previous_proposal_id} if previous_proposal_id else {}
            ),
        }

    proposal_id = uuid4().hex[:12]
    expires_at = (datetime.now(UTC) + timedelta(minutes=PROPOSAL_TTL_MINUTES)).isoformat()
    validated_payload: dict[str, Any] = {}
    preview_lines: list[str] = []

    if action_type == "create_accounts":
        raw_accounts = action_spec.get("accounts")
        if not isinstance(raw_accounts, list) or not raw_accounts:
            return {
                "reply_text": (
                    "Tell me the account name(s) and type to create.\n"
                    'Example: `"Create 2 accounts for Loan Receivable"` or '
                    '`"Create expense account Office Internet"`'
                ),
                "result_intent": "action_needs_info",
                "result_status": "needs_info",
            }
        existing_accts = load_workspace_accounts(db, business_id)
        existing_codes = {a["code"] for a in existing_accts}
        allocated = allocate_free_account_codes(existing_codes, raw_accounts)
        if not allocated:
            return {
                "reply_text": "Please include at least one valid account name to create.",
                "result_intent": "action_needs_info",
                "result_status": "needs_info",
            }
        # Validate every proposed account against AccountCreate schema
        for acc in allocated:
            AccountCreate.model_validate(acc)
        validated_payload = {"accounts": allocated}
        title = (
            f"Create {len(allocated)} Account"
            if len(allocated) == 1
            else f"Create {len(allocated)} Accounts"
        )
        preview_lines.append(f"*Confirm Action — {title} ({business_name})*")
        for acc in allocated:
            ctrl_txt = f", `{acc['control']}`" if acc.get("control") else ""
            preview_lines.append(f"- *{acc['code']}* · {acc['name']} (`{acc['kind']}`{ctrl_txt})")

    elif action_type == "send_report":
        raw_rtype = str(action_spec.get("report_type") or "monthly-summary").strip().lower()
        if raw_rtype not in {"profit-loss", "balance-sheet", "monthly-summary", "yearly-summary"}:
            raw_rtype = "monthly-summary"
        raw_del = str(action_spec.get("delivery") or "whatsapp").strip().lower()
        if raw_del not in {"whatsapp", "email", "both"}:
            raw_del = "whatsapp"
        actor_email = str(
            getattr(getattr(actor_principal, "user", None), "email", "") or ""
        ).strip()
        rec_email = str(action_spec.get("recipient_email") or "").strip() or (
            actor_email if raw_del in {"email", "both"} else ""
        )
        if raw_del in {"email", "both"} and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", rec_email):
            return {
                "reply_text": (
                    "Please provide a valid email address to send the report to, "
                    'or say `"Send the report on WhatsApp"`.'
                ),
                "result_intent": "action_needs_info",
                "result_status": "needs_info",
            }
        report_start = (
            date(end_date.year, 1, 1)
            if raw_rtype in {"yearly-summary", "monthly-summary"}
            and start_date.month == end_date.month
            else start_date
        )
        validated_payload = {
            "report_type": raw_rtype,
            "delivery": raw_del,
            "recipient_email": rec_email,
            "start_date": report_start.isoformat(),
            "end_date": end_date.isoformat(),
            "period_label": period_label,
        }
        nice_type = raw_rtype.replace("-", " ").title()
        dest_txt = (
            "PDF right here on WhatsApp"
            if raw_del == "whatsapp"
            else (
                f"Email with PDF charts to {rec_email}"
                if raw_del == "email"
                else f"PDF on WhatsApp + Email to {rec_email}"
            )
        )
        preview_lines.extend(
            [
                f"*Confirm Action — Send {nice_type} Report*",
                f"- Workspace: {business_name} ({currency})",
                f"- Period: {report_start.isoformat()} to {end_date.isoformat()}",
                f"- Delivery: {dest_txt}",
            ]
        )

    elif action_type == "create_contact":
        cname = str(action_spec.get("name") or "").strip()[:160]
        raw_roles = action_spec.get("roles")
        valid_roles = [
            str(r).strip().lower()
            for r in (raw_roles if isinstance(raw_roles, list) else ["customer"])
            if str(r).strip().lower() in {"customer", "supplier", "lender", "borrower"}
        ] or ["customer"]
        cemail = str(action_spec.get("email") or "").strip()[:254]
        if not cname:
            return {
                "reply_text": (
                    "Please include the contact's name and role.\n"
                    'Example: `"Add customer Acme Motors (billing@acme.com)"` or '
                    '`"Add supplier K-Electric"`'
                ),
                "result_intent": "action_needs_info",
                "result_status": "needs_info",
            }
        existing = _match_party_record(db, business_id, cname)
        if existing and existing["name"].lower() == cname.lower():
            return {
                "reply_text": (
                    f"Contact *{existing['name']}* already exists in {business_name} "
                    f"(roles: {', '.join(existing['roles'])})."
                ),
                "result_intent": "action_duplicate",
                "result_status": "already_exists",
            }
        validated_payload = {
            "name": cname,
            "roles": sorted(set(valid_roles)),
            "email": cemail if (cemail and "@" in cemail) else "",
        }
        preview_lines.extend(
            [
                f"*Confirm Action — Add Contact ({business_name})*",
                f"- Name: *{cname}*",
                f"- Role(s): {', '.join(validated_payload['roles'])}",
                *([f"- Email: {validated_payload['email']}"] if validated_payload["email"] else []),
            ]
        )

    elif action_type == "create_draft":
        raw_kind = str(action_spec.get("kind") or "invoice").strip().lower()
        kind: Literal["invoice", "bill"] = "bill" if raw_kind == "bill" else "invoice"
        raw_party = str(action_spec.get("party_name") or "").strip()
        raw_amt = str(action_spec.get("amount") or "").replace(",", "").strip()
        raw_desc = str(action_spec.get("description") or "").strip() or (
            "WhatsApp draft invoice" if kind == "invoice" else "WhatsApp draft bill"
        )
        try:
            due_days = max(0, min(180, int(action_spec.get("due_days") or 14)))
        except (TypeError, ValueError):
            due_days = 14
        try:
            amt_dec = Decimal(raw_amt).quantize(Decimal("0.01")) if raw_amt else Decimal("0")
        except InvalidOperation:
            amt_dec = Decimal("0")
        if not raw_party or amt_dec <= Decimal("0"):
            return {
                "reply_text": (
                    "To prepare a reviewable draft, include both the contact name and amount.\n"
                    'Example: `"Create draft invoice for Balanc Test Customer LLC '
                    'for 25000 consulting"`'
                ),
                "result_intent": "draft_create_needs_info",
                "result_status": "needs_info",
            }
        role = "customer" if kind == "invoice" else "supplier"
        matched = _match_party_record(db, business_id, raw_party, role)
        party_name = matched["name"] if matched else raw_party[:160]
        due_dt = (today + timedelta(days=due_days)).isoformat()
        validated_payload = {
            "kind": kind,
            "party_name": party_name,
            "amount": f"{amt_dec:.2f}",
            "description": raw_desc[:240],
            "due_date": due_dt,
            "due_days": due_days,
        }
        lbl = "Draft Invoice" if kind == "invoice" else "Draft Supplier Bill"
        role_lbl = "Customer" if kind == "invoice" else "Supplier"
        preview_lines.extend(
            [
                f"*Confirm Action — Create {lbl} (Pending Review)*",
                f"- {role_lbl}: *{party_name}*",
                f"- Amount: *{_fmt_money(amt_dec, currency)}*",
                f"- Description: {raw_desc[:120]}",
                f"- Due date: {due_dt}",
                "- _Lands in Draft review (/drafts) — never auto-posted._",
            ]
        )

    elif action_type in {"create_journal_draft", "create_payment_draft"}:
        accounts = load_workspace_accounts(db, business_id)
        if len(accounts) < 2:
            return {
                "reply_text": (
                    "Your workspace needs at least 2 active accounts in Chart of Accounts "
                    "before creating a draft journal."
                ),
                "result_intent": "action_needs_info",
                "result_status": "needs_info",
            }
        raw_amt = str(action_spec.get("amount") or "").replace(",", "").strip()
        try:
            amt_dec = Decimal(raw_amt).quantize(Decimal("0.01")) if raw_amt else Decimal("0")
        except InvalidOperation:
            amt_dec = Decimal("0")
        if amt_dec <= Decimal("0"):
            return {
                "reply_text": (
                    "Please include a positive amount for the draft entry.\n"
                    'Example: `"Record 50,000 loan given to Ali"` or '
                    '`"Record receipt of 2,000 from Balanc Test Customer LLC"`'
                ),
                "result_intent": "action_needs_info",
                "result_status": "needs_info",
            }
        memo = str(action_spec.get("memo") or "").strip()[:300]
        if action_type == "create_payment_draft":
            direction = str(action_spec.get("direction") or "payment").strip().lower()
            party_name = str(action_spec.get("party_name") or "").strip()
            cash_acc = _find_account_by_hint(
                accounts,
                str(action_spec.get("bank_account_hint") or "cash"),
                preferred_kinds=("asset",),
            )
            if direction == "receipt":
                dr_acc = cash_acc
                cr_acc = _find_account_by_hint(
                    accounts,
                    "accounts receivable",
                    preferred_controls=("ar",),
                    preferred_kinds=("asset",),
                )
                memo = memo or f"Draft customer receipt from {party_name or 'Customer'}"
            else:
                dr_acc = _find_account_by_hint(
                    accounts,
                    "accounts payable",
                    preferred_controls=("ap",),
                    preferred_kinds=("liability",),
                )
                cr_acc = cash_acc
                memo = memo or f"Draft supplier payment to {party_name or 'Supplier'}"
        else:
            dr_hint = str(action_spec.get("debit_account_hint") or "").strip()
            cr_hint = str(action_spec.get("credit_account_hint") or "").strip()
            dr_acc = _find_account_by_hint(
                accounts,
                dr_hint,
                preferred_controls=("loan_receivable",) if "loan" in dr_hint.lower() else (),
                preferred_kinds=("asset", "expense"),
            )
            cr_acc = _find_account_by_hint(
                accounts,
                cr_hint or "cash",
                preferred_controls=("loan_payable",) if "loan" in cr_hint.lower() else (),
                preferred_kinds=("asset", "liability", "income"),
            )
            memo = memo or "WhatsApp draft journal entry"

        if dr_acc is None or cr_acc is None or dr_acc["id"] == cr_acc["id"]:
            return {
                "reply_text": (
                    "I couldn't uniquely match both the debit and credit accounts in your "
                    "Chart of Accounts. Please name both accounts (e.g. "
                    '`"Draft journal debit Loan Receivable 50000 credit Cash 50000"`).'
                ),
                "result_intent": "action_needs_info",
                "result_status": "needs_info",
            }
        validated_payload = {
            "accounting_date": today.isoformat(),
            "memo": f"[WhatsApp Draft] {memo}"[:400],
            "amount": f"{amt_dec:.2f}",
            "debit_account": dr_acc,
            "credit_account": cr_acc,
        }
        kind_lbl = (
            "Draft Receipt/Payment Journal"
            if action_type == "create_payment_draft"
            else "Draft Journal Entry"
        )
        preview_lines.extend(
            [
                f"*Confirm Action — {kind_lbl} (Unposted Draft)*",
                f"- Date: {today.isoformat()}",
                f"- Debit: *{dr_acc['code']} {dr_acc['name']}* — {_fmt_money(amt_dec, currency)}",
                f"- Credit: *{cr_acc['code']} {cr_acc['name']}* — {_fmt_money(amt_dec, currency)}",
                f"- Memo: {memo[:120]}",
                "- _Saved as status=draft — requires approval/posting in Balanc._",
            ]
        )

    elif action_type == "send_reminder":
        ch = str(action_spec.get("channel") or "auto").strip().lower()
        if ch not in {"auto", "whatsapp", "slack", "email"}:
            ch = "auto"
        rkey = str(action_spec.get("recipient_key") or "finance-team").strip()[:120]
        remail = str(action_spec.get("recipient_email") or "").strip()[:254]
        tlabel = str(action_spec.get("target_label") or "Workspace follow-up").strip()[:160]
        cmsg = str(action_spec.get("custom_message") or tlabel).strip()[:400]
        validated_payload = {
            "channel": ch,
            "recipient_key": rkey,
            "recipient_email": remail,
            "target_label": tlabel,
            "custom_message": cmsg,
        }
        preview_lines.extend(
            [
                f"*Confirm Action — Send Reminder ({ch.upper()})*",
                f"- Recipient: *{remail or rkey}*",
                f"- Subject: {tlabel[:100]}",
                f"- Message: {cmsg[:180]}",
            ]
        )

    elif action_type == "create_project":
        pname = str(action_spec.get("project_name") or "").strip()[:120]
        cname = str(action_spec.get("customer_name") or "").strip()
        if not pname or not cname:
            return {
                "reply_text": (
                    "Please specify both the project name and existing customer name.\n"
                    'Example: `"Create project Engine Overhaul for Balanc Test Customer LLC"`'
                ),
                "result_intent": "action_needs_info",
                "result_status": "needs_info",
            }
        cust = _match_party_record(db, business_id, cname, "customer")
        if cust is None:
            return {
                "reply_text": (
                    f"No active customer matching *{cname}* was found. "
                    f'First add them with `"Add customer {cname}"`.'
                ),
                "result_intent": "action_needs_info",
                "result_status": "needs_info",
            }
        validated_payload = {
            "project_name": pname,
            "customer_id": cust["id"],
            "customer_name": cust["name"],
        }
        preview_lines.extend(
            [
                f"*Confirm Action — Create Project ({business_name})*",
                f"- Project: *{pname}*",
                f"- Customer: *{cust['name']}*",
            ]
        )

    proposal: dict[str, Any] = {
        "proposal_id": proposal_id,
        "action_type": action_type,
        "payload": validated_payload,
        "expires_at": expires_at,
    }
    preview_lines.append("")
    preview_lines.append("Reply *YES* to confirm, *NO* to cancel, or tell me what to change.")
    extra_meta: dict[str, Any] = {"pending_proposal": proposal}
    if previous_proposal_id:
        extra_meta["resolved_proposal_id"] = previous_proposal_id
    return {
        "reply_text": "\n".join(preview_lines)[:1500],
        "result_intent": "action_confirmation_pending",
        "result_status": "awaiting_confirmation",
        "extra_meta": extra_meta,
    }


def execute_confirmed_proposal(
    *,
    db: Session,
    settings: Settings,
    actor_principal: Principal,
    business_id: UUID,
    business_name: str,
    currency: str,
    basis: str,
    today: date,
    from_phone: str,
    proposal: dict[str, Any],
) -> dict[str, Any]:
    """Execute a previously validated proposal after explicit user YES confirmation."""
    _verify_rls_scope(db, business_id)
    uid = actor_principal.user.id
    proposal_id = str(proposal.get("proposal_id") or "")
    action_type = str(proposal.get("action_type") or "")
    raw_payload = proposal.get("payload")
    payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}

    base_meta: dict[str, Any] = {
        "resolved_proposal_id": proposal_id,
        "proposal_outcome": "executed",
        "action_type": action_type,
    }

    try:
        if action_type == "create_accounts":
            authorize(db, actor_principal, business_id, {"owner", "accountant"})
            get_business(db, business_id, lock=True)
            specs = payload.get("accounts") or []
            if not specs:
                raise DomainError("ERR_VALIDATION", "No accounts found in confirmation.", 422)
            validated = [AccountCreate.model_validate(a) for a in specs]
            wanted = [a.code.lower() for a in validated]
            taken = sorted(
                db.scalars(
                    select(Account.code).where(
                        Account.business_id == business_id,
                        func.lower(Account.code).in_(wanted),
                    )
                )
            )
            if taken:
                raise DomainError(
                    "ERR_ACCOUNT_CODE_TAKEN",
                    "These codes were taken before confirmation: " + ", ".join(taken),
                    409,
                )
            created_ids: list[str] = []
            lines: list[str] = []
            for item in validated:
                account = Account(business_id=business_id, **item.model_dump())
                db.add(account)
                db.flush()
                record(db, uid, "account.created", business_id, account.id)
                created_ids.append(str(account.id))
                ctrl_txt = f" · `{item.control}`" if item.control else ""
                lines.append(f"- *{item.code}* {item.name} (`{item.kind}`{ctrl_txt})")
            return {
                "reply_text": (
                    f"*Created {len(created_ids)} Account(s) in {business_name}*\n"
                    + "\n".join(lines)
                    + "\n\nVisible now under *Accounts* in Balanc."
                ),
                "result_intent": "accounts_created",
                "result_status": "processed",
                "out_entity_type": "account",
                "out_entity_id": created_ids[0],
                "extra_meta": {**base_meta, "created_account_ids": created_ids},
            }

        if action_type == "send_report":
            authorize(db, actor_principal, business_id)
            rtype_raw = str(payload.get("report_type") or "monthly-summary")
            rtype: Literal["profit-loss", "balance-sheet", "monthly-summary", "yearly-summary"] = (
                rtype_raw  # type: ignore[assignment]
                if rtype_raw
                in {"profit-loss", "balance-sheet", "monthly-summary", "yearly-summary"}
                else "monthly-summary"
            )
            delivery = str(payload.get("delivery") or "whatsapp")
            rec_email = str(payload.get("recipient_email") or "").strip()
            s_dt = date.fromisoformat(
                str(payload.get("start_date") or today.replace(day=1).isoformat())[:10]
            )
            e_dt = date.fromisoformat(str(payload.get("end_date") or today.isoformat())[:10])
            basis_lit: Literal["cash", "accrual"] = "cash" if basis == "cash" else "accrual"

            pdf_built = report_visuals.build_financial_visual_export(
                db,
                settings,
                business_id,
                report_type=rtype,
                start=s_dt,
                end=e_dt,
                basis=basis_lit,
                fmt="pdf",
                theme="light",
            )
            pdf_bytes = bytes(pdf_built["bytes"])
            pdf_name = str(pdf_built["filename"])
            nice_title = rtype.replace("-", " ").title()
            delivery_notes: list[str] = []

            if delivery in {"whatsapp", "both"}:
                conn = _load_workspace_channel_config(db, settings, business_id)
                caption_txt = (
                    f"{business_name} — {nice_title} ({s_dt.isoformat()} to {e_dt.isoformat()})"
                )
                _doc_mid, doc_meta = _send_whatsapp_cloud_document(
                    settings,
                    from_phone,
                    filename=pdf_name,
                    file_bytes=pdf_bytes,
                    mime_type="application/pdf",
                    caption=caption_txt,
                    override_token=str(conn.get("whatsapp_access_token") or ""),
                    override_phone_id=str(conn.get("whatsapp_phone_number_id") or ""),
                )
                if doc_meta.get("mode") == "whatsapp_document_failed":
                    err_note = str(doc_meta.get("note") or "check Meta WhatsApp setup")
                    if delivery == "whatsapp":
                        raise DomainError(
                            "ERR_WHATSAPP_DOCUMENT_FAILED",
                            f"Could not send WhatsApp PDF: {err_note}",
                            502,
                        )
                    delivery_notes.append(f"- WhatsApp PDF failed ({err_note})")
                else:
                    delivery_notes.append(f"- WhatsApp PDF sent: *{pdf_name}*")

            if delivery in {"email", "both"} and rec_email:
                if is_email_suppressed(db, rec_email):
                    raise DomainError(
                        "ERR_EMAIL_DELIVERY_FAILED",
                        f"Cannot email {rec_email}: address is suppressed.",
                        502,
                    )
                html_built = report_visuals.build_financial_visual_export(
                    db,
                    settings,
                    business_id,
                    report_type=rtype,
                    start=s_dt,
                    end=e_dt,
                    basis=basis_lit,
                    fmt="html",
                    theme="light",
                )
                email_summary = (
                    f"{business_name} {nice_title} "
                    f"({s_dt.isoformat()} to {e_dt.isoformat()}). PDF attached."
                )
                ok, prov, errs = deliver_workspace_email(
                    settings,
                    rec_email,
                    f"{business_name} — Visual {nice_title} ({e_dt.isoformat()})",
                    email_summary,
                    tag="whatsapp_visual_report",
                    html_body=bytes(html_built["bytes"]).decode("utf-8"),
                    attachments=[(pdf_name, pdf_bytes, "application/pdf")],
                )
                if not ok:
                    raise DomainError(
                        "ERR_EMAIL_DELIVERY_FAILED",
                        f"Could not email {rec_email}: {format_mail_error_for_user(errs)}",
                        502,
                    )
                delivery_notes.append(f"- Emailed with PDF charts to *{rec_email}* (via {prov})")

            record(db, uid, "whatsapp.report_sent", business_id)
            return {
                "reply_text": (
                    f"*{nice_title} Report Sent ({business_name})*\n"
                    f"- Period: {s_dt.isoformat()} to {e_dt.isoformat()}\n"
                    + "\n".join(delivery_notes)
                ),
                "result_intent": "report_sent",
                "result_status": "processed",
                "extra_meta": {**base_meta, "report_type": rtype, "delivery": delivery},
            }

        if action_type == "create_contact":
            party = trade_service.create_party(
                db,
                actor_principal,
                business_id,
                PartyCreate(
                    name=str(payload["name"]),
                    email=str(payload["email"]) if payload.get("email") else None,
                    roles=payload["roles"],
                ),
            )
            return {
                "reply_text": (
                    f"*Contact Added to {business_name}*\n"
                    f"- Name: *{party.name}*\n"
                    f"- Role(s): {', '.join(party.roles)}"
                    + (f"\n- Email: {party.email}" if party.email else "")
                    + "\n\nVisible now under *Contacts* in Balanc."
                ),
                "result_intent": "contact_created",
                "result_status": "processed",
                "out_entity_type": "party",
                "out_entity_id": str(party.id),
                "extra_meta": {**base_meta, "party_id": str(party.id)},
            }

        if action_type == "create_draft":
            authorize(db, actor_principal, business_id, {"owner", "accountant", "bookkeeper"})
            kind: Literal["invoice", "bill"] = (
                "bill" if str(payload.get("kind")) == "bill" else "invoice"
            )
            party_name = str(payload["party_name"])
            amount_dec = Decimal(str(payload["amount"])).quantize(Decimal("0.01"))
            due_date = date.fromisoformat(str(payload["due_date"])[:10])
            desc = str(payload.get("description") or "WhatsApp draft")[:240]
            prefix = "WA-INV" if kind == "invoice" else "WA-BILL"
            doc_number = f"{prefix}-{uuid4().hex[:6].upper()}"
            draft_id = _insert_document_create_draft(
                db=db,
                business_id=business_id,
                actor_id=uid,
                kind=kind,
                number=doc_number,
                party_name=party_name,
                accounting_date=today,
                due_date=due_date,
                total_amount=amount_dec,
                description=desc,
                idempotency_key=f"wa-draft-{proposal_id}",
            )
            record(db, uid, "whatsapp.draft_created", business_id, draft_id)
            label = "Invoice" if kind == "invoice" else "Supplier Bill"
            role_lbl = "Customer" if kind == "invoice" else "Supplier"
            return {
                "reply_text": (
                    f"*Draft {label} Created (Pending Review)*\n"
                    f"- Number: {doc_number}\n"
                    f"- {role_lbl}: {party_name}\n"
                    f"- Amount: {_fmt_money(amount_dec, currency)}\n"
                    f"- Description: {desc[:120]}\n"
                    f"- Due date: {due_date.isoformat()}\n\n"
                    "Review & approve in Balanc -> *Draft review (/drafts)*. "
                    "Nothing is posted to the ledger until you approve it."
                ),
                "result_intent": f"draft_{kind}_created",
                "result_status": "processed",
                "out_entity_type": "source_draft",
                "out_entity_id": str(draft_id),
                "extra_meta": {**base_meta, "source_draft_id": str(draft_id), "draft_kind": kind},
            }

        if action_type in {"create_journal_draft", "create_payment_draft"}:
            amt_str = f"{Decimal(str(payload['amount'])).quantize(Decimal('0.01')):.2f}"
            dr_acc = payload["debit_account"]
            cr_acc = payload["credit_account"]
            acc_date = date.fromisoformat(
                str(payload.get("accounting_date") or today.isoformat())[:10]
            )
            draft_journal = accounting_drafts.create(
                db,
                actor_principal,
                business_id,
                DraftCreate(
                    accounting_date=acc_date,
                    memo=str(payload.get("memo") or "[WhatsApp Draft]"),
                    currency=currency,
                    lines=[
                        LineCreate(account_id=UUID(str(dr_acc["id"])), debit=amt_str, credit="0"),
                        LineCreate(account_id=UUID(str(cr_acc["id"])), debit="0", credit=amt_str),
                    ],
                ),
            )
            dr_lbl = f"*{dr_acc['code']} {dr_acc['name']}* — {_fmt_money(amt_str, currency)}"
            cr_lbl = f"*{cr_acc['code']} {cr_acc['name']}* — {_fmt_money(amt_str, currency)}"
            return {
                "reply_text": (
                    f"*Balanced Draft Journal Created ({business_name})*\n"
                    f"- Reference: `{str(draft_journal.id)[:8]}` (status: `draft`)\n"
                    f"- Debit: {dr_lbl}\n"
                    f"- Credit: {cr_lbl}\n\n"
                    "Review & post in Balanc -> *General ledger*. Nothing is posted until approved."
                ),
                "result_intent": "journal_draft_created",
                "result_status": "processed",
                "out_entity_type": "journal",
                "out_entity_id": str(draft_journal.id),
                "extra_meta": {**base_meta, "journal_draft_id": str(draft_journal.id)},
            }

        if action_type == "send_reminder":
            ch_raw = str(payload.get("channel") or "auto")
            ch_lit: Literal["auto", "whatsapp", "slack", "email"] = (
                ch_raw  # type: ignore[assignment]
                if ch_raw in {"auto", "whatsapp", "slack", "email"}
                else "auto"
            )
            res = dispatch_multichannel_reminder(
                business_id=business_id,
                payload=ReminderDispatchInput(
                    target_kind="bill",
                    target_label=str(payload.get("target_label") or "Follow-up")[:160],
                    recipient_key=str(payload.get("recipient_key") or "finance-team")[:120],
                    recipient_email=str(payload.get("recipient_email") or "")[:254],
                    channel=ch_lit,
                    custom_message=str(payload.get("custom_message") or "")[:400],
                    idempotency_key=f"wa-rem-{proposal_id}",
                ),
                user=actor_principal,
                db=db,
                settings=settings,
            )
            return {
                "reply_text": (
                    f"*Reminder Sent ({str(res['channel']).upper()})*\n"
                    f"- Destination: {res['destination']}\n"
                    f"- Status: {res['status']}"
                ),
                "result_intent": "reminder_sent",
                "result_status": "processed",
                "extra_meta": {**base_meta, "reminder_id": res["id"], "channel": res["channel"]},
            }

        if action_type == "create_project":
            authorize(db, actor_principal, business_id, {"owner", "accountant", "bookkeeper"})
            proj = projects_service.create_project(
                db,
                actor_principal,
                business_id,
                projects_service.ProjectCreate(
                    name=str(payload["project_name"]),
                    customer_id=UUID(str(payload["customer_id"])),
                ),
            )
            return {
                "reply_text": (
                    f"*Project Created in {business_name}*\n"
                    f"- Project: *{proj['name']}*\n"
                    f"- Customer: *{payload.get('customer_name', '')}*\n\n"
                    "Visible now under *Projects* in Balanc."
                ),
                "result_intent": "project_created",
                "result_status": "processed",
                "out_entity_type": "project",
                "out_entity_id": str(proj["id"]),
                "extra_meta": {**base_meta, "project_id": str(proj["id"])},
            }

        return {
            "reply_text": f"Unsupported action type: `{action_type}`.",
            "result_intent": "action_failed",
            "result_status": "failed",
            "extra_meta": {**base_meta, "proposal_outcome": "failed"},
        }
    except DomainError as exc:
        return {
            "reply_text": f"*Could not complete action:* {exc.message}",
            "result_intent": "action_failed",
            "result_status": "failed",
            "extra_meta": {**base_meta, "proposal_outcome": "failed", "error_code": exc.code},
        }
    except Exception as exc:
        logger.warning(
            "whatsapp.action_execution_failed type=%s err=%s", action_type, str(exc)[:180]
        )
        return {
            "reply_text": f"*Could not complete action:* {str(exc)[:180]}",
            "result_intent": "action_failed",
            "result_status": "failed",
            "extra_meta": {**base_meta, "proposal_outcome": "failed"},
        }
