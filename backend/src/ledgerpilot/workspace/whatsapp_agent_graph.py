"""LangGraph 2-Way WhatsApp Finance Agent (Workspace Q&A + Guarded Actions + Drafts).

Connects live Meta WhatsApp Cloud API messages to a multi-node, self-correcting LangGraph
StateGraph backed by:
- Conversation memory & active pending action proposals loaded per (business_id, from_phone)
  from `app.whatsapp_messages`
- Strictly tenant-RLS-scoped deterministic accounting tools (P&L, Balance Sheet, Cash & Runway,
  AR/AP Aging with exact overdue days/extremes/party totals, Document Lookup, Party Lookup,
  Pending Drafts/Approvals, Recent Transactions)
- Groq LLM intent/date-range/focus/action routing and direct, concise WhatsApp reply composition
  (English, Roman Urdu, and Urdu) with `text_fields=frozenset({"reply"})`
- Conditional `verify_reply` self-correction edge (`verify_no_invented_numbers` -> retry once
  with exact feedback -> question-aware deterministic safety net)
- 2-step Preview -> YES confirmation workflow for safe workspace actions (create accounts,
  send PDF visual reports on WhatsApp/Email, add contacts, draft invoices/bills/journals/
  payments, send reminders, create projects) with RBAC + zero auto-posting guardrails
- Explicit `NOTE` / `REF` clarification notes and `APPROVE` guidance without hijacking questions
"""

from __future__ import annotations

import calendar
import json
import logging
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, TypedDict
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from sqlalchemy import text
from sqlalchemy.orm import Session

from ledgerpilot.ai.adapter import (
    AIModelError,
    GroqModelAdapter,
    redact_personal_data,
    sanitize_untrusted_text,
)
from ledgerpilot.ai.tools import _verify_rls_scope
from ledgerpilot.audit.polisher import collect_allowed_numbers, verify_no_invented_numbers
from ledgerpilot.config import Settings
from ledgerpilot.identity.dependencies import Principal
from ledgerpilot.notifications.cash_warning import WarningLocale, evaluate_cash_warnings
from ledgerpilot.reports import service as reports_service
from ledgerpilot.tenancy.service import business_today, get_business
from ledgerpilot.workspace import comments as comments_service
from ledgerpilot.workspace import whatsapp_agent_actions as wa_actions

logger = logging.getLogger("ledgerpilot.operations")

WhatsAppAgentIntent = Literal[
    "help",
    "approval_prompt",
    "clarification_note",
    "propose_action",
    "confirm_action",
    "cancel_action",
    "workspace_query",
]

ToolKey = Literal[
    "profit_loss",
    "balance_sheet",
    "cash_runway",
    "receivables",
    "payables",
    "pending_work",
    "party_lookup",
    "document_lookup",
    "recent_transactions",
]

_VALID_TOOLS: frozenset[str] = frozenset(
    {
        "profit_loss",
        "balance_sheet",
        "cash_runway",
        "receivables",
        "payables",
        "pending_work",
        "party_lookup",
        "document_lookup",
        "recent_transactions",
    }
)

_VALID_FOCUSES: frozenset[str] = frozenset(
    {
        "general",
        "highest",
        "second_highest",
        "lowest",
        "most_overdue",
        "upcoming",
        "overdue_only",
        "count",
        "by_party",
    }
)

_GREETING_SET: frozenset[str] = frozenset(
    {"HI", "HELLO", "HEY", "HELP", "MENU", "SALAM", "ASSALAM", "ASSALAM O ALAIKUM", "?"}
)
_BALANCE_SET: frozenset[str] = frozenset(
    {"BALANCE", "CASH", "SUMMARY", "STATUS", "حساب", "بیلنس", "RUNWAY"}
)
_APPROVE_WORD_RE = re.compile(r"^\s*(?:APPROVE|MANZOOR|منظور)\b", re.I)
_EXPLICIT_NOTE_RE = re.compile(
    r"^\s*(?:NOTE|COMMENT|REPLY)\s*[:\-]?\s+(.+)$",
    re.I | re.S,
)
_REF_COMMENT_RE = re.compile(
    r"^\s*(?:REF|NOTE|REPLY|COMMENT)\s+"
    r"(journal|trade_document|bank_transaction|evidence|estimate):([0-9a-fA-F-]{36})\s+(.+)$",
    re.I | re.S,
)
_CLARIFICATION_PHRASE_RE = re.compile(
    r"^\s*(?:this\s+(?:payment|charge|expense|transaction|bill|invoice)\s+was\s+for|"
    r"paid\s+for|spent\s+on)\b",
    re.I,
)
_DRAFT_TRIGGER_RE = re.compile(
    r"\b(?:create|make|draft|prepare|new|add|issue|generate|banao|bana\s+do)\b"
    r".{0,40}\b(?:invoice|bill|receipt)\b",
    re.I,
)
_AMOUNT_RE = re.compile(
    r"(?:PKR|USD|AED|SAR|GBP|EUR|RS\.?|\$)?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
    re.I,
)
_DOC_NUMBER_RE = re.compile(
    r"(?:#([A-Za-z0-9][A-Za-z0-9_-]{1,30})|"
    r"\b((?:BILL|INV|BT2|WA|CN|DN|EST)-[A-Za-z0-9-]{2,30})\b|"
    r"\b(?:invoice|bill)\s+(?:no\.?|number|#)?\s*([A-Za-z0-9-]{2,24})\b)",
    re.I,
)
_MONTH_MAP: dict[str, int] = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "sept": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
}


class WhatsAppAgentState(TypedDict, total=False):
    """Typed state flowing through the LangGraph WhatsApp Finance Agent."""

    business_id: str
    business_name: str
    currency: str
    basis: str
    today: str
    user_id: str
    from_phone: str
    locale: str
    message_text: str
    linked_entity_type: str | None
    linked_entity_id: str | None

    conversation_history: list[dict[str, str]]
    pending_proposal: dict[str, Any] | None
    intent: WhatsAppAgentIntent
    tools: list[str]
    period_key: str
    period_label: str
    start_date: str
    end_date: str
    party_query: str
    document_query: str
    query_focus: str
    action_spec: dict[str, Any]

    tool_data: dict[str, Any]
    deterministic_reply: str
    candidate_reply: str
    candidate_used_llm: bool
    compose_attempts: int
    verify_errors: list[str]
    reply_text: str
    result_intent: str
    result_status: str
    out_entity_type: str | None
    out_entity_id: str | None
    extra_meta: dict[str, Any]


def _fmt_money(amount: Decimal | str | int | float, currency: str) -> str:
    try:
        dec = Decimal(str(amount)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        dec = Decimal("0.00")
    return f"{currency} {dec:,.2f}"


def _month_bounds(year: int, month: int) -> tuple[date, date]:
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last_day)


def _to_iso_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    raw = str(value or "").strip()[:10]
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _detect_query_focus(message: str) -> str:
    low = (message or "").lower()
    if any(
        w in low
        for w in (
            "second highest",
            "2nd highest",
            "second largest",
            "2nd largest",
            "second biggest",
            "2nd biggest",
            "next highest",
        )
    ):
        return "second_highest"
    if any(
        w in low
        for w in (
            "highest",
            "largest",
            "biggest",
            "maximum",
            "max ",
            "most expensive",
            "owes me the most",
            "owes us the most",
            "owe the most",
            "top bill",
            "top invoice",
            "sab se bara",
            "sabse bara",
            "sab se zyada",
            "sabse zyada",
        )
    ):
        return "highest"
    if any(
        w in low
        for w in (
            "lowest",
            "smallest",
            "minimum",
            "min ",
            "least",
            "sab se chota",
            "sabse chota",
            "sab se kam",
        )
    ):
        return "lowest"
    if any(
        w in low
        for w in (
            "oldest",
            "most overdue",
            "longest overdue",
            "earliest due",
            "sab se purana",
            "sabse purana",
        )
    ):
        return "most_overdue"
    if any(
        w in low
        for w in (
            "upcoming",
            "due soon",
            "next due",
            "this week",
            "next 7 days",
            "not overdue",
            "coming up",
        )
    ):
        return "upcoming"
    if "overdue" in low and not any(w in low for w in ("all ", "upcoming", "not overdue")):
        return "overdue_only"
    if any(w in low for w in ("how many", "count", "kitne", "kitni")):
        return "count"
    if any(
        w in low for w in ("by vendor", "by supplier", "by customer", "per vendor", "per supplier")
    ):
        return "by_party"
    return "general"


def _extract_document_query(message: str) -> str:
    m = _DOC_NUMBER_RE.search(message or "")
    if not m:
        return ""
    candidate = next((g for g in m.groups() if g), "").strip()
    if candidate.lower() in {
        "are",
        "is",
        "due",
        "for",
        "from",
        "to",
        "of",
        "the",
        "this",
        "that",
        "my",
        "our",
        "all",
        "overdue",
        "open",
        "paid",
        "unpaid",
        "total",
        "highest",
        "lowest",
        "oldest",
        "summary",
        "list",
        "amount",
        "status",
    }:
        return ""
    return candidate[:40]


def resolve_date_range(
    *,
    today: date,
    period_key: str = "",
    start_str: str | None = None,
    end_str: str | None = None,
    message_text: str = "",
) -> tuple[date, date, str]:
    """Resolve natural period labels ('last_month', 'this_year', 'November', etc.) to dates."""
    if start_str and end_str:
        try:
            s = date.fromisoformat(start_str[:10])
            e = date.fromisoformat(end_str[:10])
            if s <= e and s > date.min and e < date.max:
                return s, e, f"{s.isoformat()} to {e.isoformat()}"
        except ValueError:
            pass

    low = f"{period_key} {message_text}".lower()

    for name, month_num in _MONTH_MAP.items():
        if re.search(rf"\b{name}\b", message_text.lower()):
            yr_match = re.search(r"\b(20\d{2})\b", message_text)
            yr = int(yr_match.group(1)) if yr_match else today.year
            if not yr_match and month_num > today.month:
                yr -= 1
            s, e = _month_bounds(yr, month_num)
            return s, e, f"{calendar.month_name[month_num]} {yr}"

    if any(k in low for k in ("last_month", "last month", "previous month", "pichle mahine")):
        prev_year = today.year if today.month > 1 else today.year - 1
        prev_month = today.month - 1 if today.month > 1 else 12
        s, e = _month_bounds(prev_year, prev_month)
        return s, e, f"{calendar.month_name[prev_month]} {prev_year}"

    if any(k in low for k in ("last_year", "last year", "previous year", "pichle saal")):
        yr = today.year - 1
        return date(yr, 1, 1), date(yr, 12, 31), str(yr)

    if any(
        k in low
        for k in ("this_year", "this year", "year to date", "ytd", "is saal", "all_time", "overall")
    ):
        return date(today.year, 1, 1), today, f"{today.year} YTD"

    if any(k in low for k in ("last_quarter", "last quarter", "previous quarter")):
        curr_q = (today.month - 1) // 3 + 1
        if curr_q == 1:
            q_yr, q_num = today.year - 1, 4
        else:
            q_yr, q_num = today.year, curr_q - 1
        q_start_m = (q_num - 1) * 3 + 1
        s = date(q_yr, q_start_m, 1)
        _, e = _month_bounds(q_yr, q_start_m + 2)
        return s, e, f"Q{q_num} {q_yr}"

    if any(k in low for k in ("this_quarter", "this quarter", "current quarter")):
        curr_q = (today.month - 1) // 3 + 1
        q_start_m = (curr_q - 1) * 3 + 1
        return date(today.year, q_start_m, 1), today, f"Q{curr_q} {today.year}"

    return (
        date(today.year, today.month, 1),
        today,
        f"{calendar.month_name[today.month]} {today.year}",
    )


