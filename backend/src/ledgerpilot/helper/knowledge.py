# ruff: noqa: E501
"""Curated in-app Help Knowledge Base for Pilo (LedgerPilot's animated guide).

Every answer, deep link, and spotlight walkthrough step is grounded in these
structured articles so the helper never invents features or modifies books.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class TourStep:
    target: str  # matches data-help-id="..." on a live UI element
    route: str
    title: str
    body: str


@dataclass(frozen=True)
class HelpLink:
    label: str
    route: str


@dataclass(frozen=True)
class HelpArticle:
    id: str
    title: str
    route: str
    keywords: tuple[str, ...]
    summary: str
    steps: tuple[str, ...]
    roles: tuple[str, ...] = ("owner", "accountant", "bookkeeper", "reviewer", "viewer")
    hosted_guard: str | None = None
    hosted_note: str | None = None
    links: tuple[HelpLink, ...] = ()
    tour: tuple[TourStep, ...] = ()


HELP_ARTICLES: tuple[HelpArticle, ...] = (
    HelpArticle(
        id="getting-started",
        title="Getting started & Workspace Overview",
        route="/",
        keywords=(
            "start",
            "overview",
            "dashboard",
            "home",
            "workspace",
            "navigate",
            "menu",
            "shortcut",
            "jump",
            "ctrl+k",
            "command palette",
            "shuru",
            "jaiza",
            "جائزہ",
        ),
        summary=(
            "The Overview page shows your live cash balance, receivables, payables, "
            "and tasks needing attention. Use the left sidebar or press Ctrl+K to jump "
            "to any page quickly."
        ),
        steps=(
            "Check Overview for balances, open invoices/bills, and bank lines waiting for review.",
            "Press Ctrl+K (or click Jump to…) to search and open any workspace page instantly.",
            "Click your workspace name at the top of the sidebar whenever you want to switch businesses.",
        ),
        links=(
            HelpLink("Open Overview", "/"),
            HelpLink("Open Settings", "/settings"),
        ),
        tour=(
            TourStep(
                target="nav-command-palette",
                route="/",
                title="Jump anywhere fast",
                body="Click here or press Ctrl+K anytime to search and jump to any feature in LedgerPilot.",
            ),
            TourStep(
                target="nav-language-select",
                route="/",
                title="Switch language (EN / اردو / Roman Urdu)",
                body="Switch the entire workspace between English, Urdu (RTL), and Roman Urdu here.",
            ),
            TourStep(
                target="nav-theme-toggle",
                route="/",
                title="Light or dark theme",
                body="Toggle between warm parchment light mode and dark mode whenever you like.",
            ),
        ),
    ),
    HelpArticle(
        id="sales-invoices",
        title="Sales Invoices, Credit Notes & Payment Links",
        route="/sales",
        keywords=(
            "invoice",
            "sales",
            "customer",
            "credit note",
            "receipt",
            "payment link",
            "stripe",
            "raast",
            "estimate",
            "quote",
            "recurring",
            "farokht",
            "فروخت",
            "bill banana",
        ),
        summary=(
            "Create customer invoices, immediate sales receipts, customer credit notes, "
            "estimates, recurring schedules, and shareable Stripe or Pakistan Raast payment links."
        ),
        steps=(
            "Open Sales from the sidebar and click New invoice.",
            "Choose Document type (Invoice, Immediate sales receipt, or Customer credit note), pick the Customer, and enter line items.",
            "Review the server-calculated totals, then either Save as draft or Approve & post.",
            "To collect payment online or via WhatsApp, open the Payment links tab inside Sales.",
        ),
        links=(
            HelpLink("Open Sales", "/sales"),
            HelpLink("Open Contacts", "/people"),
        ),
        tour=(
            TourStep(
                target="trade-new-document",
                route="/sales",
                title="Create a new sales invoice",
                body="Click New invoice to draft or post a customer invoice, sales receipt, or credit note.",
            ),
        ),
    ),
    HelpArticle(
        id="purchases-bills",
        title="Supplier Bills, Vendor Credits & Payment Runs",
        route="/purchases",
        keywords=(
            "purchase",
            "bill",
            "vendor",
            "supplier bill",
            "expense",
            "vendor credit",
            "payment run",
            "fraud shield",
            "khareedari",
            "خریداری",
        ),
        summary=(
            "Record supplier bills and supplier credit notes, see automatic Fraud Shield checks, "
            "and group unpaid bills into reviewed payment runs."
        ),
        steps=(
            "Open Purchases and click New bill.",
            "Select the Supplier, enter the bill number, dates, and expense line items, then preview and post.",
            "To record a payment against a posted bill, click View & record on the bill row.",
            "Use the Payment runs tab to batch multiple open bills with fraud screening.",
        ),
        links=(
            HelpLink("Open Purchases", "/purchases"),
            HelpLink("Open Receipt capture", "/capture"),
        ),
        tour=(
            TourStep(
                target="trade-new-document",
                route="/purchases",
                title="Record a supplier bill",
                body="Click New bill to record an incoming supplier invoice or supplier credit note.",
            ),
        ),
    ),
    HelpArticle(
        id="supplier-portals",
        title="Supplier Portals (Utility, Telecom & Cloud Billing)",
        route="/supplier-portals",
        keywords=(
            "supplier portal",
            "portal",
            "fetch latest",
            "utility",
            "telecom",
            "cloud",
            "totp",
            "two-step",
            "aws",
            "k-electric",
            "سپلائر پورٹل",
        ),
        summary=(
            "Store view-only supplier billing portal logins and optional two-step verification "
            "setup keys inside Settings → Suppliers → Supplier Portals."
        ),
        steps=(
            "Open Settings → Suppliers → Supplier Portals (or Supplier portals in the sidebar).",
            "Use Quick fill or enter the supplier name, portal URL, login email, and password.",
            "Optional: paste or generate a two-step verification setup key to see live 6-digit codes.",
            "Click Save connection, or click Revoke anytime to disconnect and remove stored credentials.",
        ),
        hosted_guard="supplier_portal_sync",
        hosted_note=(
            "Note: Automated 'Fetch latest invoice' scraping is disabled in this hosted workspace. "
            "You can upload bills via Receipt capture, Documents, or Purchases instead."
        ),
        links=(
            HelpLink("Open Supplier Portals", "/supplier-portals"),
            HelpLink("Open Receipt capture", "/capture"),
        ),
        tour=(
            TourStep(
                target="supplier-connect-portal",
                route="/supplier-portals",
                title="Connect a supplier portal",
                body="Use Quick fill or enter your supplier's billing portal details and click Save connection.",
            ),
        ),
    ),
    HelpArticle(
        id="supplier-payments",
        title="Supplier Payments (Two-Person Approval & Bank Export)",
        route="/supplier-payments",
        keywords=(
            "supplier payment",
            "pay supplier",
            "beneficiary",
            "bank details",
            "verify bank",
            "approve payment",
            "kill switch",
            "pause payments",
            "remittance",
            "maker checker",
            "سپلائر ادائیگی",
        ),
        summary=(
            "Pay suppliers safely with masked bank details, independent verification, "
            "authenticator-code approval, emergency payment pause, and bank CSV export."
        ),
        steps=(
            "Open Settings → Suppliers → Supplier Payments (or Supplier payments in the sidebar).",
            "Add the supplier's bank details and click Save bank details. A second Owner or Accountant must click Verify to confirm them.",
            "Under Prepare a payment, pick an open supplier bill (or reference), choose the verified bank account, and click Prepare payment draft.",
            "A different Owner or Accountant clicks Approve, enters their 6-digit authenticator code, and downloads the bank instruction file.",
            "After sending the transfer through your bank, click Record bank confirmation to mark the bill paid and post the ledger entry.",
        ),
        links=(
            HelpLink("Open Supplier Payments", "/supplier-payments"),
            HelpLink("Manage Team Members", "/settings"),
        ),
        tour=(
            TourStep(
                target="supplier-add-bank",
                route="/supplier-payments",
                title="1. Save & verify supplier bank details",
                body="Enter the supplier's bank account here. A second Owner/Accountant verifies it before payment.",
            ),
            TourStep(
                target="supplier-prepare-payment",
                route="/supplier-payments",
                title="2. Prepare a payment draft",
                body="Pick an open bill and verified bank account to prepare a draft payment.",
            ),
            TourStep(
                target="supplier-approve-payments",
                route="/supplier-payments",
                title="3. Approve & record bank confirmation",
                body="A second person approves with a 6-digit authenticator code, then records the bank reference once paid.",
            ),
        ),
    ),
    HelpArticle(
        id="banking-statements",
        title="Banking, Statement Import & Transaction Review",
        route="/banking",
        keywords=(
            "bank",
            "banking",
            "statement",
            "csv",
            "pdf",
            "ofx",
            "qfx",
            "import",
            "categorize",
            "split",
            "transfer",
            "match",
            "hbl",
            "meezan",
            "ubl",
            "sadapay",
            "بینکنگ",
        ),
        summary=(
            "Import CSV/PDF bank statements (including auto-detection for Pakistan & Gulf banks) "
            "and categorize, split, transfer, or match each bank row before posting."
        ),
        steps=(
            "Open Banking and select your Bank or card account from the dropdown.",
            "Click Import statement, upload a CSV/PDF (auto-detect or custom mapping), preview rows, and import.",
            "Click Review on any unreviewed row to categorize, match an existing journal, split across accounts, or record a transfer.",
            "For faster triage one row at a time, use Quick review in the sidebar.",
        ),
        links=(
            HelpLink("Open Banking", "/banking"),
            HelpLink("Open Quick review", "/review"),
        ),
        tour=(
            TourStep(
                target="banking-import-statement",
                route="/banking",
                title="Import a bank statement",
                body="Pick your bank account first, then click Import statement to upload a CSV or PDF statement.",
            ),
        ),
    ),
    HelpArticle(
        id="reconciliation",
        title="Bank Reconciliation",
        route="/reconciliation",
        keywords=(
            "reconcile",
            "reconciliation",
            "statement balance",
            "ending balance",
            "difference",
            "match bank",
            "مطابقت",
        ),
        summary=(
            "Compare your bank statement's ending balance against cleared ledger transactions "
            "to confirm your books match the bank with zero unexplained difference."
        ),
        steps=(
            "Open Reconciliation from the Accounting group in the sidebar.",
            "Select the bank account, enter the statement end date and closing balance.",
            "Review cleared items until the difference reaches zero, then finalize the reconciliation.",
        ),
        links=(HelpLink("Open Reconciliation", "/reconciliation"),),
    ),
    HelpArticle(
        id="payments-refunds",
        title="Payments & Refunds",
        route="/refunds",
        keywords=(
            "refund",
            "refunds",
            "payment history",
            "customer refund",
            "vendor refund",
            "return",
            "ریفنڈ",
            "wapsi",
        ),
        summary=(
            "Record completed customer or supplier refunds linked cleanly to the original payment "
            "and an issued credit note."
        ),
        steps=(
            "First, make sure an issued credit note exists for the original invoice (in Sales) or bill (in Purchases).",
            "Open Payments & refunds and click Record refund on the original settlement row.",
            "Select the original document and the matching issued credit note from the dropdown, confirm the refund date and amount, and approve.",
        ),
        links=(
            HelpLink("Open Payments & refunds", "/refunds"),
            HelpLink("Open Sales", "/sales"),
        ),
        tour=(
            TourStep(
                target="refunds-table",
                route="/refunds",
                title="Record a linked refund",
                body="Click Record refund on any settled payment row to link it to an issued credit note.",
            ),
        ),
    ),
    HelpArticle(
        id="advances",
        title="Customer Deposits & Supplier Advances",
        route="/advances",
        keywords=(
            "advance",
            "advances",
            "deposit",
            "prepayment",
            "allocate",
            "retainer",
            "پیشگی",
        ),
        summary=(
            "Track customer deposits received or supplier advances paid upfront, "
            "then apply them to open invoices or bills later."
        ),
        steps=(
            "Open Advances, choose the contact, direction (Customer deposit or Supplier advance), bank account, deposit control account, and amount.",
            "Review and post the advance entry.",
            "Later, click Apply to document on an unapplied advance and pick the open invoice or bill from the dropdown.",
        ),
        links=(HelpLink("Open Advances", "/advances"),),
    ),
    HelpArticle(
        id="ledger-reversals",
        title="General Ledger, Manual Entries & Reversals",
        route="/ledger",
        keywords=(
            "ledger",
            "general ledger",
            "journal",
            "reverse",
            "reversal",
            "correct",
            "export",
            "auditor pack",
            "depreciation",
            "accrual",
            "fixed asset",
            "لیجر",
        ),
        summary=(
            "Inspect every posted debit and credit, prepare accruals/depreciation/FX adjustments, "
            "export journals or auditor packs, and correct manual journals using linked reversals."
        ),
        steps=(
            "Open General ledger and filter by date range or account.",
            "Click View journal on any row to see its source trail, approval record, and comments.",
            "Because posted entries are immutable, expand Correct with a linked reversal for manual entries (or use a credit note/refund for subledger entries).",
            "Use Export journals or Export quarter auditor pack in the top bar for CSV/ZIP downloads.",
        ),
        links=(HelpLink("Open General ledger", "/ledger"),),
    ),
    HelpArticle(
        id="reports-visuals",
        title="Financial Reports, Charts & PDF/Email Export",
        route="/reports",
        keywords=(
            "report",
            "reports",
            "profit",
            "loss",
            "p&l",
            "balance sheet",
            "trial balance",
            "receivables",
            "payables",
            "cash forecast",
            "budget",
            "pdf",
            "chart",
            "email report",
            "رپورٹ",
        ),
        summary=(
            "View Profit & Loss, Balance Sheet, Trial Balance, Receivables/Payables aging, "
            "Cash Forecast, Budgets vs. Actual, and Custom Reports — with interactive charts, "
            "drill-down to ledger lines, and PDF/HTML/Email export."
        ),
        steps=(
            "Open Reports and pick a report tab (Profit & loss, Balance sheet, Trial balance, Cash forecast, etc.).",
            "Choose your date range or cadence (Monthly, Yearly, or Custom).",
            "Click any account amount in the table to drill down into the underlying ledger entries.",
            "Use Download PDF with charts, Download HTML report, or Send visual report to email it.",
        ),
        links=(HelpLink("Open Reports", "/reports"),),
        tour=(
            TourStep(
                target="reports-tabs",
                route="/reports",
                title="Switch financial reports",
                body="Choose Profit & loss, Balance sheet, Trial balance, Receivables, Payables, Cash forecast, or Budgets here.",
            ),
        ),
    ),
    HelpArticle(
        id="tax-returns",
        title="Regional Tax Returns (Pakistan FBR, UAE VAT 201, KSA ZATCA)",
        route="/tax",
        keywords=(
            "tax",
            "vat",
            "fbr",
            "srb",
            "pra",
            "wht",
            "zatca",
            "qr",
            "ubl",
            "xml",
            "filing calendar",
            "ٹیکس",
        ),
        summary=(
            "Prepare statutory returns for Pakistan (FBR/SRB/PRA/WHT 153), UAE FTA VAT 201, "
            "and Saudi Arabia ZATCA (with Phase-1/2 QR & UBL XML), plus track filing deadlines."
        ),
        steps=(
            "Open Tax returns and choose your Tax jurisdiction (Pakistan, UAE, or KSA).",
            "Seed statutory tax codes and filing calendar if starting fresh.",
            "Review figures for your filing period and export CSV/HTML or generate a ZATCA QR + UBL XML bundle.",
        ),
        links=(HelpLink("Open Tax returns", "/tax"),),
    ),
    HelpArticle(
        id="month-end-close",
        title="Month-End Close & Period Locking",
        route="/close",
        keywords=(
            "close",
            "month-end",
            "period",
            "lock",
            "reopen",
            "checklist",
            "close package",
            "fx revaluation",
            "بند کرنا",
        ),
        summary=(
            "Track close readiness, complete close tasks with supporting documents and independent review, "
            "run FX revaluation, and lock accounting periods."
        ),
        steps=(
            "Open Month-end close and choose (or create) an accounting period.",
            "Review Live Readiness checks and click Add close task to assign checklist items.",
            "Attach a supporting document when marking a task prepared, then have an independent reviewer approve it.",
            "When checks are green, click Lock period (or Close, lock & sign period) to protect historical entries.",
        ),
        links=(HelpLink("Open Month-end close", "/close"),),
        tour=(
            TourStep(
                target="close-period-select",
                route="/close",
                title="Choose your closing period",
                body="Select an accounting period here to load its readiness score, close checklist, and lock controls.",
            ),
        ),
    ),
    HelpArticle(
        id="whatsapp-slack-reminders",
        title="WhatsApp Bookkeeping, Slack & Reminders",
        route="/reminders",
        keywords=(
            "whatsapp",
            "slack",
            "reminder",
            "reminders",
            "webhook",
            "digest",
            "message",
            "chat",
            "واٹس ایپ",
            "یاددہانی",
        ),
        summary=(
            "Connect WhatsApp and Slack in Settings to send overdue reminders, receive weekly "
            "cash-flow digests, ask questions about your books via WhatsApp, and create draft invoices/bills."
        ),
        steps=(
            "Open Settings → WhatsApp to bind your phone number in international format (e.g. +923001234567) and set your preferred reply language.",
            "Open Settings → Slack to save your Slack Incoming Webhook URL.",
            "Open Settings → Reminders (or Reminders in the sidebar) to send a reminder for any open invoice, bill, or approval via WhatsApp, Slack, or Email.",
        ),
        links=(
            HelpLink("Open Reminders", "/reminders"),
            HelpLink("Open Settings → WhatsApp", "/settings"),
        ),
        tour=(
            TourStep(
                target="reminders-dispatch",
                route="/reminders",
                title="Send a multi-channel reminder",
                body="Pick an open document or enter details, choose WhatsApp, Slack, or Email, and send.",
            ),
        ),
    ),
    HelpArticle(
        id="receipt-capture-documents",
        title="Receipt Capture, Documents & Draft Review",
        route="/capture",
        keywords=(
            "receipt",
            "camera",
            "photo",
            "scan",
            "upload",
            "document",
            "evidence",
            "draft",
            "draft review",
            "ocr",
            "رسید",
            "دستاویزات",
        ),
        summary=(
            "Snap or upload receipts and supplier invoices to extract vendor, date, tax, and totals "
            "automatically into Draft review — even offline on mobile."
        ),
        steps=(
            "Open Receipt capture (or Documents) and snap a photo or drag-and-drop a PDF/image.",
            "LedgerPilot extracts the details, checks for duplicates, and creates a draft.",
            "Open Draft review to edit any field, then click Approve & issue (or Void draft).",
        ),
        links=(
            HelpLink("Open Receipt capture", "/capture"),
            HelpLink("Open Draft review", "/drafts"),
            HelpLink("Open Documents", "/evidence"),
        ),
    ),
    HelpArticle(
        id="financial-audit",
        title="Financial Audit & Integrity Checks",
        route="/financial-audit",
        keywords=(
            "audit",
            "financial audit",
            "integrity",
            "compliance",
            "findings",
            "check books",
            "آڈٹ",
        ),
        summary=(
            "Run read-only monthly, yearly, or custom-range integrity audits across balances, "
            "period continuity, bank reconciliations, and workspace rules, then export PDF/HTML reports."
        ),
        steps=(
            "Open Financial audit from the Accounting group.",
            "Choose Monthly, Yearly, or Full/custom-range scope and click Run financial audit.",
            "Inspect findings, severity charts, and export or email the audit report.",
        ),
        links=(HelpLink("Open Financial audit", "/financial-audit"),),
    ),
    HelpArticle(
        id="inventory",
        title="Inventory & Low-Stock Reorder Alerts",
        route="/inventory",
        keywords=(
            "inventory",
            "sku",
            "stock",
            "fifo",
            "warehouse",
            "reorder",
            "low stock",
            "انوینٹری",
        ),
        summary=(
            "Track product SKUs, on-hand quantities, FIFO or weighted-average valuation, "
            "stock adjustments, and one-click draft reorder Purchase Orders."
        ),
        steps=(
            "Open Inventory and click Add SKU to register a product with cost and reorder point.",
            "Click Adjust on any row to record Stock IN receipts or Stock OUT issues.",
            "When stock drops below the reorder point, click Reorder PO to draft a supplier purchase order.",
        ),
        links=(
            HelpLink("Open Inventory", "/inventory"),
            HelpLink("Open Purchase orders", "/purchase-orders"),
        ),
    ),
    HelpArticle(
        id="ai-assistant",
        title="AI Accounting Assistant & Voice Entry",
        route="/ai-assistant",
        keywords=(
            "ai",
            "assistant",
            "copilot",
            "voice",
            "microphone",
            "speak",
            "urdu voice",
            "cash scenario",
            "contract check",
            "آواز",
        ),
        summary=(
            "Preview accounting entries before posting, match bank transactions, manage accounting rules, "
            "dictate bills by voice (English or Urdu), and run 13-week cash forecasts."
        ),
        steps=(
            "Open AI assistant from the Manage group.",
            "Choose a tab such as Entry preview, Bank matching, Voice entry, or Contracts & cash forecast.",
            "Every AI suggestion stays read-only until you explicitly review and confirm it.",
        ),
        links=(HelpLink("Open AI assistant", "/ai-assistant"),),
    ),
    HelpArticle(
        id="quickbooks-connectors",
        title="QuickBooks Import, Connectors & Developer API",
        route="/connectors",
        keywords=(
            "quickbooks",
            "xero",
            "shopify",
            "square",
            "woocommerce",
            "daraz",
            "google drive",
            "dropbox",
            "api key",
            "webhook",
            "connector",
            "integration",
            "payroll",
        ),
        summary=(
            "Import historical QuickBooks Online data with pre-import trial balance checks, "
            "configure Shopify/WooCommerce/Daraz webhooks, import regional payroll sheets, "
            "and manage scoped Developer API keys."
        ),
        steps=(
            "For QuickBooks Online, open Settings → Integrations, connect your company, run a Pre-Import Review, and confirm live import.",
            "For storefront webhooks, payroll sheets, and Developer API keys, open Connectors or Developer API via Ctrl+K.",
        ),
        hosted_guard="ecommerce_sync",
        hosted_note=(
            "Sample connector syncs (Shopify/Square/Drive/Xero demo) are turned off in hosted "
            "workspaces to protect your books — use live webhooks, QuickBooks import, or CSV uploads."
        ),
        links=(
            HelpLink("Open Settings → Integrations", "/settings"),
            HelpLink("Open Connectors & API", "/connectors"),
        ),
    ),
    HelpArticle(
        id="settings-team-billing-language",
        title="Settings: Team, Permissions, Billing, Language & Sign Out",
        route="/settings",
        keywords=(
            "settings",
            "team",
            "invite",
            "role",
            "permission",
            "billing",
            "plan",
            "subscription",
            "stripe",
            "language",
            "urdu",
            "roman urdu",
            "rtl",
            "dark mode",
            "logout",
            "sign out",
            "password",
            "mfa",
            "ترتیبات",
            "زبان",
            "لاگ آؤٹ",
        ),
        summary=(
            "Manage your business profile, invite team members, check role permissions, "
            "manage your yearly Stripe plan, switch language (EN / اردو / Roman Urdu), "
            "and control security or privacy requests."
        ),
        steps=(
            "Open Settings from the bottom of the sidebar.",
            "Use the Team tab to invite Owners, Accountants, Bookkeepers, or Reviewers.",
            "Use the Billing tab to view plans, download Stripe receipts, or upgrade.",
            "Switch language anytime using the EN / اردو / Roman Urdu selector in the top bar, or sign out via the Sign out button.",
        ),
        links=(
            HelpLink("Open Settings", "/settings"),
            HelpLink("Open Billing", "/settings/billing"),
        ),
        tour=(
            TourStep(
                target="nav-language-select",
                route="/settings",
                title="Change language anytime",
                body="Switch between English, Urdu (RTL), and Roman Urdu here — your preference is saved automatically.",
            ),
            TourStep(
                target="nav-sign-out",
                route="/settings",
                title="Sign out safely",
                body="Click here to end your current session (or use Settings → Security to sign out everywhere).",
            ),
        ),
    ),
)

_TOKEN_RE = re.compile(r"[\w\u0600-\u06FF]+", re.UNICODE)
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "to",
        "of",
        "in",
        "on",
        "for",
        "and",
        "or",
        "is",
        "are",
        "can",
        "do",
        "does",
        "i",
        "my",
        "me",
        "we",
        "how",
        "what",
        "where",
        "when",
        "why",
        "this",
        "that",
        "it",
        "use",
        "using",
        "about",
        "help",
        "please",
        "with",
        "from",
        "ki",
        "ka",
        "ke",
        "ko",
        "mein",
        "hai",
        "hain",
        "kya",
        "kaise",
        "karein",
    }
)


def _tokenize(text: str) -> set[str]:
    return {
        tok
        for tok in (m.group(0).lower() for m in _TOKEN_RE.finditer(text or ""))
        if len(tok) > 1 and tok not in _STOPWORDS
    }


def search_help(
    question: str,
    *,
    current_route: str = "/",
    limit: int = 3,
) -> list[tuple[HelpArticle, float]]:
    """Rank help articles against the user's question and current page route."""
    q_lower = (question or "").strip().lower()
    q_tokens = _tokenize(q_lower)
    clean_route = (current_route or "/").split("?")[0].rstrip("/") or "/"

    scored: list[tuple[HelpArticle, float]] = []
    for art in HELP_ARTICLES:
        score = 0.0
        for kw in art.keywords:
            kw_low = kw.lower()
            if kw_low in q_lower:
                score += 4.0 if " " in kw_low else 2.5
            else:
                kw_toks = _tokenize(kw_low)
                overlap = len(q_tokens & kw_toks)
                if overlap:
                    score += 1.5 * overlap

        title_tokens = _tokenize(art.title)
        summary_tokens = _tokenize(art.summary)
        steps_tokens = _tokenize(" ".join(art.steps))

        score += 2.0 * len(q_tokens & title_tokens)
        score += 1.0 * len(q_tokens & summary_tokens)
        score += 0.6 * len(q_tokens & steps_tokens)

        art_route = art.route.rstrip("/") or "/"
        # Mild contextual boost when the user asks about "this page" or generic "how does this work"
        if art_route == clean_route:
            if score > 0 or any(
                p in q_lower for p in ("this page", "here", "this screen", "yahan", "یہاں")
            ):
                score += 2.2
            else:
                score += 0.35

        if score > 0:
            scored.append((art, score))

    scored.sort(key=lambda pair: pair[1], reverse=True)
    return scored[:limit]


