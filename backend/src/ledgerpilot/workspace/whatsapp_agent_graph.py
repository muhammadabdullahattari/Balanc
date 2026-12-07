"""LangGraph 2-Way WhatsApp Finance Agent (Workspace Q&A + Draft Creation + Safe Actions).

Connects live Meta WhatsApp Cloud API messages to a typed LangGraph StateGraph backed by:
- Strictly tenant-RLS-scoped deterministic accounting tools (P&L, Balance Sheet, Cash & Runway,
  AR/AP Aging, Pending Drafts/Approvals, Party Lookup, Recent Transactions)
- Groq LLM intent/date-range routing and natural-language WhatsApp reply composition
  (English, Roman Urdu, and Urdu) with `verify_no_invented_numbers` numeric hallucination guard
- Safe human-reviewed draft invoice/bill creation into `app.source_drafts` (never auto-posted)
- Explicit `NOTE` / `REF` clarification notes and `APPROVE` guidance without hijacking questions
"""

from __future__ import annotations

import calendar
import json
import logging
import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, TypedDict
from uuid import UUID, uuid4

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
from ledgerpilot.audit.service import record
from ledgerpilot.config import Settings
from ledgerpilot.identity.dependencies import Principal
from ledgerpilot.notifications.cash_warning import WarningLocale, evaluate_cash_warnings
from ledgerpilot.reports import service as reports_service
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.tenancy.service import authorize, business_today, get_business
from ledgerpilot.workspace import comments as comments_service
from ledgerpilot.workspace.p3_automation import _insert_document_create_draft

logger = logging.getLogger("ledgerpilot.operations")