def _infer_tools_from_history(history: list[dict[str, str]]) -> list[str]:
    if not history:
        return []
    last = history[-1]
    blob = f"{last.get('user', '')} {last.get('assistant', '')}".lower()
    inferred: list[str] = []
    if any(w in blob for w in ("bill", "payable", "supplier", "vendor", "bills you owe")):
        inferred.append("payables")
    if any(w in blob for w in ("invoice", "receivable", "customer", "owes you", "owe me")):
        inferred.append("receivables")
    if any(w in blob for w in ("profit", "revenue", "expense", "p&l")):
        inferred.append("profit_loss")
    if any(w in blob for w in ("cash", "runway", "bank account")):
        inferred.append("cash_runway")
    if any(w in blob for w in ("balance sheet", "assets", "liabilities", "equity")):
        inferred.append("balance_sheet")
    return inferred[:2]


def _fallback_classify(
    message: str,
    known_parties: list[str],
    history: list[dict[str, str]] | None = None,
    *,
    default_email: str = "",
) -> dict[str, Any]:
    """Deterministic keyword classifier used when Groq is unavailable or in test mode."""
    clean = message.strip()
    upper = clean.upper()
    low = clean.lower()

    if not clean or upper in _GREETING_SET:
        return {"intent": "help", "tools": [], "query_focus": "general"}
    if _APPROVE_WORD_RE.match(clean):
        return {"intent": "approval_prompt", "tools": [], "query_focus": "general"}
    if (
        _REF_COMMENT_RE.match(clean)
        or _EXPLICIT_NOTE_RE.match(clean)
        or _CLARIFICATION_PHRASE_RE.match(clean)
    ):
        return {"intent": "clarification_note", "tools": [], "query_focus": "general"}
    if upper in _BALANCE_SET:
        return {"intent": "workspace_query", "tools": ["cash_runway"], "query_focus": "general"}

    # Always block forbidden actions first (delete posted records, auto-post, close period)
    if wa_actions.is_forbidden_action(clean):
        blocked = wa_actions.fallback_detect_action(
            clean, known_parties, default_email=default_email
        )
        if blocked is not None:
            return {
                "intent": "propose_action",
                "tools": [],
                "query_focus": "general",
                "action": blocked,
            }

    if _DRAFT_TRIGGER_RE.search(clean):
        kind: Literal["invoice", "bill"] = "bill" if re.search(r"\bbill\b", low) else "invoice"
        matched_party = ""
        for p in known_parties:
            if p.lower() in low:
                matched_party = p
                break
        if not matched_party:
            m_party = re.search(
                r"\b(?:for|to|from)\s+([A-Za-z0-9 &.,'-]{2,60}?)"
                r"(?:\s+(?:for|of|amount|pkr|usd|aed|\$|\d)|\s*$)",
                clean,
                re.I,
            )
            if m_party:
                matched_party = m_party.group(1).strip(" ,.-")
        amt_match = None
        for m in _AMOUNT_RE.finditer(clean):
            raw_num = m.group(1).replace(",", "")
            try:
                if Decimal(raw_num) > 0:
                    amt_match = raw_num
                    break
            except InvalidOperation:
                continue
        desc = clean
        if amt_match:
            after = clean.split(amt_match, 1)[-1].strip(" ,.-:")
            if len(after) >= 3:
                desc = after
        draft_action = {
            "action_type": "create_draft",
            "kind": kind,
            "party_name": matched_party,
            "amount": amt_match or "",
            "description": desc[:200],
            "due_days": 14,
        }
        return {
            "intent": "propose_action",
            "tools": [],
            "query_focus": "general",
            "action": draft_action,
            "draft": draft_action,
        }

    detected_action = wa_actions.fallback_detect_action(
        clean, known_parties, default_email=default_email
    )
    if detected_action is not None:
        return {
            "intent": "propose_action",
            "tools": [],
            "query_focus": "general",
            "action": detected_action,
        }

    focus = _detect_query_focus(clean)
    doc_query = _extract_document_query(clean)
    tools: list[str] = []
    if doc_query:
        tools.append("document_lookup")
    if any(
        w in low
        for w in (
            "profit",
            "loss",
            "p&l",
            "pnl",
            "revenue",
            "income",
            "sales",
            "expense",
            "spend",
            "cost",
            "margin",
            "munafa",
            "kharcha",
            "kamai",
        )
    ):
        tools.append("profit_loss")
    if any(w in low for w in ("cash", "bank", "balance", "runway", "liquidity", "hisab", "paisa")):
        tools.append("cash_runway")
    if any(
        w in low
        for w in (
            "owe me",
            "owes me",
            "owes us",
            "owe us",
            "receivable",
            "unpaid invoice",
            "overdue invoice",
            "open invoice",
            "invoices",
            "invoice",
            "customer",
            "wasooli",
            "ar ",
        )
    ):
        tools.append("receivables")
    if any(
        w in low
        for w in (
            "bill",
            "payable",
            "supplier",
            "vendor",
            "we owe",
            "i owe",
            "due to",
            "ap ",
            "dena",
        )
    ):
        tools.append("payables")
    if any(
        w in low
        for w in ("balance sheet", "asset", "liabilit", "equity", "net worth", "trial balance")
    ):
        tools.append("balance_sheet")
    if any(
        w in low
        for w in ("pending", "draft", "approval", "close", "unmatched", "review", "ready", "todo")
    ):
        tools.append("pending_work")
    if any(w in low for w in ("recent", "latest", "last transaction", "last journal", "activity")):
        tools.append("recent_transactions")

    party_query = ""
    for p in known_parties:
        if len(p) >= 3 and p.lower() in low:
            party_query = p
            if "party_lookup" not in tools:
                tools.append("party_lookup")
            break

    # Short contextual follow-ups like "What about the second highest?" or "And the oldest?"
    if not tools and history:
        inferred = _infer_tools_from_history(history)
        if inferred:
            tools = inferred

    if not tools:
        tools = ["profit_loss", "cash_runway", "receivables", "payables", "pending_work"]

    return {
        "intent": "workspace_query",
        "tools": tools,
        "party_query": party_query,
        "document_query": doc_query,
        "query_focus": focus,
    }


def _load_conversation_history(
    db: Session | None,
    bid: UUID,
    from_phone: str,
    *,
    limit: int = 5,
) -> list[dict[str, str]]:
    """Load recent sanitized (user, assistant) turns for this phone inside the tenant workspace."""
    if db is None or not from_phone:
        return []
    try:
        rows = (
            db.execute(
                text(
                    """
                    SELECT body_text, reply_text
                    FROM app.whatsapp_messages
                    WHERE business_id = :bid
                      AND direction = 'inbound'
                      AND from_phone = :fp
                      AND message_type = 'text'
                      AND body_text IS NOT NULL
                      AND reply_text IS NOT NULL
                      AND reply_text <> ''
                      AND created_at >= now() - interval '24 hours'
                    ORDER BY created_at DESC
                    LIMIT :lim
                    """
                ),
                {"bid": bid, "fp": from_phone, "lim": limit},
            )
            .mappings()
            .all()
        )
    except Exception:
        return []

    turns: list[dict[str, str]] = []
    for r in reversed(rows):
        u_clean, _ = sanitize_untrusted_text(str(r["body_text"] or ""), max_length=240)
        a_clean, _ = sanitize_untrusted_text(str(r["reply_text"] or ""), max_length=360)
        if u_clean and a_clean:
            turns.append(
                {
                    "user": redact_personal_data(u_clean),
                    "assistant": redact_personal_data(a_clean),
                }
            )
    return turns


def _restore_redacted_action_fields(
    action: dict[str, Any],
    raw_message: str,
    pending_proposal: dict[str, Any] | None,
) -> dict[str, Any]:
    """Restore real emails locally when LLM saw `[EMAIL]` due to PII redaction."""
    out = dict(action)
    msg_email_m = wa_actions._EMAIL_RE.search(raw_message or "")
    msg_email = msg_email_m.group(0) if msg_email_m else ""
    raw_prev_payload = (
        pending_proposal.get("payload") if isinstance(pending_proposal, dict) else None
    )
    prev_payload: dict[str, Any] = raw_prev_payload if isinstance(raw_prev_payload, dict) else {}
    for field in ("recipient_email", "email"):
        val = str(out.get(field) or "").strip()
        if "[EMAIL]" in val or (not val and msg_email):
            out[field] = msg_email or str(prev_payload.get(field) or "")
        elif (
            not val
            and field in prev_payload
            and out.get("action_type")
            == (pending_proposal.get("action_type") if isinstance(pending_proposal, dict) else "")
        ):
            out[field] = str(prev_payload.get(field) or "")
    rkey = str(out.get("recipient_key") or "").strip()
    if "[EMAIL]" in rkey:
        out["recipient_key"] = msg_email or str(prev_payload.get("recipient_key") or "finance-team")
    return out


def _load_known_party_names(db: Session, bid: UUID) -> list[str]:
    rows = db.scalars(
        text(
            """
            SELECT name FROM app.parties
            WHERE business_id = :bid AND active = true
            ORDER BY name ASC
            LIMIT 60
            """
        ),
        {"bid": bid},
    ).all()
    return [str(r) for r in rows if r]