_ROUTE_SUGGESTIONS: dict[str, tuple[str, ...]] = {
    "/": (
        "How do I get started in LedgerPilot?",
        "How do I create my first sales invoice?",
        "How do I import a bank statement?",
    ),
    "/sales": (
        "How do I create a sales invoice or credit note?",
        "How do I send a Stripe or Raast payment link?",
        "How do I record a customer refund?",
    ),
    "/purchases": (
        "How do I record a supplier bill?",
        "How do I pay a supplier with two-person approval?",
        "How do I scan a receipt photo into a draft bill?",
    ),
    "/banking": (
        "How do I import a CSV or PDF bank statement?",
        "How do I categorize, split, or match a bank transaction?",
        "How do I reconcile my bank balance?",
    ),
    "/settings": (
        "How do Supplier Portals and Supplier Payments work?",
        "How do I connect WhatsApp and Slack reminders?",
        "How do I invite a teammate or switch to Urdu?",
    ),
    "/supplier-portals": (
        "How do I connect a supplier portal with 2FA?",
        "Why is Fetch latest invoice disabled on hosted?",
        "How do I pay a supplier safely?",
    ),
    "/supplier-payments": (
        "How does two-person supplier payment approval work?",
        "How do I verify supplier bank details?",
        "How does the emergency payment pause work?",
    ),
    "/reports": (
        "How do I export a PDF report with charts or email it?",
        "How do I drill down from a report to ledger entries?",
        "How does Cash Forecast work?",
    ),
    "/close": (
        "How do I complete a month-end close and lock a period?",
        "How do I attach supporting documents to a close task?",
        "How do I run a financial audit?",
    ),
    "/refunds": (
        "Why do I need an issued credit note before recording a refund?",
        "How do I issue a customer or supplier credit note?",
        "Where do posted refunds appear in the ledger?",
    ),
    "/ledger": (
        "How do I reverse a posted manual journal entry?",
        "How do I export a quarter auditor pack?",
        "How do I record depreciation or an accrual?",
    ),
}


def suggestions_for_route(route: str) -> list[str]:
    clean = (route or "/").split("?")[0].rstrip("/") or "/"
    return list(_ROUTE_SUGGESTIONS.get(clean, _ROUTE_SUGGESTIONS["/"]))