WhatsAppAgentIntent = Literal[
    "help",
    "approval_prompt",
    "clarification_note",
    "create_draft",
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
        "recent_transactions",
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

    intent: WhatsAppAgentIntent
    tools: list[str]
    period_key: str
    period_label: str
    start_date: str
    end_date: str
    party_query: str
    draft_spec: dict[str, Any]

    tool_data: dict[str, Any]
    deterministic_reply: str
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

    # Check explicit month name like "in november", "october 2026"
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

    # Default: current month to date
    return (
        date(today.year, today.month, 1),
        today,
        f"{calendar.month_name[today.month]} {today.year}",
    )


def _fallback_classify(message: str, known_parties: list[str]) -> dict[str, Any]:
    """Deterministic keyword classifier used when Groq is unavailable or in test mode."""
    clean = message.strip()
    upper = clean.upper()
    low = clean.lower()

    if not clean or upper in _GREETING_SET:
        return {"intent": "help", "tools": []}
    if _APPROVE_WORD_RE.match(clean):
        return {"intent": "approval_prompt", "tools": []}
    if (
        _REF_COMMENT_RE.match(clean)
        or _EXPLICIT_NOTE_RE.match(clean)
        or _CLARIFICATION_PHRASE_RE.match(clean)
    ):
        return {"intent": "clarification_note", "tools": []}
    if upper in _BALANCE_SET:
        return {"intent": "workspace_query", "tools": ["cash_runway"]}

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
        return {
            "intent": "create_draft",
            "tools": [],
            "draft": {
                "kind": kind,
                "party_name": matched_party,
                "amount": amt_match or "",
                "description": desc[:200],
                "due_days": 14,
            },
        }

    tools: list[str] = []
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

    if not tools:
        tools = ["profit_loss", "cash_runway", "receivables", "payables", "pending_work"]

    return {
        "intent": "workspace_query",
        "tools": tools,
        "party_query": party_query,
    }


def _match_existing_party(
    db: Session, bid: UUID, raw_name: str, expected_role: Literal["customer", "supplier"]
) -> str:
    """Resolve a user-supplied contact name to the exact existing party name when possible."""
    cleaned = raw_name.strip()
    if not cleaned:
        return ""
    rows = (
        db.execute(
            text(
                """
                SELECT name, roles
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
    low = cleaned.lower()
    # 1. Exact case-insensitive match with compatible role
    for r in rows:
        name = str(r["name"] or "")
        roles = r["roles"] if isinstance(r["roles"], list) else []
        if name.lower() == low and expected_role in roles:
            return name
    # 2. Substring match with compatible role
    for r in rows:
        name = str(r["name"] or "")
        roles = r["roles"] if isinstance(r["roles"], list) else []
        if expected_role in roles and (low in name.lower() or name.lower() in low):
            return name
    return cleaned[:160]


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
            "آپ اپنے اکاؤنٹس کے بارے میں کوئی بھی سوال پوچھ سکتے ہیں:\n"
            "- پچھلے مہینے کا منافع کتنا تھا؟\n"
            "- کس گاہک کے پیسے باقی ہیں؟\n"
            "- BALANCE -> نقدی اور کیش فلو\n"
            "- رسید کی تصویر/PDF بھیجیں -> ڈرافٹ بل بن جائے گا\n"
            "- APPROVE <6-digit code> -> پیمنٹ رن منظور کریں\n"
            "- NOTE <تفصیل> -> ٹرانزیکشن پر نوٹ محفوظ کریں"
        )
    if locale == "ur-Latn":
        return (
            f"*{business_name} — Balanc AI WhatsApp*\n"
            "Apne accounts ke bare mein kuch bhi poochain:\n"
            '- "Pichle mahine ka net profit kitna tha?"\n'
            '- "Kis customer ke paise baqi hain?"\n'
            '- "BALANCE" -> cash aur 6-week runway\n'
            '- "Create draft invoice for <Customer> for <Amount> <Detail>"\n'
            "- Receipt photo/PDF bhejain -> draft bill ban jayega\n"
            "- APPROVE <6-digit code> -> payment run approve karain\n"
            "- NOTE <text> -> transaction par note save karain"
        )
    return (
        f"*{business_name} — Balanc AI WhatsApp*\n"
        "Ask anything about your books in plain English, Roman Urdu, or Urdu:\n"
        '- "What was the net profit last month?"\n'
        '- "Who owes me money?" / "Show overdue bills"\n'
        '- "What is pending my approval?"\n'
        '- "BALANCE" -> cash & 6-week runway\n'
        '- "Create draft invoice for <Customer> for <Amount> <Description>"\n'
        "- Forward a receipt photo/PDF -> creates a reviewable draft bill\n"
        "- APPROVE <6-digit TOTP> -> approve pending payment run\n"
        "- NOTE <text> -> attach a comment to the latest entry"
    )


def _format_deterministic_answer(
    *,
    business_name: str,
    currency: str,
    period_label: str,
    tool_data: dict[str, Any],
) -> str:
    """Build a concise, 100% ledger-exact WhatsApp fallback reply from computed tool outputs."""
    parts: list[str] = [f"*{business_name}* ({currency})"]

    pl = tool_data.get("profit_loss")
    if isinstance(pl, dict):
        parts.append(
            f"*Profit & Loss ({pl['period_label']}):*\n"
            f"- Revenue: {_fmt_money(pl['income'], currency)}\n"
            f"- Expenses: {_fmt_money(pl['expense'], currency)}\n"
            f"- Net Profit: {_fmt_money(pl['net_profit'], currency)}"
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
            f"*Receivables (Customers Owe You):*\n"
            f"- Open total: {_fmt_money(ar['total_open'], currency)} "
            f"({ar['open_count']} invoices, {ar['overdue_count']} overdue)"
        )
        top_ar = ar.get("top_items") or []
        if top_ar:
            lines = "\n".join(
                f"  - #{it['number']} {it['party_name']}: "
                f"{_fmt_money(it['outstanding'], currency)} (due {it['due_date']})"
                for it in top_ar[:5]
            )
            parts.append(lines)

    ap = tool_data.get("payables")
    if isinstance(ap, dict):
        parts.append(
            f"*Payables (Bills You Owe):*\n"
            f"- Open total: {_fmt_money(ap['total_open'], currency)} "
            f"({ap['open_count']} bills, {ap['overdue_count']} overdue)"
        )
        top_ap = ap.get("top_items") or []
        if top_ap:
            lines = "\n".join(
                f"  - #{it['number']} {it['party_name']}: "
                f"{_fmt_money(it['outstanding'], currency)} (due {it['due_date']})"
                for it in top_ap[:5]
            )
            parts.append(lines)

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
            parts.append(
                f"*Contact: {m['name']}*\n"
                f"- Open receivable: {_fmt_money(m['open_receivable'], currency)} "
                f"({m['open_invoice_count']} invoices)\n"
                f"- Open payable: {_fmt_money(m['open_payable'], currency)} "
                f"({m['open_bill_count']} bills)"
            )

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


def _query_aging_summary(
    db: Session, bid: UUID, as_of: date, kind: Literal["invoice", "bill"]
) -> dict[str, Any]:
    raw = reports_service.aging(db, bid, as_of, kind)
    items = raw.get("items") or []
    party_ids = list({str(it["party_id"]) for it in items if it.get("party_id")})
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

    overdue_items = [it for it in items if it.get("bucket") not in {"current", "credit"}]
    overdue_total = sum((Decimal(str(it["outstanding"])) for it in overdue_items), Decimal("0"))
    sorted_items = sorted(items, key=lambda it: Decimal(str(it["outstanding"])), reverse=True)
    top_items = [
        {
            "number": str(it["number"]),
            "party_name": party_names.get(str(it["party_id"]), "Contact"),
            "outstanding": f"{Decimal(str(it['outstanding'])).quantize(Decimal('0.01')):.2f}",
            "due_date": (
                it["due_date"].isoformat()
                if hasattr(it["due_date"], "isoformat")
                else str(it["due_date"])
            ),
            "bucket": str(it["bucket"]),
        }
        for it in sorted_items[:8]
    ]
    return {
        "total_open": f"{Decimal(str(raw['total'])).quantize(Decimal('0.01')):.2f}",
        "open_count": len(items),
        "overdue_count": len(overdue_items),
        "overdue_total": f"{overdue_total.quantize(Decimal('0.01')):.2f}",
        "top_items": top_items,
    }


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
    items = pl.get("items") or []
    top_inc = sorted(
        (i for i in items if i["kind"] == "income" and Decimal(str(i["amount"])) != 0),
        key=lambda i: abs(Decimal(str(i["amount"]))),
        reverse=True,
    )[:5]
    top_exp = sorted(
        (i for i in items if i["kind"] == "expense" and Decimal(str(i["amount"])) != 0),
        key=lambda i: abs(Decimal(str(i["amount"]))),
        reverse=True,
    )[:5]
    out: dict[str, Any] = {
        "period_label": period_label,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "basis": basis,
        "income": f"{inc:.2f}",
        "expense": f"{exp:.2f}",
        "net_profit": f"{net:.2f}",
        "top_income": [
            {"name": str(i["name"]), "amount": f"{Decimal(str(i['amount'])):.2f}"} for i in top_inc
        ],
        "top_expenses": [
            {"name": str(i["name"]), "amount": f"{Decimal(str(i['amount'])):.2f}"} for i in top_exp
        ],
    }
    # If the queried range has zero activity (e.g. last month before books started), also give YTD
    if inc == Decimal("0.00") and exp == Decimal("0.00"):
        ytd_start = date(today.year, 1, 1)
        if ytd_start != start or today != end:
            ytd = reports_service.financial(db, bid, ytd_start, today, basis, "profit-loss")
            ytd_inc = Decimal(str(ytd["income"])).quantize(Decimal("0.01"))
            ytd_exp = Decimal(str(ytd["expense"])).quantize(Decimal("0.01"))
            ytd_net = Decimal(str(ytd["net_profit"])).quantize(Decimal("0.01"))
            if ytd_inc != Decimal("0.00") or ytd_exp != Decimal("0.00"):
                out["alternate_period"] = {
                    "period_label": f"{today.year} YTD",
                    "income": f"{ytd_inc:.2f}",
                    "expense": f"{ytd_exp:.2f}",
                    "net_profit": f"{ytd_net:.2f}",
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
                LIMIT 8
                """
            ),
            {"bid": bid},
        )
        .mappings()
        .all()
    )
    return {
        "current_cash": f"{Decimal(str(warn['current_cash'])).quantize(Decimal('0.01')):.2f}",
        "lowest_projected_balance": (
            f"{Decimal(str(warn['lowest_projected_balance'])).quantize(Decimal('0.01')):.2f}"
        ),
        "severity": str(warn.get("severity") or "ok"),
        "bank_accounts": [
            {
                "code": str(r["code"]),
                "name": str(r["name"]),
                "balance": f"{Decimal(str(r['bal'])).quantize(Decimal('0.01')):.2f}",
            }
            for r in bank_rows
        ],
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
        p_ar = [it for it in ar if str(it["party_id"]) == pid]
        p_ap = [it for it in ap if str(it["party_id"]) == pid]
        matches.append(
            {
                "name": str(p["name"]),
                "open_receivable": (
                    f"{sum((Decimal(str(i['outstanding'])) for i in p_ar), Decimal('0')):.2f}"
                ),
                "open_invoice_count": len(p_ar),
                "open_payable": (
                    f"{sum((Decimal(str(i['outstanding'])) for i in p_ap), Decimal('0')):.2f}"
                ),
                "open_bill_count": len(p_ap),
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
                LIMIT 8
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
    """Compile the LangGraph StateGraph for 2-way WhatsApp bookkeeping & Q&A."""
    llm = adapter or GroqModelAdapter(settings)

    def classify_and_plan(state: WhatsAppAgentState) -> dict[str, Any]:
        bid = UUID(state["business_id"])
        today = date.fromisoformat(state["today"])
        safe_msg, _ = sanitize_untrusted_text(state.get("message_text", ""), max_length=1200)
        known_parties = _load_known_party_names(db, bid)

        # Fast deterministic path for exact commands / greetings / explicit notes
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
                "message_text": safe_msg,
            }

        plan: dict[str, Any] = _fallback_classify(safe_msg, known_parties)

        # Use Groq LLM router when available to handle complex natural questions / Urdu / drafts
        try:
            party_hint = ", ".join(known_parties[:35]) if known_parties else "(none)"
            sys_prompt = (
                "You route WhatsApp bookkeeping messages for an accounting app. "
                "Reply with ONE strict JSON object only (no prose, no markdown):\n"
                "{\n"
                '  "intent": "workspace_query" | "create_draft" | "approval_prompt" | '
                '"clarification_note" | "help",\n'
                '  "tools": subset of ["profit_loss","balance_sheet","cash_runway",'
                '"receivables","payables","pending_work","party_lookup","recent_transactions"],\n'
                '  "period": "this_month" | "last_month" | "this_quarter" | "last_quarter" | '
                '"this_year" | "last_year" | "custom",\n'
                '  "start_date": "YYYY-MM-DD or null",\n'
                '  "end_date": "YYYY-MM-DD or null",\n'
                '  "party_query": "matched contact name or empty string",\n'
                '  "draft": {"kind":"invoice|bill","party_name":"...",'
                '"amount":"numeric string","description":"...","due_days":14} or null\n'
                "}\n"
                "Rules:\n"
                "- Any question about profit, sales, expenses, cash, balances, invoices, bills, "
                "who owes money, assets, drafts, or status MUST be intent='workspace_query'.\n"
                "- Requests to create/draft/make an invoice or bill MUST be intent='create_draft' "
                "(never auto-posted).\n"
                "- Only use clarification_note if the user explicitly gives a note "
                "about an existing transaction.\n"
                f"- Today is {today.isoformat()}. Currency is {state['currency']}.\n"
                f"- Known contacts: {party_hint}"
            )
            parsed, _meta = llm.draft_json(
                system_prompt=sys_prompt,
                user_prompt=redact_personal_data(safe_msg),
            )
            llm_intent = str(parsed.get("intent") or "").strip()
            if llm_intent in {
                "help",
                "approval_prompt",
                "clarification_note",
                "create_draft",
                "workspace_query",
            }:
                plan["intent"] = llm_intent
                raw_tools = parsed.get("tools")
                if isinstance(raw_tools, list):
                    valid = [str(t) for t in raw_tools if str(t) in _VALID_TOOLS]
                    if valid:
                        plan["tools"] = valid
                if isinstance(parsed.get("period"), str):
                    plan["period"] = parsed["period"]
                if isinstance(parsed.get("start_date"), str):
                    plan["start_date"] = parsed["start_date"]
                if isinstance(parsed.get("end_date"), str):
                    plan["end_date"] = parsed["end_date"]
                if isinstance(parsed.get("party_query"), str) and parsed["party_query"].strip():
                    plan["party_query"] = parsed["party_query"].strip()
                    if "party_lookup" not in plan.get("tools", []):
                        plan.setdefault("tools", []).append("party_lookup")
                if isinstance(parsed.get("draft"), dict) and llm_intent == "create_draft":
                    plan["draft"] = parsed["draft"]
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
            "draft_spec": plan.get("draft") if isinstance(plan.get("draft"), dict) else {},
            "message_text": safe_msg,
        }

    def route_after_classify(state: WhatsAppAgentState) -> str:
        intent = state.get("intent", "workspace_query")
        if intent in {"help", "approval_prompt", "clarification_note", "create_draft"}:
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

    def execute_draft_creation(state: WhatsAppAgentState) -> dict[str, Any]:
        bid = UUID(state["business_id"])
        uid = UUID(state["user_id"])
        _verify_rls_scope(db, bid)
        try:
            authorize(db, actor_principal, bid, {"owner", "accountant", "bookkeeper"})
        except DomainError as exc:
            return {
                "reply_text": f"Cannot create draft: {exc.message}",
                "result_intent": "draft_create_denied",
                "result_status": "rejected_policy",
            }

        spec = state.get("draft_spec") or {}
        raw_kind = str(spec.get("kind") or "invoice").strip().lower()
        kind: Literal["invoice", "bill"] = "bill" if raw_kind == "bill" else "invoice"
        raw_party = str(spec.get("party_name") or "").strip()
        raw_amt = str(spec.get("amount") or "").replace(",", "").strip()
        raw_desc = str(spec.get("description") or "").strip() or (
            "WhatsApp draft invoice" if kind == "invoice" else "WhatsApp draft bill"
        )
        try:
            due_days = max(0, min(180, int(spec.get("due_days") or 14)))
        except (TypeError, ValueError):
            due_days = 14

        amount_dec = Decimal("0")
        if raw_amt:
            try:
                amount_dec = Decimal(raw_amt).quantize(Decimal("0.01"))
            except InvalidOperation:
                amount_dec = Decimal("0")

        if not raw_party or amount_dec <= Decimal("0"):
            return {
                "reply_text": (
                    "To create a reviewable draft, include both the contact name and amount.\n"
                    'Example: `"Create draft invoice for Balanc Test Customer LLC '
                    'for 25000 consulting"`\n'
                    'Or: `"Create draft bill for K-Electric for 18500 electricity"`'
                ),
                "result_intent": "draft_create_needs_info",
                "result_status": "needs_info",
            }

        role: Literal["customer", "supplier"] = "customer" if kind == "invoice" else "supplier"
        matched_party = _match_existing_party(db, bid, raw_party, role)
        today = date.fromisoformat(state["today"])
        due_date = today + timedelta(days=due_days)
        prefix = "WA-INV" if kind == "invoice" else "WA-BILL"
        doc_number = f"{prefix}-{uuid4().hex[:6].upper()}"
        draft_id = _insert_document_create_draft(
            db=db,
            business_id=bid,
            actor_id=uid,
            kind=kind,
            number=doc_number,
            party_name=matched_party,
            accounting_date=today,
            due_date=due_date,
            total_amount=amount_dec,
            description=raw_desc[:240],
            idempotency_key=f"wa-draft-{uuid4().hex[:20]}",
        )
        record(db, uid, "whatsapp.draft_created", bid, draft_id)
        label = "Invoice" if kind == "invoice" else "Supplier Bill"
        role_lbl = "Customer" if kind == "invoice" else "Supplier"
        return {
            "reply_text": (
                f"*Draft {label} Created (Pending Review)*\n"
                f"- Number: {doc_number}\n"
                f"- {role_lbl}: {matched_party}\n"
                f"- Amount: {_fmt_money(amount_dec, state['currency'])}\n"
                f"- Description: {raw_desc[:120]}\n"
                f"- Due date: {due_date.isoformat()}\n\n"
                "Review & approve in Balanc -> Draft review (/drafts). "
                "Nothing is posted to the ledger until you approve it."
            ),
            "result_intent": f"draft_{kind}_created",
            "result_status": "processed",
            "out_entity_type": "source_draft",
            "out_entity_id": str(draft_id),
            "extra_meta": {"source_draft_id": str(draft_id), "draft_kind": kind},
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
        if "recent_transactions" in tools:
            data["recent_transactions"] = _query_recent_transactions(db, bid)

        det_reply = _format_deterministic_answer(
            business_name=state["business_name"],
            currency=state["currency"],
            period_label=state["period_label"],
            tool_data=data,
        )
        return {"tool_data": data, "deterministic_reply": det_reply}

    def compose_reply(state: WhatsAppAgentState) -> dict[str, Any]:
        det_reply = state.get("deterministic_reply") or "No ledger data found."
        tool_data = state.get("tool_data") or {}
        locale = state.get("locale", "en")
        lang_instruction = (
            "Reply in clear Urdu script (اردو)."
            if locale == "ur"
            else (
                "Reply in clear Roman Urdu."
                if locale == "ur-Latn"
                else "Reply in clear, concise English."
            )
        )

        # Keep exact deterministic cash digest for bare "BALANCE" command for speed & consistency
        if state.get("message_text", "").strip().upper() in _BALANCE_SET:
            return {
                "reply_text": det_reply,
                "result_intent": "cash_balance_query",
                "result_status": "processed",
                "extra_meta": {"langgraph": True, "tools": state.get("tools", [])},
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
        system_prompt = (
            "You are Balanc, a strictly factual WhatsApp accounting assistant. "
            f"{lang_instruction} "
            "Answer the user's question directly and concisely (under 1100 characters, "
            "WhatsApp friendly using *bold* and short bullets). "
            "STRICT RULE: ONLY use numbers that appear verbatim in the provided JSON data. "
            "Never estimate, round differently, or invent any number. "
            'Return JSON with exactly one key: {"reply": "..."}.'
        )
        user_prompt = json.dumps(
            {
                "business": state["business_name"],
                "currency": state["currency"],
                "question": redact_personal_data(state.get("message_text", "")),
                "verified_ledger_data": tool_data,
            },
            default=str,
        )
        res = llm.generate_structured(
            feature_id="whatsapp_langgraph_qa",
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            fallback_payload={"reply": det_reply},
        )
        candidate = str(res.structured.get("reply") or "").strip()
        used_llm = False
        if candidate and not res.fallback_used:
            invented = verify_no_invented_numbers(candidate, allowed)
            if not invented:
                final_reply = candidate[:1500]
                used_llm = True
            else:
                logger.warning(
                    "whatsapp.agent_numeric_guard_fallback invented=%s",
                    invented[:5],
                )
                final_reply = det_reply
        else:
            final_reply = det_reply

        return {
            "reply_text": final_reply,
            "result_intent": "ai_workspace_query",
            "result_status": "processed",
            "extra_meta": {
                "langgraph": True,
                "tools": state.get("tools", []),
                "llm_formatted": used_llm,
                "period_label": state.get("period_label", ""),
            },
        }

    workflow = StateGraph(WhatsAppAgentState)
    workflow.add_node("classify_and_plan", classify_and_plan)
    workflow.add_node("render_help", render_help)
    workflow.add_node("list_pending_approvals", list_pending_approvals)
    workflow.add_node("save_clarification_note", save_clarification_note)
    workflow.add_node("execute_draft_creation", execute_draft_creation)
    workflow.add_node("run_workspace_tools", run_workspace_tools)
    workflow.add_node("compose_reply", compose_reply)

    workflow.add_edge(START, "classify_and_plan")
    workflow.add_conditional_edges(
        "classify_and_plan",
        route_after_classify,
        {
            "help": "render_help",
            "approval_prompt": "list_pending_approvals",
            "clarification_note": "save_clarification_note",
            "create_draft": "execute_draft_creation",
            "workspace_query": "run_workspace_tools",
        },
    )
    workflow.add_edge("run_workspace_tools", "compose_reply")
    workflow.add_edge("compose_reply", END)
    workflow.add_edge("render_help", END)
    workflow.add_edge("list_pending_approvals", END)
    workflow.add_edge("save_clarification_note", END)
    workflow.add_edge("execute_draft_creation", END)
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