def _render_help_text(business_name: str, locale: str) -> str:
    if locale == "ur":
        return (
            f"*{business_name} — Balanc AI WhatsApp*\n"
            "آپ سوال پوچھ سکتے ہیں یا محفوظ ایکشن چلا سکتے ہیں (پریویو -> YES سے تصدیق):\n"
            "- پچھلے مہینے کا منافع / سب سے بڑا واجب الادا بل / کس گاہک کے پیسے باقی ہیں؟\n"
            "- اکاؤنٹس بنائیں: 'Create 2 accounts for Loan Receivable'\n"
            "- PDF رپورٹ منگوائیں: 'Send me the Profit & Loss report'\n"
            "- کانٹیکٹ/ڈرافٹ بنائیں: 'Add customer ...' یا 'Create draft invoice ...'\n"
            "- رسید کی تصویر/PDF بھیجیں -> ڈرافٹ بل بن جائے گا\n"
            "- BALANCE | APPROVE <6-digit code> | NOTE <تفصیل>"
        )
    if locale == "ur-Latn":
        return (
            f"*{business_name} — Balanc AI WhatsApp*\n"
            "Sawal poochain ya safe workspace actions chalain (Preview -> YES confirm):\n"
            '- *Q&A:* "Pichle mahine ka profit?", "Sab se bara bill konsa due hai?", "BALANCE"\n'
            '- *Accounts:* "Create 2 accounts for Loan Receivable"\n'
            '- *PDF Reports:* "Send me the Profit & Loss report" '
            'ya "Email Balance Sheet to <email>"\n'
            '- *Contacts & Drafts:* "Add customer Acme", '
            '"Create draft invoice for <Customer> for <Amount>"\n'
            '- *Journals & Reminders:* "Record 50,000 loan given to Ali", "Send Slack reminder"\n'
            "- Receipt photo/PDF bhejain -> draft bill ban jayega\n"
            "- `APPROVE <6-digit code>` | `NOTE <text>`"
        )
    return (
        f"*{business_name} — Balanc AI WhatsApp*\n"
        "Ask about your books or run safe workspace actions (Preview -> YES to confirm):\n"
        '- *Books Q&A:* "Which is the highest bill due?", '
        '"Who owes me the most?", "Net profit last month?"\n'
        '- *Accounts:* "Create 2 accounts for Loan Receivable"\n'
        '- *PDF Reports:* "Send me the Profit & Loss report" or "Email Balance Sheet to <email>"\n'
        '- *Contacts:* "Add customer Acme Motors (billing@acme.com)"\n'
        "- *Drafts (never auto-posted):* "
        '"Create draft invoice for <Customer> for <Amount> <Detail>"\n'
        '- *Journals & Reminders:* "Record 50,000 loan given to Ali", '
        '"Send Slack reminder for overdue bills"\n'
        "- *Receipts:* Forward a photo/PDF -> creates a reviewable draft bill\n"
        "- *2FA / Notes:* `APPROVE <6-digit TOTP>` | `NOTE <text>` | `BALANCE`"
    )


def _format_aging_item_line(item: dict[str, Any], currency: str) -> str:
    days_over = int(item.get("days_overdue") or 0)
    days_until = int(item.get("days_until_due") or 0)
    if item.get("is_overdue") and days_over > 0:
        timing = f"due {item['due_date']}, {days_over} days overdue"
    elif days_until == 0:
        timing = f"due today ({item['due_date']})"
    else:
        timing = f"due {item['due_date']}, in {days_until} days"
    return (
        f"- #{item['number']} *{item['party_name']}*: "
        f"{_fmt_money(item['outstanding'], currency)} ({timing})"
    )


def _format_focused_aging_section(
    *,
    label_singular: str,
    label_plural: str,
    party_role: str,
    data: dict[str, Any],
    currency: str,
    focus: str,
) -> str:
    open_count = int(data.get("open_count") or 0)
    if open_count == 0:
        return f"You have *0 open {label_plural}* (total {_fmt_money('0.00', currency)})."

    if focus == "highest" and isinstance(data.get("highest_item"), dict):
        hi = data["highest_item"]
        extra = ""
        hp = data.get("highest_party")
        if (
            isinstance(hp, dict)
            and int(hp.get("doc_count") or 0) > 1
            and str(hp.get("party_name")) != str(hi.get("party_name"))
        ):
            extra = (
                f"\nHighest total by {party_role}: *{hp['party_name']}* "
                f"({_fmt_money(hp['total_open'], currency)} across "
                f"{hp['doc_count']} {label_plural})."
            )
        return (
            f"*Highest Open {label_singular}:*\n"
            f"{_format_aging_item_line(hi, currency)}"
            f"{extra}\n"
            f"_Total open {label_plural}: {_fmt_money(data['total_open'], currency)} "
            f"({open_count} open, {data['overdue_count']} overdue)._"
        )

    if focus == "second_highest" and isinstance(data.get("second_highest_item"), dict):
        sec = data["second_highest_item"]
        return (
            f"*2nd Highest Open {label_singular}:*\n"
            f"{_format_aging_item_line(sec, currency)}\n"
            f"_Highest is #{data['highest_item']['number']} "
            f"({_fmt_money(data['highest_item']['outstanding'], currency)})._"
        )

    if focus == "lowest" and isinstance(data.get("lowest_item"), dict):
        lo = data["lowest_item"]
        return (
            f"*Lowest Open {label_singular}:*\n"
            f"{_format_aging_item_line(lo, currency)}\n"
            f"_Total open {label_plural}: {_fmt_money(data['total_open'], currency)} "
            f"({open_count} open)._"
        )

    if focus == "most_overdue" and isinstance(data.get("most_overdue_item"), dict):
        old = data["most_overdue_item"]
        return (
            f"*Most Overdue {label_singular}:*\n"
            f"{_format_aging_item_line(old, currency)}\n"
            f"_Total overdue: {_fmt_money(data['overdue_total'], currency)} "
            f"({data['overdue_count']} overdue {label_plural})._"
        )

    if focus == "upcoming":
        upcoming = [it for it in (data.get("items") or []) if not it.get("is_overdue")]
        if not upcoming:
            return (
                f"All *{open_count} open {label_plural}* are already overdue "
                f"(total {_fmt_money(data['total_open'], currency)})."
            )
        lines = "\n".join(_format_aging_item_line(it, currency) for it in upcoming[:6])
        return (
            f"*Upcoming {label_plural.title()} ({len(upcoming)} not yet overdue, "
            f"{_fmt_money(data['upcoming_total'], currency)}):*\n{lines}"
        )

    if focus == "overdue_only":
        overdue = [it for it in (data.get("items") or []) if it.get("is_overdue")]
        if not overdue:
            return f"Great news — you have *0 overdue {label_plural}*."
        lines = "\n".join(_format_aging_item_line(it, currency) for it in overdue[:6])
        return (
            f"*Overdue {label_plural.title()} ({data['overdue_count']}, "
            f"{_fmt_money(data['overdue_total'], currency)}):*\n{lines}"
        )

    if focus == "count":
        return (
            f"You have *{open_count} open {label_plural}* totaling "
            f"*{_fmt_money(data['total_open'], currency)}* "
            f"({data['overdue_count']} overdue, {data['not_overdue_count']} upcoming)."
        )

    if focus == "by_party" and data.get("by_party"):
        p_lines = "\n".join(
            f"- *{p['party_name']}*: {_fmt_money(p['total_open'], currency)} "
            f"({p['doc_count']} {label_plural}, {p['overdue_count']} overdue)"
            for p in data["by_party"][:6]
        )
        return (
            f"*Open {label_plural.title()} by {party_role.title()} "
            f"(Total {_fmt_money(data['total_open'], currency)}):*\n{p_lines}"
        )

    header = (
        "*Payables (Bills You Owe):*"
        if label_singular == "Bill"
        else "*Receivables (Customers Owe You):*"
    )
    top = (data.get("items") or data.get("top_items") or [])[:5]
    lines = "\n".join(_format_aging_item_line(it, currency) for it in top)
    return (
        f"{header}\n"
        f"- Open total: {_fmt_money(data['total_open'], currency)} "
        f"({open_count} {label_plural}, {data['overdue_count']} overdue)\n"
        f"{lines}"
    )


def _format_deterministic_answer(
    *,
    business_name: str,
    currency: str,
    period_label: str,
    tool_data: dict[str, Any],
    query_focus: str = "general",
) -> str:
    """Build a concise, question-aware, 100% ledger-exact WhatsApp fallback reply."""
    parts: list[str] = [f"*{business_name}* ({currency})"]

    doc_res = tool_data.get("document_lookup")
    if isinstance(doc_res, dict) and doc_res.get("matches"):
        for d in doc_res["matches"][:3]:
            status_txt = str(d.get("payment_status") or "open")
            parts.append(
                f"*{d['kind'].title()} #{d['number']} ({d['party_name']}):*\n"
                f"- Total: {_fmt_money(d['total'], currency)}\n"
                f"- Open balance: {_fmt_money(d['outstanding'], currency)} ({status_txt})\n"
                f"- Date: {d['accounting_date']} | Due: {d['due_date']}"
            )

    pl = tool_data.get("profit_loss")
    if isinstance(pl, dict):
        if query_focus == "highest" and isinstance(pl.get("highest_expense"), dict):
            he = pl["highest_expense"]
            parts.append(
                f"*Highest Expense ({pl['period_label']}):*\n"
                f"- *{he['name']}*: {_fmt_money(he['amount'], currency)} "
                f"(out of {_fmt_money(pl['expense'], currency)} total expenses)"
            )
        else:
            margin_line = (
                f"\n- Profit margin: {pl['profit_margin_pct']}%"
                if pl.get("profit_margin_pct") is not None
                else ""
            )
            parts.append(
                f"*Profit & Loss ({pl['period_label']}):*\n"
                f"- Revenue: {_fmt_money(pl['income'], currency)}\n"
                f"- Expenses: {_fmt_money(pl['expense'], currency)}\n"
                f"- Net Profit: {_fmt_money(pl['net_profit'], currency)}{margin_line}"
            )
            top_exp = pl.get("top_expenses") or []
            if top_exp:
                exp_lines = ", ".join(
                    f"{e['name']} ({_fmt_money(e['amount'], currency)})" for e in top_exp[:3]
                )
                parts.append(f"Top expenses: {exp_lines}")
            alt = pl.get("alternate_period")
            if isinstance(alt, dict):
                parts.append(
                    f"_Note: No entries posted in {pl['period_label']}. "
                    f"For {alt['period_label']}: Revenue {_fmt_money(alt['income'], currency)}, "
                    f"Expenses {_fmt_money(alt['expense'], currency)}, "
                    f"Net Profit {_fmt_money(alt['net_profit'], currency)}._"
                )

    cash = tool_data.get("cash_runway")
    if isinstance(cash, dict):
        parts.append(
            f"*Cash & Runway:*\n"
            f"- Current cash: {_fmt_money(cash['current_cash'], currency)}\n"
            f"- Lowest 6-week projected: {_fmt_money(cash['lowest_projected_balance'], currency)}"
        )
        banks = cash.get("bank_accounts") or []
        if banks:
            b_lines = "\n".join(
                f"  - {b['name']}: {_fmt_money(b['balance'], currency)}" for b in banks[:5]
            )
            parts.append(f"Cash/Bank accounts:\n{b_lines}")

    ar = tool_data.get("receivables")
    if isinstance(ar, dict):
        parts.append(
            _format_focused_aging_section(
                label_singular="Invoice",
                label_plural="invoices",
                party_role="customer",
                data=ar,
                currency=currency,
                focus=query_focus,
            )
        )

    ap = tool_data.get("payables")
    if isinstance(ap, dict):
        parts.append(
            _format_focused_aging_section(
                label_singular="Bill",
                label_plural="bills",
                party_role="supplier",
                data=ap,
                currency=currency,
                focus=query_focus,
            )
        )

    bs = tool_data.get("balance_sheet")
    if isinstance(bs, dict):
        parts.append(
            f"*Balance Sheet (as of {bs['as_of']}):*\n"
            f"- Assets: {_fmt_money(bs['total_assets'], currency)}\n"
            f"- Liabilities: {_fmt_money(bs['total_liabilities'], currency)}\n"
            f"- Equity (incl. retained): {_fmt_money(bs['total_equity'], currency)}\n"
            f"- Balanced: {'Yes' if bs['balanced'] else 'No'}"
        )

    pending = tool_data.get("pending_work")
    if isinstance(pending, dict):
        parts.append(
            f"*Pending Items:*\n"
            f"- Drafts awaiting review: {pending['pending_drafts']}\n"
            f"- Payment runs awaiting approval: {pending['pending_payment_runs']}\n"
            f"- Unmatched bank rows: {pending['unmatched_bank_rows']}"
        )

    party = tool_data.get("party_lookup")
    if isinstance(party, dict) and party.get("matches"):
        for m in party["matches"][:3]:
            block = [
                f"*Contact: {m['name']}*",
                f"- Open receivable: {_fmt_money(m['open_receivable'], currency)} "
                f"({m['open_invoice_count']} invoices)",
                f"- Open payable: {_fmt_money(m['open_payable'], currency)} "
                f"({m['open_bill_count']} bills)",
            ]
            for it in (m.get("open_bills") or [])[:3]:
                block.append("  " + _format_aging_item_line(it, currency))
            for it in (m.get("open_invoices") or [])[:3]:
                block.append("  " + _format_aging_item_line(it, currency))
            parts.append("\n".join(block))

    recent = tool_data.get("recent_transactions")
    if isinstance(recent, dict) and recent.get("items"):
        r_lines = "\n".join(
            f"  - {it['date']} {it['kind']} #{it['number']} ({it['party_name']}): "
            f"{_fmt_money(it['total'], currency)}"
            for it in recent["items"][:5]
        )
        parts.append(f"*Recent Transactions:*\n{r_lines}")

    if len(parts) == 1:
        parts.append(f"No matching records found for {period_label}.")

    return "\n\n".join(parts)[:1500]


def _enrich_aging_item(
    it: dict[str, Any], party_names: dict[str, str], as_of: date
) -> dict[str, Any]:
    due_dt = _to_iso_date(it.get("due_date"))
    due_str = due_dt.isoformat() if due_dt else str(it.get("due_date") or "")
    days_overdue = max(0, (as_of - due_dt).days) if due_dt else 0
    days_until_due = max(0, (due_dt - as_of).days) if due_dt else 0
    bucket = str(it.get("bucket") or "current")
    is_overdue = bucket not in {"current", "credit"} or days_overdue > 0
    out_dec = Decimal(str(it["outstanding"])).quantize(Decimal("0.01"))
    return {
        "number": str(it["number"]),
        "party_name": party_names.get(str(it["party_id"]), "Contact"),
        "outstanding": f"{out_dec:.2f}",
        "due_date": due_str,
        "days_overdue": days_overdue,
        "days_until_due": days_until_due,
        "is_overdue": is_overdue,
        "bucket": bucket,
    }


def _query_aging_summary(
    db: Session, bid: UUID, as_of: date, kind: Literal["invoice", "bill"]
) -> dict[str, Any]:
    raw = reports_service.aging(db, bid, as_of, kind)
    items_raw = raw.get("items") or []
    party_ids = list({str(it["party_id"]) for it in items_raw if it.get("party_id")})
    party_names: dict[str, str] = {}
    if party_ids:
        p_rows = (
            db.execute(
                text(
                    "SELECT id, name FROM app.parties "
                    "WHERE business_id = :bid AND id = ANY(CAST(:ids AS uuid[]))"
                ),
                {"bid": bid, "ids": party_ids},
            )
            .mappings()
            .all()
        )
        party_names = {str(r["id"]): str(r["name"]) for r in p_rows}

    enriched = [_enrich_aging_item(it, party_names, as_of) for it in items_raw]
    sorted_desc = sorted(enriched, key=lambda x: Decimal(x["outstanding"]), reverse=True)
    positive_items = [x for x in sorted_desc if Decimal(x["outstanding"]) > Decimal("0")]

    total_open = Decimal(str(raw["total"])).quantize(Decimal("0.01"))
    overdue_items = [x for x in sorted_desc if x["is_overdue"]]
    upcoming_items = [x for x in sorted_desc if not x["is_overdue"]]
    overdue_total = sum((Decimal(x["outstanding"]) for x in overdue_items), Decimal("0")).quantize(
        Decimal("0.01")
    )
    upcoming_total = sum(
        (Decimal(x["outstanding"]) for x in upcoming_items), Decimal("0")
    ).quantize(Decimal("0.01"))

    due_within_7 = sorted(
        [x for x in upcoming_items if int(x["days_until_due"]) <= 7],
        key=lambda x: int(x["days_until_due"]),
    )

    most_overdue = (
        max(overdue_items, key=lambda x: (int(x["days_overdue"]), Decimal(x["outstanding"])))
        if overdue_items
        else None
    )
    next_due = (
        min(upcoming_items, key=lambda x: (int(x["days_until_due"]), -Decimal(x["outstanding"])))
        if upcoming_items
        else None
    )

    # Group totals per contact so "Who owes me the most?" is exact across multiple docs
    party_map: dict[str, dict[str, Any]] = {}
    for x in sorted_desc:
        pname = x["party_name"]
        bucket_entry = party_map.setdefault(
            pname,
            {
                "party_name": pname,
                "total_dec": Decimal("0"),
                "overdue_dec": Decimal("0"),
                "doc_count": 0,
                "overdue_count": 0,
            },
        )
        amt = Decimal(x["outstanding"])
        bucket_entry["total_dec"] += amt
        bucket_entry["doc_count"] += 1
        if x["is_overdue"]:
            bucket_entry["overdue_dec"] += amt
            bucket_entry["overdue_count"] += 1

    by_party = [
        {
            "party_name": v["party_name"],
            "total_open": f"{v['total_dec'].quantize(Decimal('0.01')):.2f}",
            "overdue_total": f"{v['overdue_dec'].quantize(Decimal('0.01')):.2f}",
            "doc_count": int(v["doc_count"]),
            "overdue_count": int(v["overdue_count"]),
        }
        for v in sorted(party_map.values(), key=lambda e: e["total_dec"], reverse=True)[:15]
    ]

    highest_item = (
        positive_items[0] if positive_items else (sorted_desc[0] if sorted_desc else None)
    )
    second_highest_item = (
        positive_items[1]
        if len(positive_items) >= 2
        else (sorted_desc[1] if len(sorted_desc) >= 2 else None)
    )
    lowest_item = (
        positive_items[-1] if positive_items else (sorted_desc[-1] if sorted_desc else None)
    )

    return {
        "as_of": as_of.isoformat(),
        "total_open": f"{total_open:.2f}",
        "open_count": len(sorted_desc),
        "overdue_count": len(overdue_items),
        "not_overdue_count": len(upcoming_items),
        "overdue_total": f"{overdue_total:.2f}",
        "upcoming_total": f"{upcoming_total:.2f}",
        "highest_item": highest_item,
        "second_highest_item": second_highest_item,
        "lowest_item": lowest_item,
        "most_overdue_item": most_overdue,
        "next_due_item": next_due,
        "due_within_7_days_count": len(due_within_7),
        "due_within_7_days": due_within_7[:8],
        "highest_party": by_party[0] if by_party else None,
        "by_party": by_party,
        "top_items": sorted_desc[:10],
        "items": sorted_desc[:30],
    }


def _query_document_lookup(
    db: Session, bid: UUID, as_of: date, document_query: str
) -> dict[str, Any]:
    cleaned = document_query.strip().lstrip("#")
    if not cleaned:
        return {"matches": []}
    rows = (
        db.execute(
            text(
                """
                SELECT d.id, d.kind, d.number, d.accounting_date, d.due_date, d.total,
                       p.name AS party_name
                FROM app.trade_documents d
                LEFT JOIN app.parties p ON p.business_id = d.business_id AND p.id = d.party_id
                WHERE d.business_id = :bid AND lower(d.number) LIKE :pat
                ORDER BY d.accounting_date DESC
                LIMIT 5
                """
            ),
            {"bid": bid, "pat": f"%{cleaned.lower()}%"},
        )
        .mappings()
        .all()
    )
    if not rows:
        return {"matches": []}

    ar_open = {
        str(it["number"]).lower(): it
        for it in (reports_service.aging(db, bid, as_of, "invoice").get("items") or [])
    }
    ap_open = {
        str(it["number"]).lower(): it
        for it in (reports_service.aging(db, bid, as_of, "bill").get("items") or [])
    }
    matches: list[dict[str, Any]] = []
    for r in rows:
        num = str(r["number"])
        kind = str(r["kind"])
        total_dec = Decimal(str(r["total"])).quantize(Decimal("0.01"))
        open_map = ar_open if kind == "invoice" else ap_open
        open_it = open_map.get(num.lower())
        out_dec = (
            Decimal(str(open_it["outstanding"])).quantize(Decimal("0.01"))
            if open_it
            else Decimal("0.00")
        )
        paid_dec = max(Decimal("0.00"), (total_dec - out_dec).quantize(Decimal("0.01")))
        due_dt = _to_iso_date(r["due_date"])
        days_over = max(0, (as_of - due_dt).days) if (due_dt and out_dec > 0) else 0
        days_until = max(0, (due_dt - as_of).days) if (due_dt and out_dec > 0) else 0
        if out_dec <= Decimal("0.00"):
            pay_status = "paid"
        elif days_over > 0:
            pay_status = f"overdue ({days_over} days)"
        elif paid_dec > Decimal("0.00"):
            pay_status = "partially_paid"
        else:
            pay_status = "open"
        matches.append(
            {
                "kind": kind,
                "number": num,
                "party_name": str(r["party_name"] or "Contact"),
                "accounting_date": (
                    r["accounting_date"].isoformat()
                    if hasattr(r["accounting_date"], "isoformat")
                    else str(r["accounting_date"])
                ),
                "due_date": due_dt.isoformat() if due_dt else str(r["due_date"] or ""),
                "total": f"{total_dec:.2f}",
                "paid_amount": f"{paid_dec:.2f}",
                "outstanding": f"{out_dec:.2f}",
                "days_overdue": days_over,
                "days_until_due": days_until,
                "payment_status": pay_status,
            }
        )
    return {"matches": matches}


def _query_profit_loss_summary(
    db: Session,
    bid: UUID,
    start: date,
    end: date,
    basis: str,
    period_label: str,
    today: date,
) -> dict[str, Any]:
    pl = reports_service.financial(db, bid, start, end, basis, "profit-loss")
    inc = Decimal(str(pl["income"])).quantize(Decimal("0.01"))
    exp = Decimal(str(pl["expense"])).quantize(Decimal("0.01"))
    net = Decimal(str(pl["net_profit"])).quantize(Decimal("0.01"))
    margin_pct: str | None = None
    if inc > Decimal("0.00"):
        margin_pct = f"{((net / inc) * Decimal('100')).quantize(Decimal('0.1')):.1f}"
    items = pl.get("items") or []
    top_inc = sorted(
        (i for i in items if i["kind"] == "income" and Decimal(str(i["amount"])) != 0),
        key=lambda i: abs(Decimal(str(i["amount"]))),
        reverse=True,
    )[:8]
    top_exp = sorted(
        (i for i in items if i["kind"] == "expense" and Decimal(str(i["amount"])) != 0),
        key=lambda i: abs(Decimal(str(i["amount"]))),
        reverse=True,
    )[:8]
    top_inc_fmt = [
        {"name": str(i["name"]), "amount": f"{Decimal(str(i['amount'])):.2f}"} for i in top_inc
    ]
    top_exp_fmt = [
        {"name": str(i["name"]), "amount": f"{Decimal(str(i['amount'])):.2f}"} for i in top_exp
    ]
    out: dict[str, Any] = {
        "period_label": period_label,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "basis": basis,
        "income": f"{inc:.2f}",
        "expense": f"{exp:.2f}",
        "net_profit": f"{net:.2f}",
        "profit_margin_pct": margin_pct,
        "highest_income": top_inc_fmt[0] if top_inc_fmt else None,
        "highest_expense": top_exp_fmt[0] if top_exp_fmt else None,
        "top_income": top_inc_fmt,
        "top_expenses": top_exp_fmt,
    }
    if inc == Decimal("0.00") and exp == Decimal("0.00"):
        ytd_start = date(today.year, 1, 1)
        if ytd_start != start or today != end:
            ytd = reports_service.financial(db, bid, ytd_start, today, basis, "profit-loss")
            ytd_inc = Decimal(str(ytd["income"])).quantize(Decimal("0.01"))
            ytd_exp = Decimal(str(ytd["expense"])).quantize(Decimal("0.01"))
            ytd_net = Decimal(str(ytd["net_profit"])).quantize(Decimal("0.01"))
            if ytd_inc != Decimal("0.00") or ytd_exp != Decimal("0.00"):
                ytd_margin = (
                    f"{((ytd_net / ytd_inc) * Decimal('100')).quantize(Decimal('0.1')):.1f}"
                    if ytd_inc > Decimal("0.00")
                    else None
                )
                out["alternate_period"] = {
                    "period_label": f"{today.year} YTD",
                    "income": f"{ytd_inc:.2f}",
                    "expense": f"{ytd_exp:.2f}",
                    "net_profit": f"{ytd_net:.2f}",
                    "profit_margin_pct": ytd_margin,
                }
    return out


def _query_balance_sheet_summary(db: Session, bid: UUID, as_of: date, basis: str) -> dict[str, Any]:
    bs = reports_service.financial(db, bid, date(as_of.year, 1, 1), as_of, basis, "balance-sheet")
    items = bs.get("items") or []
    assets = sum(
        (Decimal(str(i["amount"])) for i in items if i["kind"] == "asset"), Decimal("0")
    ).quantize(Decimal("0.01"))
    liabilities = sum(
        (Decimal(str(i["amount"])) for i in items if i["kind"] == "liability"), Decimal("0")
    ).quantize(Decimal("0.01"))
    retained = Decimal(str(bs.get("retained_earnings") or "0")).quantize(Decimal("0.01"))
    equity = (
        sum((Decimal(str(i["amount"])) for i in items if i["kind"] == "equity"), Decimal("0"))
        + retained
    ).quantize(Decimal("0.01"))
    return {
        "as_of": as_of.isoformat(),
        "total_assets": f"{assets:.2f}",
        "total_liabilities": f"{liabilities:.2f}",
        "retained_earnings": f"{retained:.2f}",
        "total_equity": f"{equity:.2f}",
        "balanced": bool(bs.get("balanced", True)),
    }


def _query_cash_and_banks(db: Session, bid: UUID, today: date, locale: str) -> dict[str, Any]:
    loc: WarningLocale = locale if locale in ("en", "ur", "ur-Latn") else "en"  # type: ignore[assignment]
    warn = evaluate_cash_warnings(db, bid, as_of=today, locale=loc)
    bank_rows = (
        db.execute(
            text(
                """
                SELECT a.code, a.name,
                       COALESCE(SUM(jl.debit - jl.credit), 0) AS bal
                FROM app.accounts a
                LEFT JOIN app.journal_lines jl
                  ON jl.business_id = a.business_id AND jl.account_id = a.id
                LEFT JOIN app.journals j
                  ON j.business_id = jl.business_id AND j.id = jl.journal_id
                 AND j.status = 'posted'
                WHERE a.business_id = :bid
                  AND a.kind = 'asset'
                  AND a.control IS NULL
                  AND a.active = true
                GROUP BY a.id, a.code, a.name
                HAVING COALESCE(SUM(jl.debit - jl.credit), 0) <> 0
                ORDER BY ABS(COALESCE(SUM(jl.debit - jl.credit), 0)) DESC
                LIMIT 10
                """
            ),
            {"bid": bid},
        )
        .mappings()
        .all()
    )
    accounts_fmt = [
        {
            "code": str(r["code"]),
            "name": str(r["name"]),
            "balance": f"{Decimal(str(r['bal'])).quantize(Decimal('0.01')):.2f}",
        }
        for r in bank_rows
    ]
    return {
        "current_cash": f"{Decimal(str(warn['current_cash'])).quantize(Decimal('0.01')):.2f}",
        "lowest_projected_balance": (
            f"{Decimal(str(warn['lowest_projected_balance'])).quantize(Decimal('0.01')):.2f}"
        ),
        "severity": str(warn.get("severity") or "ok"),
        "account_count": len(accounts_fmt),
        "bank_accounts": accounts_fmt,
    }


def _query_pending_work(db: Session, bid: UUID) -> dict[str, Any]:
    drafts_cnt = int(
        db.scalar(
            text(
                "SELECT COUNT(*) FROM app.source_drafts "
                "WHERE business_id = :bid AND status = 'draft'"
            ),
            {"bid": bid},
        )
        or 0
    )
    unmatched_cnt = int(
        db.scalar(
            text(
                "SELECT COUNT(*) FROM app.bank_rows "
                "WHERE business_id = :bid AND state = 'for_review'"
            ),
            {"bid": bid},
        )
        or 0
    )
    runs = (
        db.execute(
            text(
                """
                SELECT id, name, total_amount, currency
                FROM app.payment_runs
                WHERE business_id = :bid AND status IN ('draft', 'pending_approval')
                ORDER BY created_at ASC
                LIMIT 10
                """
            ),
            {"bid": bid},
        )
        .mappings()
        .all()
    )
    return {
        "pending_drafts": drafts_cnt,
        "unmatched_bank_rows": unmatched_cnt,
        "pending_payment_runs": len(runs),
        "payment_runs": [
            {
                "id_prefix": str(r["id"])[:8],
                "name": str(r["name"]),
                "amount": f"{Decimal(str(r['total_amount'])).quantize(Decimal('0.01')):.2f}",
                "currency": str(r["currency"]),
            }
            for r in runs
        ],
    }


def _query_party_lookup(db: Session, bid: UUID, today: date, party_query: str) -> dict[str, Any]:
    cleaned = party_query.strip()
    if not cleaned:
        return {"matches": []}
    parties = (
        db.execute(
            text(
                """
                SELECT id, name, roles
                FROM app.parties
                WHERE business_id = :bid AND active = true AND lower(name) LIKE :pat
                ORDER BY name ASC
                LIMIT 5
                """
            ),
            {"bid": bid, "pat": f"%{cleaned.lower()}%"},
        )
        .mappings()
        .all()
    )
    if not parties:
        return {"matches": []}
    ar = reports_service.aging(db, bid, today, "invoice").get("items") or []
    ap = reports_service.aging(db, bid, today, "bill").get("items") or []
    matches: list[dict[str, Any]] = []
    for p in parties:
        pid = str(p["id"])
        pname = str(p["name"])
        p_map = {pid: pname}
        p_ar = sorted(
            [_enrich_aging_item(it, p_map, today) for it in ar if str(it["party_id"]) == pid],
            key=lambda x: Decimal(x["outstanding"]),
            reverse=True,
        )
        p_ap = sorted(
            [_enrich_aging_item(it, p_map, today) for it in ap if str(it["party_id"]) == pid],
            key=lambda x: Decimal(x["outstanding"]),
            reverse=True,
        )
        matches.append(
            {
                "name": pname,
                "open_receivable": (
                    f"{sum((Decimal(i['outstanding']) for i in p_ar), Decimal('0')):.2f}"
                ),
                "open_invoice_count": len(p_ar),
                "open_invoices": p_ar[:10],
                "open_payable": (
                    f"{sum((Decimal(i['outstanding']) for i in p_ap), Decimal('0')):.2f}"
                ),
                "open_bill_count": len(p_ap),
                "open_bills": p_ap[:10],
            }
        )
    return {"matches": matches}


def _query_recent_transactions(db: Session, bid: UUID) -> dict[str, Any]:
    rows = (
        db.execute(
            text(
                """
                SELECT d.accounting_date, d.kind, d.number, d.total, p.name AS party_name
                FROM app.trade_documents d
                LEFT JOIN app.parties p ON p.business_id = d.business_id AND p.id = d.party_id
                WHERE d.business_id = :bid
                ORDER BY d.accounting_date DESC, d.id DESC
                LIMIT 10
                """
            ),
            {"bid": bid},
        )
        .mappings()
        .all()
    )
    return {
        "items": [
            {
                "date": (
                    r["accounting_date"].isoformat()
                    if hasattr(r["accounting_date"], "isoformat")
                    else str(r["accounting_date"])
                ),
                "kind": str(r["kind"]),
                "number": str(r["number"]),
                "party_name": str(r["party_name"] or "Contact"),
                "total": f"{Decimal(str(r['total'])).quantize(Decimal('0.01')):.2f}",
            }
            for r in rows
        ]
    }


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

    note_match = _EXPLICIT_NOTE_RE.match(body_text or "")
    cleaned_body = note_match.group(1).strip() if note_match else body_text.strip()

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
        return rk2, UUID(str(recent_prompt["linked_entity_id"])), cleaned_body

    bank_row = db.scalar(
        text(
            "SELECT id FROM app.bank_rows "
            "WHERE business_id = :bid ORDER BY accounting_date DESC LIMIT 1"
        ),
        {"bid": bid},
    )
    if bank_row:
        return "bank_transaction", UUID(str(bank_row)), cleaned_body

    doc_id = db.scalar(
        text(
            "SELECT id FROM app.trade_documents "
            "WHERE business_id = :bid ORDER BY accounting_date DESC LIMIT 1"
        ),
        {"bid": bid},
    )
    if doc_id:
        return "trade_document", UUID(str(doc_id)), cleaned_body

    return None, None, cleaned_body


def build_whatsapp_agent_graph(
    *,
    db: Session,
    settings: Settings,
    actor_principal: Principal,
    adapter: GroqModelAdapter | None = None,
) -> Any:
    """Compile the multi-node, self-correcting LangGraph StateGraph for WhatsApp Q&A & Drafts."""
    llm = adapter or GroqModelAdapter(settings)

    def load_conversation_memory(state: WhatsAppAgentState) -> dict[str, Any]:
        bid = UUID(state["business_id"])
        from_phone = state.get("from_phone", "")
        history = _load_conversation_history(db, bid, from_phone)
        pending = wa_actions.load_pending_proposal(db, bid, from_phone)
        return {"conversation_history": history, "pending_proposal": pending}

    def classify_and_plan(state: WhatsAppAgentState) -> dict[str, Any]:
        bid = UUID(state["business_id"])
        today = date.fromisoformat(state["today"])
        safe_msg, _ = sanitize_untrusted_text(state.get("message_text", ""), max_length=1200)
        history = state.get("conversation_history") or []
        pending_proposal = state.get("pending_proposal")

        # 1. Active 2-step confirmation check (YES / NO)
        if isinstance(pending_proposal, dict) and pending_proposal.get("proposal_id"):
            if wa_actions.is_confirm_reply(safe_msg):
                return {"intent": "confirm_action", "tools": [], "message_text": safe_msg}
            if wa_actions.is_cancel_reply(safe_msg):
                return {"intent": "cancel_action", "tools": [], "message_text": safe_msg}

        # 2. Fast deterministic path for exact commands / greetings / explicit notes
        upper = safe_msg.strip().upper()
        if not safe_msg or upper in _GREETING_SET:
            return {"intent": "help", "tools": [], "message_text": safe_msg}
        if _APPROVE_WORD_RE.match(safe_msg):
            return {"intent": "approval_prompt", "tools": [], "message_text": safe_msg}
        if (
            _REF_COMMENT_RE.match(safe_msg)
            or _EXPLICIT_NOTE_RE.match(safe_msg)
            or _CLARIFICATION_PHRASE_RE.match(safe_msg)
        ):
            return {"intent": "clarification_note", "tools": [], "message_text": safe_msg}
        if upper in _BALANCE_SET:
            s, e, lbl = resolve_date_range(today=today, period_key="this_month")
            return {
                "intent": "workspace_query",
                "tools": ["cash_runway"],
                "period_key": "this_month",
                "period_label": lbl,
                "start_date": s.isoformat(),
                "end_date": e.isoformat(),
                "party_query": "",
                "document_query": "",
                "query_focus": "general",
                "action_spec": {},
                "message_text": safe_msg,
            }

        known_parties = _load_known_party_names(db, bid)
        known_accounts = wa_actions.load_workspace_accounts(db, bid)
        actor_email = str(
            getattr(getattr(actor_principal, "user", None), "email", "") or ""
        ).strip()
        plan: dict[str, Any] = _fallback_classify(
            safe_msg, known_parties, history=history, default_email=actor_email
        )

        # Hard security lock: never let LLM override a blocked forbidden action
        is_hard_blocked = (
            plan.get("intent") == "propose_action"
            and isinstance(plan.get("action"), dict)
            and plan["action"].get("action_type") == "unsupported_action"
        )

        # 3. Groq LLM router (with conversation memory, known accounts & pending proposal)
        if not is_hard_blocked:
            try:
                party_hint = ", ".join(known_parties[:35]) if known_parties else "(none)"
                acct_hint = (
                    ", ".join(
                        f"{a['code']} {a['name']} ({a['kind']}"
                        + (f"/{a['control']}" if a.get("control") else "")
                        + ")"
                        for a in known_accounts[:30]
                    )
                    if known_accounts
                    else "(none)"
                )
                sys_prompt = (
                    "You route WhatsApp bookkeeping messages for an accounting app. "
                    "Reply with ONE strict JSON object only (no prose, no markdown):\n"
                    "{\n"
                    '  "intent": "workspace_query" | "propose_action" | "approval_prompt" | '
                    '"clarification_note" | "help",\n'
                    '  "tools": subset of ["profit_loss","balance_sheet","cash_runway",'
                    '"receivables","payables","pending_work","party_lookup",'
                    '"document_lookup","recent_transactions"],\n'
                    '  "query_focus": "general" | "highest" | "second_highest" | "lowest" | '
                    '"most_overdue" | "upcoming" | "overdue_only" | "count" | "by_party",\n'
                    '  "period": "this_month" | "last_month" | "this_quarter" | "last_quarter" | '
                    '"this_year" | "last_year" | "custom",\n'
                    '  "start_date": "YYYY-MM-DD or null",\n'
                    '  "end_date": "YYYY-MM-DD or null",\n'
                    '  "party_query": "matched contact name or empty string",\n'
                    '  "document_query": "specific invoice/bill number or empty string",\n'
                    '  "action": null OR one of:\n'
                    '    {"action_type":"create_accounts","accounts":[{"name":"...",'
                    '"kind":"asset|liability|equity|income|expense",'
                    '"control":"ar|ap|loan_receivable|loan_payable|tax|clearing|null",'
                    '"code":"optional"}]}\n'
                    '    {"action_type":"send_report","report_type":"profit-loss|balance-sheet|'
                    'monthly-summary|yearly-summary","delivery":"whatsapp|email|both",'
                    '"recipient_email":"optional"}\n'
                    '    {"action_type":"create_contact","name":"...",'
                    '"roles":["customer|supplier|lender|borrower"],"email":"optional"}\n'
                    '    {"action_type":"create_draft","kind":"invoice|bill","party_name":"...",'
                    '"amount":"numeric","description":"...","due_days":14}\n'
                    '    {"action_type":"create_journal_draft","amount":"numeric",'
                    '"debit_account_hint":"...","credit_account_hint":"...","memo":"..."}\n'
                    '    {"action_type":"create_payment_draft","direction":"payment|receipt",'
                    '"party_name":"...","amount":"numeric","bank_account_hint":"cash",'
                    '"memo":"..."}\n'
                    '    {"action_type":"send_reminder","channel":"auto|whatsapp|slack|email",'
                    '"recipient_key":"...","recipient_email":"optional","target_label":"...",'
                    '"custom_message":"..."}\n'
                    '    {"action_type":"create_project","project_name":"...",'
                    '"customer_name":"..."}\n'
                    '    {"action_type":"unsupported_action","reason":"..."}\n'
                    "}\n"
                    "Rules:\n"
                    "- Questions about balances, profit, bills, invoices, contacts, or status -> "
                    "intent='workspace_query' with minimal tools.\n"
                    "- Commands to CREATE/ADD/MAKE/OPEN accounts, contacts, draft invoices/bills, "
                    "draft journals, draft payments/receipts, projects, OR to SEND/EMAIL a PDF "
                    "report or reminder -> intent='propose_action' with the matching `action` "
                    "(uses Preview -> YES confirmation; ledger drafts never auto-post).\n"
                    "- If `pending_proposal` is present and the user asks to edit/rename/change "
                    "it (e.g. 'rename them to X and Y' or 'make it Balance Sheet instead'), return "
                    "intent='propose_action' with the updated full `action` object.\n"
                    "- Requests to delete/void posted records, auto-post without review, or "
                    "close/lock periods -> intent='propose_action' with "
                    "action_type='unsupported_action'.\n"
                    "- Use conversation_history to resolve follow-ups like 'second highest?' or "
                    "'draft a bill for them'.\n"
                    f"- Today is {today.isoformat()}. Currency is {state['currency']}.\n"
                    f"- Known contacts: {party_hint}\n"
                    f"- Existing accounts: {acct_hint}"
                )
                sanitized_pending = (
                    json.loads(redact_personal_data(json.dumps(pending_proposal, default=str)))
                    if isinstance(pending_proposal, dict)
                    else None
                )
                router_payload = json.dumps(
                    {
                        "conversation_history": history[-4:],
                        "pending_proposal": sanitized_pending,
                        "current_message": redact_personal_data(safe_msg),
                    },
                    ensure_ascii=False,
                )
                parsed, _meta = llm.draft_json(
                    system_prompt=sys_prompt,
                    user_prompt=router_payload,
                )
                llm_intent = str(parsed.get("intent") or "").strip()
                # Normalize legacy create_draft LLM outputs into propose_action
                if llm_intent == "create_draft" and isinstance(parsed.get("draft"), dict):
                    llm_intent = "propose_action"
                    parsed["action"] = {"action_type": "create_draft", **parsed["draft"]}

                if llm_intent == "propose_action" and isinstance(parsed.get("action"), dict):
                    atype = str(parsed["action"].get("action_type") or "").strip()
                    if atype in wa_actions.VALID_ACTION_TYPES:
                        plan["intent"] = "propose_action"
                        plan["action"] = _restore_redacted_action_fields(
                            parsed["action"], safe_msg, pending_proposal
                        )
                        if isinstance(parsed.get("period"), str):
                            plan["period"] = parsed["period"]
                        if isinstance(parsed.get("start_date"), str):
                            plan["start_date"] = parsed["start_date"]
                        if isinstance(parsed.get("end_date"), str):
                            plan["end_date"] = parsed["end_date"]
                elif llm_intent in {
                    "help",
                    "approval_prompt",
                    "clarification_note",
                    "workspace_query",
                }:
                    # Don't let LLM downgrade a clear deterministic action into generic help
                    if not (llm_intent == "help" and plan.get("intent") == "propose_action"):
                        plan["intent"] = llm_intent
                        raw_tools = parsed.get("tools")
                        if isinstance(raw_tools, list):
                            valid = [str(t) for t in raw_tools if str(t) in _VALID_TOOLS]
                            if valid:
                                plan["tools"] = valid
                        raw_focus = str(parsed.get("query_focus") or "").strip()
                        if raw_focus in _VALID_FOCUSES:
                            plan["query_focus"] = raw_focus
                        if isinstance(parsed.get("period"), str):
                            plan["period"] = parsed["period"]
                        if isinstance(parsed.get("start_date"), str):
                            plan["start_date"] = parsed["start_date"]
                        if isinstance(parsed.get("end_date"), str):
                            plan["end_date"] = parsed["end_date"]
                        if (
                            isinstance(parsed.get("party_query"), str)
                            and parsed["party_query"].strip()
                        ):
                            plan["party_query"] = parsed["party_query"].strip()
                            if "party_lookup" not in plan.get("tools", []):
                                plan.setdefault("tools", []).append("party_lookup")
                        if (
                            isinstance(parsed.get("document_query"), str)
                            and parsed["document_query"].strip()
                        ):
                            plan["document_query"] = parsed["document_query"].strip()
                            if "document_lookup" not in plan.get("tools", []):
                                plan.setdefault("tools", []).append("document_lookup")
            except (AIModelError, Exception) as exc:
                logger.info("whatsapp.agent_router_fallback reason=%s", str(exc)[:120])

        s, e, lbl = resolve_date_range(
            today=today,
            period_key=str(plan.get("period") or ""),
            start_str=plan.get("start_date") if isinstance(plan.get("start_date"), str) else None,
            end_str=plan.get("end_date") if isinstance(plan.get("end_date"), str) else None,
            message_text=safe_msg,
        )
        return {
            "intent": plan["intent"],
            "tools": list(dict.fromkeys(plan.get("tools") or [])),
            "period_key": str(plan.get("period") or ""),
            "period_label": lbl,
            "start_date": s.isoformat(),
            "end_date": e.isoformat(),
            "party_query": str(plan.get("party_query") or ""),
            "document_query": str(plan.get("document_query") or ""),
            "query_focus": str(plan.get("query_focus") or _detect_query_focus(safe_msg)),
            "action_spec": plan.get("action") if isinstance(plan.get("action"), dict) else {},
            "message_text": safe_msg,
            "compose_attempts": 0,
            "verify_errors": [],
        }

    def route_after_classify(state: WhatsAppAgentState) -> str:
        intent = state.get("intent", "workspace_query")
        if intent in {
            "help",
            "approval_prompt",
            "clarification_note",
            "propose_action",
            "confirm_action",
            "cancel_action",
        }:
            return intent
        return "workspace_query"

    def render_help(state: WhatsAppAgentState) -> dict[str, Any]:
        return {
            "reply_text": _render_help_text(state["business_name"], state.get("locale", "en")),
            "result_intent": "help",
            "result_status": "processed",
        }

    def list_pending_approvals(state: WhatsAppAgentState) -> dict[str, Any]:
        bid = UUID(state["business_id"])
        _verify_rls_scope(db, bid)
        pending = _query_pending_work(db, bid)
        runs = pending["payment_runs"]
        if not runs:
            return {
                "reply_text": (
                    "No payment runs are currently awaiting approval.\n"
                    "When one is pending, reply: APPROVE <6-digit authenticator code>"
                ),
                "result_intent": "payment_approval_2fa",
                "result_status": "no_pending_run",
            }
        lines = "\n".join(
            f"- {r['name']} ({r['currency']} {r['amount']}) · ref `{r['id_prefix']}`" for r in runs
        )
        return {
            "reply_text": (
                f"*Pending Payment Runs ({len(runs)}):*\n{lines}\n\n"
                "To approve with 2FA, reply:\n`APPROVE <6-digit authenticator code>`"
            ),
            "result_intent": "payment_approval_2fa",
            "result_status": "awaiting_totp",
        }

    def save_clarification_note(state: WhatsAppAgentState) -> dict[str, Any]:
        bid = UUID(state["business_id"])
        _verify_rls_scope(db, bid)
        explicit_kind_raw = state.get("linked_entity_type")
        explicit_kind: comments_service.ResourceKind | None = (
            explicit_kind_raw  # type: ignore[assignment]
            if explicit_kind_raw
            in {"journal", "trade_document", "bank_transaction", "evidence", "estimate"}
            else None
        )
        explicit_id = UUID(state["linked_entity_id"]) if state.get("linked_entity_id") else None
        rk, rid, comment_body = _resolve_comment_target(
            db, bid, explicit_kind, explicit_id, state.get("message_text", "")
        )
        if rk is None or rid is None or not comment_body:
            return {
                "reply_text": (
                    "I couldn't find a recent transaction to attach that note to. "
                    "Use `REF trade_document:<id> <your note>` or ask about your books."
                ),
                "result_intent": "clarification_comment",
                "result_status": "no_target",
            }
        created = comments_service.create_comment(
            db,
            settings,
            actor_principal,
            bid,
            comments_service.CommentCreate(
                resource_kind=rk,
                resource_id=rid,
                body=f"[WhatsApp {state['from_phone']}] {comment_body}",
            ),
        )
        return {
            "reply_text": (
                f"Saved your note on {rk.replace('_', ' ')} ({str(rid)[:8]}). "
                "Visible in the workspace comment drawer."
            ),
            "result_intent": "clarification_comment",
            "result_status": "processed",
            "out_entity_type": rk,
            "out_entity_id": str(rid),
            "extra_meta": {"comment_id": created["id"]},
        }

    def prepare_action_proposal(state: WhatsAppAgentState) -> dict[str, Any]:
        bid = UUID(state["business_id"])
        pending = state.get("pending_proposal")
        prev_id = str(pending.get("proposal_id") or "") if isinstance(pending, dict) else ""
        return wa_actions.prepare_action_proposal(
            db=db,
            settings=settings,
            actor_principal=actor_principal,
            business_id=bid,
            business_name=state["business_name"],
            currency=state["currency"],
            today=date.fromisoformat(state["today"]),
            start_date=date.fromisoformat(state["start_date"]),
            end_date=date.fromisoformat(state["end_date"]),
            period_label=state.get("period_label", ""),
            action_spec=state.get("action_spec") or {},
            previous_proposal_id=prev_id,
        )

    def execute_confirmed_action(state: WhatsAppAgentState) -> dict[str, Any]:
        bid = UUID(state["business_id"])
        pending = state.get("pending_proposal")
        if not isinstance(pending, dict) or not pending.get("proposal_id"):
            return {
                "reply_text": (
                    "There is no pending action waiting for confirmation (or it expired after "
                    "20 minutes). Tell me what you'd like to do and I'll prepare a fresh preview."
                ),
                "result_intent": "action_no_pending",
                "result_status": "no_pending_action",
            }
        return wa_actions.execute_confirmed_proposal(
            db=db,
            settings=settings,
            actor_principal=actor_principal,
            business_id=bid,
            business_name=state["business_name"],
            currency=state["currency"],
            basis=state["basis"],
            today=date.fromisoformat(state["today"]),
            from_phone=state.get("from_phone", ""),
            proposal=pending,
        )

    def cancel_pending_action(state: WhatsAppAgentState) -> dict[str, Any]:
        pending = state.get("pending_proposal")
        if not isinstance(pending, dict) or not pending.get("proposal_id"):
            return {
                "reply_text": f"Nothing pending to cancel in *{state['business_name']}*.",
                "result_intent": "action_no_pending",
                "result_status": "no_pending_action",
            }
        pid = str(pending.get("proposal_id") or "")
        return {
            "reply_text": f"Cancelled — nothing was changed in *{state['business_name']}*.",
            "result_intent": "action_cancelled",
            "result_status": "cancelled",
            "extra_meta": {
                "resolved_proposal_id": pid,
                "proposal_outcome": "cancelled",
                "action_type": str(pending.get("action_type") or ""),
            },
        }

    def run_workspace_tools(state: WhatsAppAgentState) -> dict[str, Any]:
        bid = UUID(state["business_id"])
        _verify_rls_scope(db, bid)
        today = date.fromisoformat(state["today"])
        start = date.fromisoformat(state["start_date"])
        end = date.fromisoformat(state["end_date"])
        basis = state["basis"]
        locale = state.get("locale", "en")
        tools = state.get("tools") or ["profit_loss", "cash_runway"]

        data: dict[str, Any] = {}
        if "profit_loss" in tools:
            data["profit_loss"] = _query_profit_loss_summary(
                db, bid, start, end, basis, state["period_label"], today
            )
        if "balance_sheet" in tools:
            data["balance_sheet"] = _query_balance_sheet_summary(db, bid, end, basis)
        if "cash_runway" in tools:
            data["cash_runway"] = _query_cash_and_banks(db, bid, today, locale)
        if "receivables" in tools:
            data["receivables"] = _query_aging_summary(db, bid, today, "invoice")
        if "payables" in tools:
            data["payables"] = _query_aging_summary(db, bid, today, "bill")
        if "pending_work" in tools:
            data["pending_work"] = _query_pending_work(db, bid)
        if "party_lookup" in tools and state.get("party_query"):
            data["party_lookup"] = _query_party_lookup(db, bid, today, state["party_query"])
        if "document_lookup" in tools and state.get("document_query"):
            data["document_lookup"] = _query_document_lookup(
                db, bid, today, state["document_query"]
            )
        if "recent_transactions" in tools:
            data["recent_transactions"] = _query_recent_transactions(db, bid)

        det_reply = _format_deterministic_answer(
            business_name=state["business_name"],
            currency=state["currency"],
            period_label=state["period_label"],
            tool_data=data,
            query_focus=state.get("query_focus", "general"),
        )
        return {"tool_data": data, "deterministic_reply": det_reply}

    def compose_reply(state: WhatsAppAgentState) -> dict[str, Any]:
        det_reply = state.get("deterministic_reply") or "No ledger data found."
        tool_data = state.get("tool_data") or {}
        attempts = int(state.get("compose_attempts") or 0) + 1
        verify_errors = state.get("verify_errors") or []
        locale = state.get("locale", "en")

        # Keep exact deterministic cash digest for bare "BALANCE" command for speed & consistency
        if state.get("message_text", "").strip().upper() in _BALANCE_SET:
            return {
                "candidate_reply": det_reply,
                "candidate_used_llm": False,
                "compose_attempts": attempts,
                "reply_text": det_reply,
                "result_intent": "cash_balance_query",
                "result_status": "processed",
                "extra_meta": {
                    "langgraph": True,
                    "tools": state.get("tools", []),
                    "llm_formatted": False,
                },
            }

        default_lang = (
            "Urdu script (اردو)"
            if locale == "ur"
            else ("Roman Urdu" if locale == "ur-Latn" else "concise English")
        )
        correction_block = ""
        if verify_errors:
            correction_block = (
                f"\nCORRECTION REQUIRED: Your previous draft used unverified numeric tokens: "
                f"{verify_errors}. Rewrite your reply using ONLY numbers that appear verbatim in "
                "verified_ledger_data (keep exact 2 decimals on money amounts, never calculate "
                "new counts or differences not present in the JSON)."
            )

        system_prompt = (
            "You are Balanc, a sharp, factual WhatsApp CFO & bookkeeping assistant.\n"
            f"Language: Match the user's message language (English, Roman Urdu, or Urdu); "
            f"if ambiguous, reply in {default_lang}.\n"
            "Response style:\n"
            "- DIRECT ANSWER FIRST: Answer the exact question asked in the first sentence.\n"
            "- If the user asks for a single specific item (e.g., highest bill, lowest bill, "
            "most overdue bill, 2nd highest, a specific invoice/bill, or one customer/vendor), "
            "lead with that exact item (number, contact name, amount, due date, days overdue) "
            "and keep the whole reply to 2-4 crisp lines. Do NOT dump an entire list.\n"
            "- Only show a short bullet list (up to 5-6 items) when the user asks to list bills, "
            "invoices, expenses, or asks for a general overview.\n"
            "- WhatsApp-friendly formatting: *bold* for key names/amounts, clean `-` bullets, "
            "under 950 characters. Never use markdown tables or `#` headers.\n"
            "- STRICT ACCURACY RULE: ONLY use numbers that appear verbatim in "
            "`verified_ledger_data` (including exact amounts with 2 decimals, counts, "
            "`days_overdue`, `days_until_due`, and percentages). Never invent, estimate, "
            "round differently, or compute new numbers.\n"
            'Return ONE JSON object with exactly one key: {"reply": "..."}.'
            f"{correction_block}"
        )
        user_prompt = json.dumps(
            {
                "business": state["business_name"],
                "currency": state["currency"],
                "today": state["today"],
                "query_focus": state.get("query_focus", "general"),
                "conversation_history": (state.get("conversation_history") or [])[-3:],
                "question": redact_personal_data(state.get("message_text", "")),
                "verified_ledger_data": tool_data,
            },
            default=str,
            ensure_ascii=False,
        )
        res = llm.generate_structured(
            feature_id="whatsapp_langgraph_qa",
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            fallback_payload={"reply": det_reply},
            text_fields=frozenset({"reply"}),
        )
        candidate = str(res.structured.get("reply") or "").strip()
        used_llm = bool(candidate) and not res.fallback_used
        return {
            "candidate_reply": candidate if used_llm else det_reply,
            "candidate_used_llm": used_llm,
            "compose_attempts": attempts,
        }

    def verify_reply(state: WhatsAppAgentState) -> dict[str, Any]:
        det_reply = state.get("deterministic_reply") or "No ledger data found."
        if state.get("result_intent") == "cash_balance_query":
            return {"verify_errors": []}

        candidate = str(state.get("candidate_reply") or "").strip()
        used_llm = bool(state.get("candidate_used_llm"))
        attempts = int(state.get("compose_attempts") or 1)
        tool_data = state.get("tool_data") or {}

        if not used_llm or not candidate:
            return {
                "reply_text": det_reply,
                "result_intent": "ai_workspace_query",
                "result_status": "processed",
                "verify_errors": [],
                "extra_meta": {
                    "langgraph": True,
                    "tools": state.get("tools", []),
                    "query_focus": state.get("query_focus", "general"),
                    "llm_formatted": False,
                    "compose_attempts": attempts,
                    "period_label": state.get("period_label", ""),
                },
            }

        allowed = collect_allowed_numbers(
            findings=[],
            severity_summary={},
            loaded_data_summary=tool_data,
            period={
                "start_date": state.get("start_date", ""),
                "end_date": state.get("end_date", ""),
                "today": state.get("today", ""),
            },
        )
        invented = verify_no_invented_numbers(candidate, allowed)
        if not invented:
            return {
                "reply_text": candidate[:1500],
                "result_intent": "ai_workspace_query",
                "result_status": "processed",
                "verify_errors": [],
                "extra_meta": {
                    "langgraph": True,
                    "tools": state.get("tools", []),
                    "query_focus": state.get("query_focus", "general"),
                    "llm_formatted": True,
                    "compose_attempts": attempts,
                    "period_label": state.get("period_label", ""),
                },
            }

        if attempts < 2:
            logger.info(
                "whatsapp.agent_numeric_guard_retry attempt=%s invented=%s",
                attempts,
                invented[:6],
            )
            return {"verify_errors": invented[:6]}

        logger.warning(
            "whatsapp.agent_numeric_guard_fallback attempts=%s invented=%s",
            attempts,
            invented[:6],
        )
        return {
            "reply_text": det_reply,
            "result_intent": "ai_workspace_query",
            "result_status": "processed",
            "verify_errors": [],
            "extra_meta": {
                "langgraph": True,
                "tools": state.get("tools", []),
                "query_focus": state.get("query_focus", "general"),
                "llm_formatted": False,
                "compose_attempts": attempts,
                "period_label": state.get("period_label", ""),
            },
        }

    def route_after_verify(state: WhatsAppAgentState) -> str:
        if state.get("verify_errors") and int(state.get("compose_attempts") or 0) < 2:
            return "retry"
        return "done"

    workflow = StateGraph(WhatsAppAgentState)
    workflow.add_node("load_conversation_memory", load_conversation_memory)
    workflow.add_node("classify_and_plan", classify_and_plan)
    workflow.add_node("render_help", render_help)
    workflow.add_node("list_pending_approvals", list_pending_approvals)
    workflow.add_node("save_clarification_note", save_clarification_note)
    workflow.add_node("prepare_action_proposal", prepare_action_proposal)
    workflow.add_node("execute_confirmed_action", execute_confirmed_action)
    workflow.add_node("cancel_pending_action", cancel_pending_action)
    workflow.add_node("run_workspace_tools", run_workspace_tools)
    workflow.add_node("compose_reply", compose_reply)
    workflow.add_node("verify_reply", verify_reply)

    workflow.add_edge(START, "load_conversation_memory")
    workflow.add_edge("load_conversation_memory", "classify_and_plan")
    workflow.add_conditional_edges(
        "classify_and_plan",
        route_after_classify,
        {
            "help": "render_help",
            "approval_prompt": "list_pending_approvals",
            "clarification_note": "save_clarification_note",
            "propose_action": "prepare_action_proposal",
            "confirm_action": "execute_confirmed_action",
            "cancel_action": "cancel_pending_action",
            "workspace_query": "run_workspace_tools",
        },
    )
    workflow.add_edge("run_workspace_tools", "compose_reply")
    workflow.add_edge("compose_reply", "verify_reply")
    workflow.add_conditional_edges(
        "verify_reply",
        route_after_verify,
        {
            "retry": "compose_reply",
            "done": END,
        },
    )
    workflow.add_edge("render_help", END)
    workflow.add_edge("list_pending_approvals", END)
    workflow.add_edge("save_clarification_note", END)
    workflow.add_edge("prepare_action_proposal", END)
    workflow.add_edge("execute_confirmed_action", END)
    workflow.add_edge("cancel_pending_action", END)
    return workflow.compile()


def run_whatsapp_langgraph_agent(
    db: Session,
    settings: Settings,
    *,
    business_id: UUID,
    user_id: UUID,
    from_phone: str,
    locale: str,
    message_text: str,
    actor_principal: Principal,
    linked_entity_type: str | None = None,
    linked_entity_id: UUID | None = None,
    adapter: GroqModelAdapter | None = None,
) -> dict[str, Any]:
    """Execute the LangGraph WhatsApp Finance Agent for a single verified inbound message."""
    business = get_business(db, business_id)
    today = business_today(business)
    graph = build_whatsapp_agent_graph(
        db=db,
        settings=settings,
        actor_principal=actor_principal,
        adapter=adapter,
    )
    initial: WhatsAppAgentState = {
        "business_id": str(business_id),
        "business_name": business.name,
        "currency": business.currency.upper(),
        "basis": business.basis,
        "today": today.isoformat(),
        "user_id": str(user_id),
        "from_phone": from_phone,
        "locale": locale,
        "message_text": message_text,
        "linked_entity_type": linked_entity_type,
        "linked_entity_id": str(linked_entity_id) if linked_entity_id else None,
    }
    final_state: dict[str, Any] = graph.invoke(initial)
    out_eid = final_state.get("out_entity_id")
    return {
        "intent": str(final_state.get("result_intent") or "ai_workspace_query"),
        "status": str(final_state.get("result_status") or "processed"),
        "reply_text": str(final_state.get("reply_text") or ""),
        "linked_entity_type": final_state.get("out_entity_type"),
        "linked_entity_id": UUID(str(out_eid)) if out_eid else None,
        "extra_meta": dict(final_state.get("extra_meta") or {}),
    }
