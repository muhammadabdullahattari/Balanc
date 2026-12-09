# ruff: noqa: E501
"""Curated, strictly read-only Help Knowledge Base for Pilo across every LedgerPilot feature.

Every feature, route, step, link, and guided spotlight tour step lives here so Pilo
always gives accurate, easy-to-follow instructions grounded in the real application UI.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class HelpLink:
    label: str
    route: str


@dataclass(frozen=True)
class TourStep:
    target: str  # matches data-help-id="<target>" in the frontend
    route: str
    title: str
    body: str


@dataclass(frozen=True)
class HelpArticle:
    id: str
    title: str
    short_title: str
    route: str
    keywords: tuple[str, ...]
    summary: str
    steps: tuple[str, ...]
    links: tuple[HelpLink, ...] = ()
    tour: tuple[TourStep, ...] = ()
    hosted_guard: str | None = None
    hosted_note: str | None = None


HELP_ARTICLES: tuple[HelpArticle, ...] = (
    HelpArticle(
        id="overview",
        title="Workspace Overview & Navigation",
        short_title="Overview & Navigation",
        route="/",
        keywords=(
            "overview",
            "dashboard",
            "home",
            "start",
            "getting started",
            "navigate",
            "navigation",
            "what can this app do",
            "what is ledgerpilot",
            "all features",
            "switch business",
            "switch workspace",
            "command palette",
            "ctrl+k",
            "shortcut",
            "shuru",
            "شروع",
        ),
        summary=(
            "Overview is your financial home screen showing cash balances, receivables, "
            "payables, recent trends, and items waiting for review. Press Ctrl+K anytime "
            "to jump straight to any page in LedgerPilot, or click your business name at "
            "the top of the left sidebar to switch workspaces."
        ),
        steps=(
            "Review your cash position, unpaid invoices, and upcoming bills on Overview.",
            "Use the left sidebar (or press Ctrl+K) to jump straight to any tool or report.",
            "Click your business name in the top-left sidebar to switch workspaces or create a new business.",
        ),
        links=(
            HelpLink("Open Overview", "/"),
            HelpLink("Open Quick Review", "/review"),
        ),
        tour=(
            TourStep(
                target="dashboard-overview",
                route="/",
                title="Your live financial snapshot",
                body="Overview brings together your balances, open invoices, bills due, and pending work in one place.",
            ),
            TourStep(
                target="nav-command-palette",
                route="/",
                title="Jump anywhere with Ctrl+K",
                body="Click Jump to… (or press Ctrl+K) to search and open any page or quick action in seconds.",
            ),
            TourStep(
                target="nav-workspace-switcher",
                route="/",
                title="Switch or create a workspace",
                body="Click your business name here whenever you want to switch companies or create a new workspace.",
            ),
        ),
    ),
    HelpArticle(
        id="accounts",
        title="Chart of Accounts (Add Bank, Income, Expense & Asset Accounts)",
        short_title="Chart of Accounts",
        route="/accounts",
        keywords=(
            "chart of accounts",
            "accounts",
            "add account",
            "new account",
            "create account",
            "add bank account",
            "new bank account",
            "create bank account",
            "bank account",
            "credit card account",
            "cash account",
            "asset account",
            "liability account",
            "equity account",
            "income account",
            "expense account",
            "loan receivable account",
            "create with ai",
            "account code",
            "account kaise banayein",
            "bank account kaise add",
            "بینک اکاؤنٹ",
        ),
        summary=(
            "Chart of Accounts is where you add and organize every account in your books — "
            "including Bank and Credit Card accounts (choose Asset → Bank or Liability → Credit Card), "
            "Income, Expense, Liability, and Equity accounts. You can add one manually with New account "
            "or bulk-create accounts from a list or screenshot using Create with AI."
        ),
        steps=(
            "Open Accounts from the left sidebar (route /accounts).",
            "Click New account (or Create with AI to generate multiple accounts from text or a screenshot).",
            "Enter an Account code and Account name, then pick the account Type — for a bank account, choose Asset and set the control/subtype to Bank.",
            "Click Create account. Any Bank or Credit Card account you add immediately appears in Banking for statement imports.",
        ),
        links=(
            HelpLink("Open Chart of Accounts", "/accounts"),
            HelpLink("Open Banking", "/banking"),
        ),
        tour=(
            TourStep(
                target="accounts-new-btn",
                route="/accounts",
                title="Add a new account (including Bank accounts)",
                body="Click New account to enter a code, name, and type (pick Asset → Bank to add a new bank account).",
            ),
            TourStep(
                target="accounts-ai-btn",
                route="/accounts",
                title="Or create accounts with AI",
                body="Paste a list of accounts or upload a screenshot of your old Chart of Accounts and let AI draft them for you.",
            ),
            TourStep(
                target="accounts-table",
                route="/accounts",
                title="Manage existing accounts",
                body="Edit unused accounts or toggle active status directly from your Chart of Accounts table.",
            ),
        ),
    ),
    HelpArticle(
        id="contacts",
        title="Contacts (Customers, Suppliers, Lenders & Borrowers)",
        short_title="Contacts",
        route="/people",
        keywords=(
            "contacts",
            "people",
            "customer",
            "customers",
            "add customer",
            "new customer",
            "supplier",
            "vendor",
            "add supplier",
            "new supplier",
            "lender",
            "borrower",
            "party",
            "parties",
            "client",
            "add contact",
            "customer kaise add",
            "گاہک",
        ),
        summary=(
            "Contacts stores everyone you do business with — customers, suppliers, lenders, "
            "and borrowers — in one directory. A single contact can have multiple roles "
            "(for example, both Customer and Supplier)."
        ),
        steps=(
            "Open Contacts from the left sidebar (route /people).",
            "Click Add contact in the top-right corner.",
            "Enter their name, email/phone/tax details, and select their role(s): Customer, Supplier, Lender, or Borrower.",
            "Save the contact — they will immediately be selectable on invoices, bills, loans, and supplier payments.",
        ),
        links=(
            HelpLink("Open Contacts", "/people"),
            HelpLink("Open Sales", "/sales"),
            HelpLink("Open Purchases", "/purchases"),
        ),
        tour=(
            TourStep(
                target="contacts-add-btn",
                route="/people",
                title="Add a customer or supplier",
                body="Click Add contact to create a new customer, supplier, lender, or borrower.",
            ),
            TourStep(
                target="contacts-table",
                route="/people",
                title="Browse & edit your directory",
                body="All your saved people and companies appear here and are reused across Sales, Purchases, and Loans.",
            ),
        ),
    ),
    HelpArticle(
        id="sales-invoices",
        title="Sales Invoices, Credit Notes, Payment Links & Estimates",
        short_title="Sales & Invoices",
        route="/sales",
        keywords=(
            "sales",
            "invoice",
            "invoices",
            "create invoice",
            "new invoice",
            "customer invoice",
            "credit note",
            "customer credit",
            "payment link",
            "pay link",
            "estimate",
            "quote",
            "recurring invoice",
            "receipt",
            "record payment",
            "customer payment",
            "receivable",
            "ar",
            "رسید",
            "انوائس",
            "bill banana",
        ),
        summary=(
            "Use Sales to issue customer invoices, send shareable payment links, create "
            "estimates/quotes, set up recurring invoice schedules, issue customer credit "
            "notes, and record customer payments."
        ),
        steps=(
            "Open Sales from the left sidebar (route /sales).",
            "Click New invoice in the top-right corner, choose a customer, add line items, quantities, and tax.",
            "Click Preview to verify the accounting entry before posting, then Post the invoice.",
            "Use the tabs under the heading for Payment links, Estimates & quotes, or Recurring schedules — or open an invoice to record a receipt or credit note.",
        ),
        links=(
            HelpLink("Open Sales", "/sales"),
            HelpLink("Open Contacts", "/people"),
            HelpLink("Open Payments & Refunds", "/refunds"),
        ),
        tour=(
            TourStep(
                target="trade-new-document",
                route="/sales",
                title="Create a new sales invoice",
                body="Click New invoice to choose a customer, enter line items, preview the journal impact, and post.",
            ),
            TourStep(
                target="trade-tabs",
                route="/sales",
                title="Payment links, quotes & recurring invoices",
                body="Switch tabs here to create customer payment links, send quotes/estimates, or automate recurring invoices.",
            ),
        ),
    ),
    HelpArticle(
        id="purchases-bills",
        title="Purchases, Supplier Bills & Vendor Credits",
        short_title="Purchases & Bills",
        route="/purchases",
        keywords=(
            "purchase",
            "purchases",
            "bill",
            "bills",
            "supplier bill",
            "vendor bill",
            "new bill",
            "enter bill",
            "expense",
            "payable",
            "ap",
            "vendor credit",
            "supplier credit",
            "recurring bill",
            "pay bill",
            "بل",
            "خریداری",
        ),
        summary=(
            "Use Purchases to record supplier bills, attach receipts, set up recurring bills, "
            "issue vendor credit notes, and track what you owe each supplier."
        ),
        steps=(
            "Open Purchases from the left sidebar (route /purchases).",
            "Click New bill, pick the supplier, enter invoice date, due date, expense/inventory lines, and tax.",
            "Preview the accounting entry and click Post to record the bill into Accounts Payable.",
            "To pay a bill, record a payment directly on the bill or run a two-person approved payment in Supplier Payments.",
        ),
        links=(
            HelpLink("Open Purchases", "/purchases"),
            HelpLink("Open Supplier Payments", "/supplier-payments"),
            HelpLink("Open Purchase Orders", "/purchase-orders"),
        ),
        tour=(
            TourStep(
                target="trade-new-document",
                route="/purchases",
                title="Record a supplier bill",
                body="Click New bill to enter a vendor invoice, review its journal lines, and post it to Accounts Payable.",
            ),
            TourStep(
                target="trade-tabs",
                route="/purchases",
                title="Bills & recurring schedules",
                body="Use these tabs to switch between supplier bills and automated recurring bill schedules.",
            ),
        ),
    ),
    HelpArticle(
        id="banking",
        title="Banking & Statement Imports",
        short_title="Banking & Imports",
        route="/banking",
        keywords=(
            "bank",
            "banking",
            "statement",
            "import statement",
            "bank statement",
            "csv",
            "ofx",
            "qif",
            "mt940",
            "bank feed",
            "transactions",
            "bank transactions",
            "categorize",
            "match transaction",
            " بینک",
        ),
        summary=(
            "Banking lets you select any Bank or Credit Card account, upload CSV/OFX/QIF/MT940 "
            "statements, and match or categorize bank lines against invoices, bills, or expense "
            "accounts. (Need to add a new bank account first? Create it in Accounts → New account → Asset/Bank.)"
        ),
        steps=(
            "If you haven't created your bank account yet, add it first under Accounts → New account (Asset → Bank).",
            "Open Banking (route /banking) and choose your bank or card account from the dropdown.",
            "Click Import statement to upload a CSV, OFX, QIF, or MT940 file and preview the parsed rows.",
            "Review each imported bank line to match it to an open invoice/bill or categorize it to an account.",
        ),
        links=(
            HelpLink("Open Banking", "/banking"),
            HelpLink("Add Bank Account (Accounts)", "/accounts"),
            HelpLink("Open Bank Rules", "/rules"),
            HelpLink("Open Reconciliation", "/reconciliation"),
        ),
        tour=(
            TourStep(
                target="banking-account-select",
                route="/banking",
                title="Pick your bank or card account",
                body="Select which bank or credit card account you want to view or import statements into. (Add new bank accounts in Accounts.)",
            ),
            TourStep(
                target="banking-import-statement",
                route="/banking",
                title="Import a bank statement",
                body="Click Import statement to upload a CSV, OFX, QIF, or MT940 file and preview transactions before saving.",
            ),
        ),
    ),
    HelpArticle(
        id="reconciliation",
        title="Bank Reconciliation & Statement Sign-Off",
        short_title="Reconciliation",
        route="/reconciliation",
        keywords=(
            "reconcile",
            "reconciliation",
            "bank reconciliation",
            "ending balance",
            "statement balance",
            "cleared",
            "difference",
            "sign off",
            "sign-off",
            "match bank",
        ),
        summary=(
            "Reconciliation confirms your LedgerPilot cash balance matches your real bank "
            "statement down to the last cent before month-end close."
        ),
        steps=(
            "Open Reconciliation from the left sidebar (route /reconciliation).",
            "Choose the bank account and enter the statement ending date and ending balance.",
            "Mark cleared transactions until the difference reaches 0.00.",
            "Click Review sign-off to lock in the reconciled statement snapshot.",
        ),
        links=(
            HelpLink("Open Reconciliation", "/reconciliation"),
            HelpLink("Open Daily Reconciliation", "/reconciliation-sla"),
            HelpLink("Open Banking", "/banking"),
        ),
        tour=(
            TourStep(
                target="reconciliation-panel",
                route="/reconciliation",
                title="Reconcile against your bank statement",
                body="Pick your bank account, enter the statement ending balance, clear matching entries, and sign off when the difference is zero.",
            ),
        ),
    ),
    HelpArticle(
        id="bank-rules",
        title="Automated Bank Rules",
        short_title="Bank Rules",
        route="/rules",
        keywords=(
            "bank rule",
            "bank rules",
            "rules",
            "auto categorize",
            "categorization rule",
            "merchant rule",
            "suggested rule",
            "inactive rule",
        ),
        summary=(
            "Bank Rules automatically suggest categories and contacts whenever matching "
            "bank transactions are imported. You can accept rules suggested from your past "
            "corrections or build custom rules and test them before activating."
        ),
        steps=(
            "Open Bank rules from the left sidebar (route /rules).",
            "Review any AI-suggested rules learned from your recent categorizations, or scroll to Create a rule.",
            "Define match keywords, direction (money in/out), and target account, then create and test the rule.",
            "Activate the rule so future bank imports are categorized automatically.",
        ),
        links=(
            HelpLink("Open Bank Rules", "/rules"),
            HelpLink("Open Banking", "/banking"),
            HelpLink("Open Quick Review", "/review"),
        ),
        tour=(
            TourStep(
                target="rules-create",
                route="/rules",
                title="Create a custom bank rule",
                body="Enter a merchant or description pattern and target account, test it against past lines, then activate it.",
            ),
        ),
    ),
    HelpArticle(
        id="quick-review",
        title="Quick Review (Fast Transaction Triage)",
        short_title="Quick Review",
        route="/review",
        keywords=(
            "quick review",
            "swipe review",
            "swipe",
            "triage",
            "fast review",
            "inbox",
            "categorize fast",
            "uncategorized",
        ),
        summary=(
            "Quick Review is a fast, card-by-card queue for reviewing uncategorized bank "
            "transactions and pending drafts. You can approve suggestions, re-categorize in "
            "one click, and save repeated merchant choices as reusable rules."
        ),
        steps=(
            "Open Quick review from the top of the left sidebar (route /review).",
            "Inspect the highlighted transaction and its suggested account/contact.",
            "Click Approve to confirm, edit the category if needed, or save the merchant as a Bank Rule.",
            "Keep going until the queue shows All caught up.",
        ),
        links=(
            HelpLink("Open Quick Review", "/review"),
            HelpLink("Open Bank Rules", "/rules"),
        ),
        tour=(
            TourStep(
                target="review-workspace",
                route="/review",
                title="Fly through unreviewed transactions",
                body="Confirm or adjust suggested categories one by one and turn repeat merchants into automatic rules.",
            ),
        ),
    ),
    HelpArticle(
        id="refunds",
        title="Payments & Refunds",
        short_title="Payments & Refunds",
        route="/refunds",
        keywords=(
            "refund",
            "refunds",
            "record refund",
            "customer refund",
            "supplier refund",
            "credit note",
            "money back",
            "return",
            "payments and refunds",
            "واپسی",
        ),
        summary=(
            "Payments & Refunds records money already returned to a customer or received "
            "back from a supplier. Every refund links to both the original settled payment "
            "and an issued credit note so your ledger stays balanced."
        ),
        steps=(
            "First, make sure a posted credit note exists for that customer (in Sales) or supplier (in Purchases).",
            "Open Payments & refunds (route /refunds) and locate the original settled payment.",
            "Click Record refund on that row, select the linked credit note, enter the refund amount and date, and save.",
        ),
        links=(
            HelpLink("Open Payments & Refunds", "/refunds"),
            HelpLink("Open Sales", "/sales"),
            HelpLink("Open Purchases", "/purchases"),
        ),
        tour=(
            TourStep(
                target="refunds-table",
                route="/refunds",
                title="Find the original payment & record refund",
                body="Locate the settled payment here and click Record refund — make sure you have an issued credit note ready to link.",
            ),
        ),
    ),
    HelpArticle(
        id="advances",
        title="Customer Deposits & Supplier Advances",
        short_title="Advances & Deposits",
        route="/advances",
        keywords=(
            "advance",
            "advances",
            "deposit",
            "customer deposit",
            "prepayment",
            "retainer",
            "down payment",
            "apply advance",
            "ایڈوانس",
        ),
        summary=(
            "Advances tracks upfront deposits received from customers or advance payments "
            "made to suppliers before an invoice or bill exists, then lets you apply that "
            "balance cleanly once the final invoice or bill is posted."
        ),
        steps=(
            "Open Advances from the left sidebar (route /advances).",
            "To log a new deposit or supplier prepayment, fill out Record an advance, click Review entry, and confirm.",
            "When an invoice or bill is ready later, select the open advance from the table to apply part or all of it against the open document.",
        ),
        links=(
            HelpLink("Open Advances", "/advances"),
            HelpLink("Open Sales", "/sales"),
            HelpLink("Open Purchases", "/purchases"),
        ),
        tour=(
            TourStep(
                target="advances-form",
                route="/advances",
                title="Record or apply an advance",
                body="Record upfront customer deposits or supplier prepayments here, then apply them to invoices or bills later.",
            ),
        ),
    ),
    HelpArticle(
        id="loans",
        title="Loans (Borrowed & Lent Tracking)",
        short_title="Loans",
        route="/loans",
        keywords=(
            "loan",
            "loans",
            "loan receivable",
            "loan payable",
            "borrow",
            "lender",
            "borrower",
            "repayment",
            "interest",
            "principal",
            "disbursement",
            "qarz",
            "قرض",
        ),
        summary=(
            "Loans tracks money your business has borrowed (Loan Payable) or lent out "
            "(Loan Receivable), separating principal from interest across disbursements "
            "and repayments."
        ),
        steps=(
            "Open Loans from the left sidebar (route /loans).",
            "Click Add loan, choose whether it is a Loan Payable (borrowed) or Loan Receivable (lent), select the lender/borrower contact, principal, and linked accounts.",
            "Open any saved loan to record disbursements or split repayments cleanly into principal and interest.",
        ),
        links=(
            HelpLink("Open Loans", "/loans"),
            HelpLink("Open Contacts", "/people"),
            HelpLink("Open Accounts", "/accounts"),
        ),
        tour=(
            TourStep(
                target="loans-add-btn",
                route="/loans",
                title="Add a loan payable or receivable",
                body="Click Add loan to set up a borrowed or lent loan with its lender/borrower contact and linked accounts.",
            ),
            TourStep(
                target="loans-panel",
                route="/loans",
                title="Record repayments & movements",
                body="Select any loan in the table to record disbursements or principal-plus-interest repayments.",
            ),
        ),
    ),
    HelpArticle(
        id="projects",
        title="Projects & Job Profitability",
        short_title="Projects",
        route="/projects",
        keywords=(
            "project",
            "projects",
            "job costing",
            "job profitability",
            "project tracking",
            "project margin",
            "project budget",
        ),
        summary=(
            "Projects lets you tag invoices, bills, and expenses to specific jobs or client "
            "engagements so you can see revenue, costs, and net profit per project."
        ),
        steps=(
            "Open Projects from the left sidebar (route /projects).",
            "Click New project, enter the project name, optional customer, and budget details.",
            "Tag that project on Sales invoices, Purchases bills, or journals to track real-time profitability.",
        ),
        links=(
            HelpLink("Open Projects", "/projects"),
            HelpLink("Open Reports", "/reports"),
        ),
        tour=(
            TourStep(
                target="projects-add-btn",
                route="/projects",
                title="Create a tracked project",
                body="Click here to add a new client project or job and monitor its income, expenses, and margin.",
            ),
        ),
    ),
    HelpArticle(
        id="prepaids",
        title="Prepaid Expenses & Amortization",
        short_title="Prepaid Expenses",
        route="/prepaids",
        keywords=(
            "prepaid",
            "prepaids",
            "prepaid expense",
            "prepaid expenses",
            "amortize",
            "amortization",
            "annual insurance",
            "annual rent",
            "spread expense",
        ),
        summary=(
            "Prepaid Expenses spreads an upfront cost (like annual insurance, software "
            "subscriptions, or yearly rent) evenly across each month so your Profit & Loss "
            "stays accurate."
        ),
        steps=(
            "Open Prepaid expenses from the left sidebar (route /prepaids).",
            "Click New schedule, choose the prepaid asset account, target expense account, total amount, and number of months.",
            "Save the schedule and post each monthly amortization entry as periods arrive.",
        ),
        links=(
            HelpLink("Open Prepaid Expenses", "/prepaids"),
            HelpLink("Open Month-End Close", "/close"),
        ),
        tour=(
            TourStep(
                target="prepaids-add-btn",
                route="/prepaids",
                title="Create a prepaid schedule",
                body="Set up an annual expense here to spread it automatically across monthly periods.",
            ),
        ),
    ),
    HelpArticle(
        id="openings",
        title="Opening Balances & Parallel-Run Comparison",
        short_title="Opening Balances",
        route="/openings",
        keywords=(
            "opening",
            "openings",
            "opening balance",
            "opening balances",
            "starting balance",
            "migrate books",
            "parallel run",
            "cutover",
            "trial balance import",
        ),
        summary=(
            "Opening Balances lets you bring starting balances from your previous accounting "
            "system via a CSV trial balance import, and compare a parallel-run trial balance "
            "to confirm zero discrepancies after switching."
        ),
        steps=(
            "Open Opening balances from the left sidebar (route /openings).",
            "Upload your starting trial balance CSV (with account codes, debits, and credits) and click Preview.",
            "Verify debits equal credits and post the opening journal entry.",
            "Optionally use Parallel-run trial balance below to compare your old software against LedgerPilot.",
        ),
        links=(
            HelpLink("Open Opening Balances", "/openings"),
            HelpLink("Open Chart of Accounts", "/accounts"),
        ),
        tour=(
            TourStep(
                target="openings-import",
                route="/openings",
                title="Import opening balances",
                body="Upload your starting trial balance CSV, preview every line, and post a balanced cutover entry.",
            ),
        ),
    ),
    HelpArticle(
        id="ledger",
        title="General Ledger & Manual Journal Entries",
        short_title="General Ledger",
        route="/ledger",
        keywords=(
            "ledger",
            "general ledger",
            "journal",
            "journal entry",
            "manual journal",
            "debit",
            "credit",
            "reverse",
            "reversal",
            "audit trail",
            "immutable",
            "کھاتہ",
        ),
        summary=(
            "The General Ledger is LedgerPilot's immutable double-entry record of every "
            "posted transaction. You can inspect journal details, create manual adjusting "
            "journals, or post a clean reversal if something needs correcting."
        ),
        steps=(
            "Open General ledger from the left sidebar (route /ledger).",
            "Use the top action buttons to create a manual journal entry or filter by date/account.",
            "Click any journal row to inspect its debit/credit lines, attached evidence, and comments.",
            "To correct a posted entry safely, open it and click Reverse instead of deleting history.",
        ),
        links=(
            HelpLink("Open General Ledger", "/ledger"),
            HelpLink("Open Chart of Accounts", "/accounts"),
            HelpLink("Open Activity Log", "/activity"),
        ),
        tour=(
            TourStep(
                target="ledger-actions",
                route="/ledger",
                title="Post or filter journal entries",
                body="Create manual adjusting journals or inspect posted double-entry records here.",
            ),
        ),
    ),
    HelpArticle(
        id="supplier-portals",
        title="Supplier Portals (Utility, Telecom & Cloud Billing)",
        short_title="Supplier Portals",
        route="/supplier-portals",
        keywords=(
            "supplier portal",
            "supplier portals",
            "portal",
            "fetch latest",
            "fetch invoice",
            "utility",
            "telecom",
            "aws",
            "cloud billing",
            "totp",
            "two-step",
            "billing portal",
            "سپلائر پورٹل",
        ),
        summary=(
            "Supplier Portals stores view-only billing logins (plus optional 2FA/TOTP keys) "
            "for utility, telecom, software, and cloud suppliers so their invoices can be "
            "collected and turned into reviewable draft bills."
        ),
        steps=(
            "Open Supplier portals from the sidebar (or Settings → Suppliers → Supplier Portals).",
            "Enter the supplier name, portal type, view-only billing login, and optional 2FA setup key (or click a Quick fill button to try the form).",
            "Save the connection, then review Connected portals and any imported draft bills below.",
        ),
        links=(
            HelpLink("Open Supplier Portals", "/supplier-portals"),
            HelpLink("Open Draft Review", "/drafts"),
            HelpLink("Open Settings → Suppliers", "/settings"),
        ),
        tour=(
            TourStep(
                target="supplier-connect-portal",
                route="/supplier-portals",
                title="Connect a supplier billing portal",
                body="Enter a view-only billing login (or try a Quick fill preset) and save it securely here.",
            ),
        ),
        hosted_guard="supplier_portal_sync",
        hosted_note=(
            "Note: On the hosted cloud deployment, automated 'Fetch latest invoice' portal "
            "sync is restricted for security and runs only in self-hosted environments. You "
            "can still save portal records, forward supplier bills by email (/connectors), "
            "or snap/upload invoices in Capture (/capture)."
        ),
    ),
    HelpArticle(
        id="supplier-payments",
        title="Supplier Payments (Two-Person Approval & Bank Export)",
        short_title="Supplier Payments",
        route="/supplier-payments",
        keywords=(
            "supplier payment",
            "supplier payments",
            "pay supplier",
            "beneficiary",
            "supplier bank",
            "supplier bank details",
            "iban",
            "maker checker",
            "maker-checker",
            "two person",
            "approve payment",
            "bank file",
            "sepa",
            "ach",
            "nacha",
            "payment batch",
            "confirm payment",
            "سپلائر پیمنٹ",
        ),
        summary=(
            "Supplier Payments protects outgoing money with strict two-person (maker-checker) "
            "controls: one teammate adds supplier bank details and prepares a payment draft, "
            "and a different Owner or Accountant verifies the bank details and approves the payout."
        ),
        steps=(
            "Open Supplier payments (route /supplier-payments or Settings → Suppliers → Supplier Payments).",
            "Add the supplier's bank details (IBAN / account number) — a second teammate must verify those details before use.",
            "Under Prepare a payment, choose an open bill, pick the verified bank account, and enter the amount.",
            "A different Owner or Accountant approves the payment under Approve payments, exports the bank file (SEPA/ACH/CSV), and records bank confirmation.",
        ),
        links=(
            HelpLink("Open Supplier Payments", "/supplier-payments"),
            HelpLink("Open Team Settings", "/settings"),
            HelpLink("Open Purchases", "/purchases"),
        ),
        tour=(
            TourStep(
                target="supplier-add-bank",
                route="/supplier-payments",
                title="1. Add & verify supplier bank details",
                body="Save the supplier's IBAN or bank account here. A second teammate must confirm it before payments can be prepared.",
            ),
            TourStep(
                target="supplier-prepare-payment",
                route="/supplier-payments",
                title="2. Prepare a payment draft",
                body="Pick an open bill, choose the verified bank account, and submit a draft payment for approval.",
            ),
            TourStep(
                target="supplier-approve-payments",
                route="/supplier-payments",
                title="3. Two-person approval & bank export",
                body="A different Owner or Accountant approves the payment here, exports the bank file, and logs confirmation.",
            ),
        ),
    ),
    HelpArticle(
        id="purchase-orders",
        title="Purchase Orders & Price-Variance Checks",
        short_title="Purchase Orders",
        route="/purchase-orders",
        keywords=(
            "purchase order",
            "purchase orders",
            "po",
            "three way match",
            "3-way match",
            "price variance",
            "check bill against po",
            "procurement",
        ),
        summary=(
            "Purchase Orders lets you issue formal POs before buying, match incoming "
            "supplier bills against the approved PO, and flag or approve price variances "
            "before paying."
        ),
        steps=(
            "Open Purchase orders via Ctrl+K → Purchase orders (route /purchase-orders).",
            "Create a Purchase Order with the supplier, items, quantities, and agreed unit prices.",
            "When the supplier bill arrives, use Check supplier bill against PO to catch overbilling or price variances.",
        ),
        links=(
            HelpLink("Open Purchase Orders", "/purchase-orders"),
            HelpLink("Open Purchases", "/purchases"),
        ),
        tour=(
            TourStep(
                target="po-create",
                route="/purchase-orders",
                title="Create a Purchase Order",
                body="Enter the supplier and agreed line amounts here before ordering.",
            ),
            TourStep(
                target="po-match",
                route="/purchase-orders",
                title="Check bills against POs",
                body="Match incoming supplier bills against your PO to spot price or quantity variances automatically.",
            ),
        ),
    ),
    HelpArticle(
        id="collections",
        title="Customer Collections & Follow-Up Call Queue",
        short_title="Collections",
        route="/collections",
        keywords=(
            "collection",
            "collections",
            "overdue customer",
            "escalation",
            "call queue",
            "60 day",
            "follow up customer",
            "chase invoice",
            "dunning",
        ),
        summary=(
            "Collections automates polite follow-up reminders on overdue customer invoices "
            "using an escalation tone ladder and builds a 60+ day phone-call task queue "
            "for seriously overdue accounts."
        ),
        steps=(
            "Open Collections via Ctrl+K → Collections (route /collections).",
            "Configure your reminder tone and escalation ladder (friendly → firm → final notice).",
            "Work through the 60+ day phone-call task queue to log follow-up calls and promises to pay.",
        ),
        links=(
            HelpLink("Open Collections", "/collections"),
            HelpLink("Open Sales", "/sales"),
            HelpLink("Open Reminders", "/reminders"),
        ),
        tour=(
            TourStep(
                target="collections-ladder",
                route="/collections",
                title="Configure reminder escalation",
                body="Set how reminder tones escalate as customer invoices age past their due date.",
            ),
        ),
    ),
    HelpArticle(
        id="receipt-capture-drafts",
        title="Receipt Capture, Documents Vault & Draft Review",
        short_title="Receipts & Drafts",
        route="/capture",
        keywords=(
            "receipt",
            "receipts",
            "snap",
            "capture",
            "scan",
            "ocr",
            "upload pdf",
            "upload receipt",
            "draft",
            "drafts",
            "draft review",
            "documents",
            "evidence",
            "attachment",
            "mobile upload",
            "public upload link",
            "رسید اپلوڈ",
        ),
        summary=(
            "Capture receipts or supplier PDFs by photo, file upload, or a shareable mobile "
            "upload link. LedgerPilot extracts vendor, date, tax, and totals into a Draft "
            "for your review before anything touches the General Ledger."
        ),
        steps=(
            "Open Capture (route /capture) to snap/upload a receipt or generate a mobile upload link for your team.",
            "LedgerPilot scans the file and creates a reviewable draft bill or invoice.",
            "Open Draft review (/drafts) to verify the extracted fields and approve/post into your books.",
            "View all stored attachments anytime in Documents (/evidence).",
        ),
        links=(
            HelpLink("Open Receipt Capture", "/capture"),
            HelpLink("Open Draft Review", "/drafts"),
            HelpLink("Open Documents Vault", "/evidence"),
        ),
        tour=(
            TourStep(
                target="capture-upload",
                route="/capture",
                title="Snap or upload a receipt",
                body="Drop a photo or PDF here (or share a mobile upload link) to extract bill details automatically.",
            ),
            TourStep(
                target="drafts-panel",
                route="/drafts",
                title="Review & approve extracted drafts",
                body="Every scanned receipt lands here first so you can verify amounts and accounts before posting.",
            ),
        ),
    ),
    HelpArticle(
        id="inventory",
        title="Inventory, Stock Adjustments & Low-Stock Alerts",
        short_title="Inventory",
        route="/inventory",
        keywords=(
            "inventory",
            "stock",
            "sku",
            "skus",
            "warehouse",
            "cogs",
            "cost of goods",
            "low stock",
            "adjust stock",
            "landed cost",
            "product",
            "products",
            "اسٹاک",
        ),
        summary=(
            "Inventory tracks product SKUs, stock quantities, reorder thresholds, low-stock "
            "alerts, stock adjustments, and Cost of Goods Sold (COGS) entries."
        ),
        steps=(
            "Open Inventory from the left sidebar (route /inventory).",
            "Click Add SKU to define an item code, name, unit cost, selling price, and low-stock alert threshold.",
            "Use Adjust stock on any item to record stock-in, stock-out, shrinkage, or landed-cost adjustments.",
        ),
        links=(
            HelpLink("Open Inventory", "/inventory"),
            HelpLink("Open Purchases", "/purchases"),
            HelpLink("Open Sales", "/sales"),
        ),
        tour=(
            TourStep(
                target="inventory-add-btn",
                route="/inventory",
                title="Add an inventory SKU",
                body="Click here to create a tracked product with reorder alerts and linked inventory/COGS accounts.",
            ),
            TourStep(
                target="inventory-panel",
                route="/inventory",
                title="Monitor & adjust stock levels",
                body="Track on-hand quantities, low-stock warnings, and record stock adjustments here.",
            ),
        ),
    ),
    HelpArticle(
        id="reports",
        title="Financial Reports, Cash Forecast & Ask Books",
        short_title="Financial Reports",
        route="/reports",
        keywords=(
            "report",
            "reports",
            "profit and loss",
            "profit & loss",
            "p&l",
            "pnl",
            "income statement",
            "balance sheet",
            "trial balance",
            "aging",
            "receivables",
            "payables",
            "cash forecast",
            "cash flow",
            "budget",
            "budget vs actual",
            "custom report",
            "ask books",
            "export pdf",
            "رپورٹ",
        ),
        summary=(
            "Financial Reports gives you 9 live views — Profit & Loss, Balance Sheet, Trial "
            "Balance, Receivables Aging, Payables Aging, Cash Forecast, Tax Support, Budget "
            "vs. Actual, and Custom Reports — plus Ask Books to query your numbers in plain language."
        ),
        steps=(
            "Open Reports from the left sidebar (route /reports).",
            "Switch tabs across Profit & Loss, Balance Sheet, Trial Balance, Aging, Cash Forecast, Budgets, or Custom Reports.",
            "Set your date range or comparison period, click any figure to drill down into its journal entries, or export PDF/CSV.",
            "Use the Ask Books bar above the tabs to ask questions about your live balances.",
        ),
        links=(
            HelpLink("Open Reports", "/reports"),
            HelpLink("Open Tax Returns", "/tax"),
            HelpLink("Open Group Reporting", "/group-reporting"),
        ),
        tour=(
            TourStep(
                target="reports-tabs",
                route="/reports",
                title="Explore all 9 financial reports",
                body="Switch between Profit & Loss, Balance Sheet, Trial Balance, Aging, Cash Forecast, Budgets, and Custom Reports here.",
            ),
        ),
    ),
    HelpArticle(
        id="tax-returns",
        title="Regional Tax, VAT & GST Returns",
        short_title="Tax Returns",
        route="/tax",
        keywords=(
            "tax",
            "tax return",
            "tax returns",
            "vat",
            "gst",
            "sales tax",
            "fbr",
            "filing",
            "tax period",
            "tax rate",
            "withholding",
            "ٹیکس",
        ),
        summary=(
            "Tax Returns computes VAT, GST, or regional sales tax returns directly from "
            "posted invoices and bills, schedules filing periods, and lets you review "
            "adjustments and mark returns filed."
        ),
        steps=(
            "Open Tax returns from the left sidebar (route /tax).",
            "Select or schedule a filing period to inspect collected output tax, input tax credits, and net payable/refundable.",
            "Drill into supporting transactions, export the filing summary, and mark the return filed once submitted.",
        ),
        links=(
            HelpLink("Open Tax Returns", "/tax"),
            HelpLink("Open Reports", "/reports"),
        ),
        tour=(
            TourStep(
                target="tax-panel",
                route="/tax",
                title="Prepare & review tax filing periods",
                body="Inspect calculated output/input tax per period, verify supporting entries, and mark returns filed here.",
            ),
        ),
    ),
    HelpArticle(
        id="month-end-close",
        title="Month-End Close & Period Locking",
        short_title="Month-End Close",
        route="/close",
        keywords=(
            "close",
            "month end",
            "month-end",
            "lock period",
            "period lock",
            "accounting period",
            "close checklist",
            "readiness",
            "close books",
        ),
        summary=(
            "Month-End Close walks your team through a readiness checklist (reconciled banks, "
            "reviewed drafts, accruals, tax checks) and locks the period so past numbers "
            "cannot be accidentally changed."
        ),
        steps=(
            "Open Month-end close from the left sidebar (route /close).",
            "Choose the accounting period from the Accounting period dropdown.",
            "Complete the close checklist and verify every readiness check is green.",
            "Click Lock period to protect finalized historical figures.",
        ),
        links=(
            HelpLink("Open Month-End Close", "/close"),
            HelpLink("Open Reconciliation", "/reconciliation"),
            HelpLink("Open Financial Audit", "/financial-audit"),
        ),
        tour=(
            TourStep(
                target="close-period-select",
                route="/close",
                title="Pick the accounting period & lock it",
                body="Choose the month or quarter you're closing here, review readiness checks below, and lock the period when complete.",
            ),
        ),
    ),
    HelpArticle(
        id="financial-audit",
        title="Financial Audit & Anomaly Detection",
        short_title="Financial Audit",
        route="/financial-audit",
        keywords=(
            "audit",
            "financial audit",
            "anomaly",
            "anomalies",
            "duplicate",
            "duplicates",
            "discrepancy",
            "safeguards",
            "audit check",
            "audit report",
            "auditor",
            "آڈٹ",
        ),
        summary=(
            "Financial Audit scans your books for unbalanced journals, duplicate bills or "
            "payments, missing receipts, suspicious spikes, and tax issues — generating an "
            "executive summary, severity charts, and actionable next steps."
        ),
        steps=(
            "Open Financial audit from the left sidebar (route /financial-audit).",
            "Click Run financial check to analyze your selected date window.",
            "Review findings grouped by severity and category, enable Automatic safeguards, and track past runs in Audit history.",
        ),
        links=(
            HelpLink("Open Financial Audit", "/financial-audit"),
            HelpLink("Open Activity Log", "/activity"),
        ),
        tour=(
            TourStep(
                target="audit-run",
                route="/financial-audit",
                title="Run an automated financial audit",
                body="Start a full books check here to detect duplicates, anomalies, missing receipts, and posting issues.",
            ),
        ),
    ),
    HelpArticle(
        id="ai-assistant",
        title="AI Accounting Assistant (Copilot)",
        short_title="AI Assistant",
        route="/ai-assistant",
        keywords=(
            "ai",
            "ai assistant",
            "copilot",
            "ai copilot",
            "preview entry",
            "unexplained bank",
            "contract check",
            "13 week",
            "13-week",
            "cash flow forecast",
            "ai pause",
            "ai budget",
            "ask ai",
        ),
        summary=(
            "The AI Accounting Assistant helps you preview accounting entries before posting, "
            "match unexplained bank lines, chase missing documents, record expenses by voice, "
            "check invoices against contracts, and build a 13-week cash-flow forecast — with "
            "full human approval before anything posts."
        ),
        steps=(
            "Open AI assistant from the left sidebar (route /ai-assistant).",
            "Pick a workflow card (Preview an entry, Match bank line, Voice expense, Contract check, or 13-week forecast).",
            "Review every AI suggestion carefully before approving, or adjust monthly limits and pause AI anytime in Usage limits & pause control.",
        ),
        links=(
            HelpLink("Open AI Assistant", "/ai-assistant"),
            HelpLink("Open Autonomous Office", "/autonomous-office"),
            HelpLink("Open Usage Limits", "/usage-limits"),
        ),
        tour=(
            TourStep(
                target="ai-hub-workspace",
                route="/ai-assistant",
                title="Explore AI accounting workflows",
                body="Preview journal entries, match tricky bank lines, verify contracts, or run a 13-week cash forecast here.",
            ),
        ),
    ),
    HelpArticle(
        id="autonomous-office",
        title="Autonomous Finance Office",
        short_title="Autonomous Office",
        route="/autonomous-office",
        keywords=(
            "autonomous",
            "autonomous office",
            "autonomous finance",
            "autopilot",
            "automated office",
            "background bookkeeping",
        ),
        summary=(
            "Autonomous Finance Office coordinates automated background bookkeeping routines "
            "and surfaces only exceptions or high-value decisions that need human sign-off."
        ),
        steps=(
            "Open Autonomous office from the left sidebar (route /autonomous-office).",
            "Review the active automation workflows, recent automated actions, and any items paused for your approval.",
        ),
        links=(
            HelpLink("Open Autonomous Office", "/autonomous-office"),
            HelpLink("Open Quick Review", "/review"),
            HelpLink("Open AI Assistant", "/ai-assistant"),
        ),
        tour=(
            TourStep(
                target="autonomous-office-panel",
                route="/autonomous-office",
                title="Monitor autonomous bookkeeping",
                body="Track automated runs and approve exceptions from one control center.",
            ),
        ),
    ),
    HelpArticle(
        id="whatsapp-slack-reminders",
        title="WhatsApp AI Bot, Slack & Reminders",
        short_title="WhatsApp, Slack & Reminders",
        route="/reminders",
        keywords=(
            "whatsapp",
            "slack",
            "reminder",
            "reminders",
            "webhook",
            "email reminder",
            "pdf report",
            "send report",
            "chat bot",
            "bot",
            "notification",
            "alerts",
            "واٹس ایپ",
        ),
        summary=(
            "Connect WhatsApp and Slack separately under Settings (or Reminders) so you can "
            "chat with Balanc AI on WhatsApp (ask balances, request PDF chart reports, "
            "forward receipt photos to create draft bills, or approve runs with TOTP), get "
            "Slack alerts, and dispatch email/WhatsApp/Slack reminders for missing receipts "
            "or overdue bills."
        ),
        steps=(
            "To connect channels, go to Settings → WhatsApp (link your phone number) and Settings → Slack (paste your Slack Incoming Webhook URL).",
            "Open Reminders (route /reminders or Settings → Reminders) to send one-off reminders or schedule recurring follow-ups.",
            "On WhatsApp, message your linked Balanc number in English, Urdu, or Roman Urdu to ask balances, create draft invoices, forward receipt photos, or request emailed PDF chart reports.",
        ),
        links=(
            HelpLink("Open Reminders", "/reminders"),
            HelpLink("Open Settings (WhatsApp & Slack)", "/settings"),
        ),
        tour=(
            TourStep(
                target="reminders-dispatch",
                route="/reminders",
                title="Send reminders via WhatsApp, Slack or Email",
                body="Choose an open bill or invoice (or custom note) and dispatch reminders across your connected channels here.",
            ),
        ),
    ),
    HelpArticle(
        id="daily-reconciliation-sla",
        title="Daily Reconciliation Checklist (SLA)",
        short_title="Daily Reconciliation",
        route="/reconciliation-sla",
        keywords=(
            "daily reconciliation",
            "sla",
            "reconciliation sla",
            "daily checklist",
            "missing receipts",
            "open items",
        ),
        summary=(
            "Daily Reconciliation pulls every open bank line, missing receipt, and "
            "unapproved draft into one daily checklist with SLA targets and reminders."
        ),
        steps=(
            "Open Daily reconciliation via Ctrl+K → Daily reconciliation (route /reconciliation-sla).",
            "Set your daily close goal, send nudge reminders, and clear open items from the checklist.",
        ),
        links=(
            HelpLink("Open Daily Reconciliation", "/reconciliation-sla"),
            HelpLink("Open Reconciliation", "/reconciliation"),
        ),
    ),
    HelpArticle(
        id="payout-reconciliation",
        title="Merchant Payout Splits (Stripe, Shopify & Gateways)",
        short_title="Bank Feed & Payouts",
        route="/payout-reconciliation",
        keywords=(
            "payout",
            "payouts",
            "merchant payout",
            "stripe payout",
            "shopify payout",
            "split payout",
            "gateway fee",
            "gross sales",
            "net deposit",
        ),
        summary=(
            "Bank Feed & Payouts splits lump-sum merchant payouts (from Stripe, Shopify, "
            "or payment gateways) into gross sales, processor fees, refunds, and the exact "
            "net deposit that hits your bank."
        ),
        steps=(
            "Open Bank feed & payouts via Ctrl+K (route /payout-reconciliation).",
            "Enter the payout breakdown (gross sales, fees, refunds, net bank deposit) under Split a merchant payout and save.",
        ),
        links=(
            HelpLink("Open Payout Reconciliation", "/payout-reconciliation"),
            HelpLink("Open Banking", "/banking"),
        ),
    ),
    HelpArticle(
        id="voice-instructions",
        title="Voice Notes to Draft Bills & Invoices",
        short_title="Voice Notes",
        route="/voice-instructions",
        keywords=(
            "voice",
            "voice note",
            "voice notes",
            "audio",
            "microphone",
            "dictate",
            "spoken",
            "آواز",
        ),
        summary=(
            "Voice Notes lets you record or upload a quick spoken memo (in English, Urdu, "
            "or Roman Urdu) and turns it into a reviewable draft bill or invoice."
        ),
        steps=(
            "Open Voice notes via Ctrl+K → Voice notes (route /voice-instructions) or inside AI Assistant.",
            "Record or upload your audio memo and click Create draft.",
            "Review the parsed vendor, amount, and account before posting to your books.",
        ),
        links=(
            HelpLink("Open Voice Notes", "/voice-instructions"),
            HelpLink("Open Draft Review", "/drafts"),
        ),
    ),
    HelpArticle(
        id="accounting-expansion",
        title="Revenue Schedules, Payroll Splits & Short-Paid Invoices",
        short_title="Revenue & Payroll",
        route="/accounting-expansion",
        keywords=(
            "revenue recognition",
            "revenue schedule",
            "deferred revenue",
            "payroll",
            "payroll split",
            "salary",
            "short paid",
            "short-paid",
            "partial write off",
            "تنخواہ",
        ),
        summary=(
            "Revenue & Payroll handles multi-month contract revenue recognition schedules, "
            "splitting gross payroll into wages/taxes/benefits, and resolving short-paid invoices."
        ),
        steps=(
            "Open Revenue & payroll via Ctrl+K (route /accounting-expansion).",
            "Choose Prepare a schedule or split, fill in the contract or payroll lines, and save.",
        ),
        links=(
            HelpLink("Open Revenue & Payroll", "/accounting-expansion"),
            HelpLink("Open General Ledger", "/ledger"),
        ),
    ),
    HelpArticle(
        id="connectors-and-developer",
        title="Connected Feeds, Email Bill Forwarding, QuickBooks/Xero & Developer API",
        short_title="Connectors & API",
        route="/connectors",
        keywords=(
            "connector",
            "connectors",
            "integration",
            "integrations",
            "quickbooks",
            "qbo",
            "xero",
            "shopify",
            "email forwarding",
            "forward bill",
            "cloud folder",
            "google drive",
            "dropbox",
            "api key",
            "developer api",
            "outbound webhook",
            "webhooks",
            "export books",
        ),
        summary=(
            "Connected Feeds lets you forward supplier bills by email straight into Drafts, "
            "connect bank/commerce/cloud-folder feeds, export books to QuickBooks or Xero, "
            "and manage scoped Developer API keys and signed outbound webhooks."
        ),
        steps=(
            "Open Connected feeds via Ctrl+K → Connected feeds (route /connectors) or Settings → Integrations.",
            "Copy your workspace bill-forwarding email address to auto-draft emailed supplier invoices.",
            "Connect QuickBooks/commerce integrations or export your books, and use /developer-api for scoped API keys and outbound webhooks.",
        ),
        links=(
            HelpLink("Open Connected Feeds", "/connectors"),
            HelpLink("Open Developer API", "/developer-api"),
            HelpLink("Open Settings → Integrations", "/settings"),
        ),
        hosted_guard="xero_sync",
        hosted_note=(
            "Note: On the hosted cloud deployment, live Xero sync is unavailable (only QuickBooks "
            "and local/export workflows are active in hosted mode)."
        ),
        tour=(
            TourStep(
                target="connectors-panel",
                route="/connectors",
                title="Connect feeds, email forwarding & exports",
                body="Set up email bill forwarding, connect external feeds, or export your books to QuickBooks/Xero here.",
            ),
        ),
    ),
    HelpArticle(
        id="firm-and-group",
        title="Firm Workspace, Group Consolidation & Enterprise Operations",
        short_title="Firm & Group Ops",
        route="/portfolio",
        keywords=(
            "firm",
            "firm workspace",
            "portfolio",
            "multi company",
            "multiple companies",
            "group reporting",
            "consolidation",
            "intercompany",
            "bulk import",
            "data migration",
            "usage limits",
            "disaster recovery",
            "backup",
            "encryption",
            "encryption key",
            "sso",
            "single sign on",
            "region",
            "document scanning",
            "benchmarks",
        ),
        summary=(
            "For accounting firms and multi-entity groups, LedgerPilot includes Firm Workspace "
            "(/portfolio) to triage all client books, Group Reporting (/group-reporting) for "
            "multi-currency consolidation, plus Bulk Import (/bulk-import), Data Migration "
            "(/data-migration), Usage Limits (/usage-limits), Disaster Recovery (/disaster-recovery), "
            "Data Encryption (/encryption-keys), and Enterprise SSO (/enterprise-sso)."
        ),
        steps=(
            "Open Firm workspace (/portfolio) to monitor close readiness and overdue work across all your businesses.",
            "Use Group reporting (/group-reporting) to combine statements across companies and eliminate intercompany balances.",
            "Use Bulk import (/bulk-import), Data migration (/data-migration), Usage limits (/usage-limits), or Disaster recovery (/disaster-recovery) for large-scale workspace administration.",
        ),
        links=(
            HelpLink("Open Firm Workspace", "/portfolio"),
            HelpLink("Open Group Reporting", "/group-reporting"),
            HelpLink("Open Bulk Import", "/bulk-import"),
            HelpLink("Open Usage Limits", "/usage-limits"),
        ),
    ),
    HelpArticle(
        id="activity-and-search",
        title="Activity Log & Global Record Search",
        short_title="Activity & Search",
        route="/activity",
        keywords=(
            "activity",
            "activity log",
            "audit log",
            "history",
            "who changed",
            "search",
            "search records",
            "find invoice",
            "find bill",
            "find transaction",
            "تلاش",
        ),
        summary=(
            "Activity shows a chronological trail of who created, edited, approved, or "
            "locked records in your workspace. Search (/search) lets you find any invoice, "
            "bill, journal, contact, or document by keyword, reference number, or amount."
        ),
        steps=(
            "Open Activity (route /activity) to audit every action taken by your team.",
            "Click the magnifying-glass document icon in the top bar (or open /search) to search across all invoices, bills, journals, and contacts.",
        ),
        links=(
            HelpLink("Open Activity Log", "/activity"),
            HelpLink("Open Global Search", "/search"),
        ),
    ),
    HelpArticle(
        id="settings-team-billing-language",
        title="Settings, Team, Roles, Billing, Language, Theme & Sign Out",
        short_title="Settings & Preferences",
        route="/settings",
        keywords=(
            "settings",
            "setting",
            "team",
            "invite",
            "member",
            "role",
            "roles",
            "permissions",
            "owner",
            "accountant",
            "bookkeeper",
            "reviewer",
            "viewer",
            "billing",
            "subscription",
            "plan",
            "stripe",
            "upgrade",
            "security",
            "privacy",
            "delete data",
            "export data",
            "language",
            "urdu",
            "roman urdu",
            "bhasha",
            "zaban",
            "dark mode",
            "light mode",
            "theme",
            "logout",
            "log out",
            "sign out",
            "زبان",
            "اردو",
            "سیٹنگز",
            "لاگ آؤٹ",
        ),
        summary=(
            "Settings is your hub for Business policy, inviting Team members (Owner, Accountant, "
            "Bookkeeper, Reviewer, Viewer), viewing Permissions, managing your Billing plan, "
            "connecting Integrations/WhatsApp/Slack/Reminders/Suppliers, and Security/Privacy. "
            "You can also switch language (EN / اردو / Roman Urdu), toggle dark/light theme, "
            "or sign out from the top bar anytime."
        ),
        steps=(
            "Open Settings from the bottom of the left sidebar (route /settings).",
            "Use the tabs across the top for Business, Team, Permissions, Billing, Integrations, WhatsApp, Slack, Reminders, Suppliers, Security, and Privacy.",
            "In the top bar, switch between EN, اردو (RTL), and Roman Urdu, toggle Dark/Light mode, or click Sign out (also available on the Workspace Selection screen).",
        ),
        links=(
            HelpLink("Open Settings", "/settings"),
            HelpLink("Open Billing", "/settings/billing"),
        ),
        tour=(
            TourStep(
                target="settings-tabs",
                route="/settings",
                title="All workspace settings in one bar",
                body="Switch between Business, Team, Permissions, Billing, Integrations, WhatsApp, Slack, Reminders, Suppliers, Security, and Privacy here.",
            ),
            TourStep(
                target="nav-language-select",
                route="/settings",
                title="Change language anytime",
                body="Switch between English, Urdu (RTL), and Roman Urdu here — your choice is saved automatically.",
            ),
            TourStep(
                target="nav-theme-toggle",
                route="/settings",
                title="Switch Light or Dark mode",
                body="Toggle between LedgerPilot's warm parchment Light theme and Dark mode.",
            ),
            TourStep(
                target="nav-sign-out",
                route="/settings",
                title="Sign out safely",
                body="Click here to end your session (or use Settings → Security to sign out of all devices).",
            ),
        ),
    ),
)

ARTICLE_BY_ID: dict[str, HelpArticle] = {art.id: art for art in HELP_ARTICLES}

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
        "am",
        "be",
        "can",
        "could",
        "would",
        "should",
        "do",
        "does",
        "did",
        "i",
        "my",
        "me",
        "we",
        "our",
        "you",
        "your",
        "how",
        "what",
        "where",
        "when",
        "why",
        "which",
        "this",
        "that",
        "these",
        "those",
        "it",
        "its",
        "use",
        "using",
        "about",
        "help",
        "please",
        "with",
        "from",
        "into",
        "need",
        "want",
        "tell",
        "show",
        "guide",
        "explain",
        "feature",
        "features",
        "ki",
        "ka",
        "ke",
        "ko",
        "se",
        "mein",
        "hai",
        "hain",
        "ho",
        "kya",
        "kaise",
        "karein",
        "karna",
        "karo",
        "batao",
    }
)

_CONTEXTUAL_PAGE_PHRASES = (
    "this page",
    "this screen",
    "this tab",
    "this view",
    "what is here",
    "what can i do here",
    "how does this work",
    "guide me here",
    "yahan",
    "is page",
    "یہاں",
)


def _stem(tok: str) -> str:
    """Light English singularization so 'accounts' matches 'account', 'invoices' matches 'invoice'."""
    if len(tok) > 4 and tok.endswith("ies"):
        return tok[:-3] + "y"
    if len(tok) > 3 and tok.endswith("s") and not tok.endswith(("ss", "us")):
        return tok[:-1]
    return tok


def _tokenize(text: str) -> set[str]:
    tokens: set[str] = set()
    for m in _TOKEN_RE.finditer(text or ""):
        raw = m.group(0).lower()
        if len(raw) <= 1 or raw in _STOPWORDS:
            continue
        tokens.add(raw)
        stemmed = _stem(raw)
        if stemmed != raw and stemmed not in _STOPWORDS:
            tokens.add(stemmed)
    return tokens


def app_directory_summary() -> str:
    """Compact whole-app directory so Pilo always knows every single page in LedgerPilot."""
    return "\n".join(
        f"- [{art.id}] {art.title} (route: {art.route}): {art.summary[:140]}"
        for art in HELP_ARTICLES
    )


def search_help(
    question: str,
    *,
    current_route: str = "/",
    limit: int = 5,
) -> list[tuple[HelpArticle, float]]:
    """Rank help articles against the user's question and current page route."""
    q_lower = (question or "").strip().lower()
    q_tokens = _tokenize(q_lower)
    clean_route = (current_route or "/").split("?")[0].rstrip("/") or "/"
    asks_this_page = any(p in q_lower for p in _CONTEXTUAL_PAGE_PHRASES)

    scored: list[tuple[HelpArticle, float]] = []
    for art in HELP_ARTICLES:
        kw_score = 0.0
        for kw in art.keywords:
            kw_low = kw.lower()
            if " " in kw_low or not kw_low.isalnum():
                if kw_low in q_lower:
                    kw_score += 9.0 if " " in kw_low else 3.5
                    continue
            elif kw_low in q_tokens or _stem(kw_low) in q_tokens:
                kw_score += 3.0
                continue
            kw_toks = _tokenize(kw_low)
            overlap = len(q_tokens & kw_toks)
            if overlap:
                kw_score += 1.4 * overlap

        title_tokens = _tokenize(art.title)
        summary_tokens = _tokenize(art.summary)
        steps_tokens = _tokenize(" ".join(art.steps))

        score = (
            kw_score
            + 2.4 * len(q_tokens & title_tokens)
            + 0.9 * len(q_tokens & summary_tokens)
            + 0.45 * len(q_tokens & steps_tokens)
        )

        art_route = art.route.rstrip("/") or "/"
        # Only boost the current page strongly when the user explicitly asks about "this page" / "here".
        # Never let "/" (Overview) hijack specific feature questions asked from the dashboard!
        if art_route == clean_route:
            if asks_this_page:
                score += 4.5
            elif clean_route != "/" and score > 0:
                score += 0.9
            elif clean_route != "/" and not q_tokens:
                score += 1.5

        if score > 0:
            scored.append((art, score))

    scored.sort(key=lambda pair: pair[1], reverse=True)
    return scored[:limit]


_ROUTE_SUGGESTIONS: dict[str, tuple[str, ...]] = {
    "/": (
        "How do I add a new bank account?",
        "How do I create and send a sales invoice?",
        "How do supplier payments and two-person approval work?",
        "How do I import a bank statement and reconcile?",
    ),
    "/accounts": (
        "How do I add a new bank or credit card account?",
        "How does Create with AI build my Chart of Accounts?",
        "Can I edit or deactivate an account later?",
    ),
    "/people": (
        "How do I add a new customer or supplier?",
        "Can one contact be both a customer and a supplier?",
        "How do I add a lender or borrower for Loans?",
    ),
    "/sales": (
        "How do I create a sales invoice?",
        "How do payment links and recurring invoices work?",
        "How do I issue a customer credit note or refund?",
    ),
    "/purchases": (
        "How do I enter a supplier bill?",
        "How do I pay a supplier with two-person approval?",
        "How do I match a bill against a Purchase Order?",
    ),
    "/banking": (
        "How do I add a new bank account before importing?",
        "What bank statement file formats can I import?",
        "How do I reconcile my bank account or set up bank rules?",
    ),
    "/reconciliation": (
        "How do I reconcile my bank statement?",
        "What should I do if the reconciliation difference isn't zero?",
        "Where is the Daily Reconciliation checklist?",
    ),
    "/rules": (
        "How do I create and test a bank rule?",
        "Where do suggested bank rules come from?",
    ),
    "/review": (
        "How does Quick Review speed up bookkeeping?",
        "How do I turn a merchant choice into an automatic rule?",
    ),
    "/supplier-portals": (
        "How do I connect a supplier billing portal?",
        "Why does Fetch latest invoice say unavailable on cloud?",
        "How can I auto-import supplier bills by email instead?",
    ),
    "/supplier-payments": (
        "How does two-person supplier payment approval work?",
        "How do I add and verify a supplier's bank details?",
        "How do I export the bank file and confirm payment?",
    ),
    "/refunds": (
        "How do I record a customer or supplier refund?",
        "Why does Record refund ask for a credit note?",
    ),
    "/advances": (
        "How do I record a customer deposit or supplier advance?",
        "How do I apply an open advance to an invoice or bill?",
    ),
    "/loans": (
        "How do I add a loan payable or loan receivable?",
        "How do I split a loan repayment into principal and interest?",
    ),
    "/projects": (
        "How do I create a project and track its profit margin?",
        "How do I tag invoices and bills to a project?",
    ),
    "/prepaids": (
        "How do I spread an annual expense across months?",
        "How do I post monthly prepaid amortization?",
    ),
    "/openings": (
        "How do I import opening balances from my old software?",
        "What is the parallel-run trial balance check?",
    ),
    "/ledger": (
        "How do I post a manual journal entry?",
        "How do I reverse a posted entry safely?",
    ),
    "/reports": (
        "Which financial reports are available here?",
        "How does Ask Books work on the Reports page?",
        "How do I export Profit & Loss or Balance Sheet?",
    ),
    "/tax": (
        "How do I prepare and review a VAT or sales tax return?",
        "How do I mark a tax filing period as submitted?",
    ),
    "/close": (
        "What steps should I finish before locking a month?",
        "What happens after I lock an accounting period?",
    ),
    "/financial-audit": (
        "What issues does Financial Audit check for?",
        "How do automatic safeguards protect my books?",
    ),
    "/ai-assistant": (
        "What can the AI Accounting Assistant help me do?",
        "How do I preview an AI entry or pause AI usage?",
    ),
    "/reminders": (
        "How do I connect WhatsApp and Slack separately?",
        "What commands can I send on WhatsApp?",
        "How do I send or schedule overdue bill reminders?",
    ),
    "/capture": (
        "How do I snap a receipt and turn it into a draft bill?",
        "How do I share a mobile upload link with my team?",
    ),
    "/drafts": (
        "How do I review and post scanned receipt drafts?",
        "Where do uploaded receipt images get stored?",
    ),
    "/inventory": (
        "How do I add a new inventory SKU?",
        "How do I adjust stock and set low-stock alerts?",
    ),
    "/purchase-orders": (
        "How do I create a Purchase Order?",
        "How do I check a supplier bill for price variances?",
    ),
    "/collections": (
        "How does the customer reminder escalation ladder work?",
        "How do I use the 60+ day phone-call follow-up queue?",
    ),
    "/connectors": (
        "How do I forward supplier bills by email into Drafts?",
        "How do I export my books to QuickBooks or Xero?",
        "Where do I create Developer API keys and webhooks?",
    ),
    "/settings": (
        "How do I invite teammates and set permissions?",
        "How do I switch between English, Urdu, and Roman Urdu?",
        "Where do I configure WhatsApp, Slack, and Suppliers?",
    ),
}

_DEFAULT_SUGGESTIONS: tuple[str, ...] = (
    "What can I do on this page?",
    "How do I add a new bank account?",
    "How do I create an invoice or supplier bill?",
    "How do I import a bank statement?",
)


def suggestions_for_route(route: str) -> list[str]:
    clean = (route or "/").split("?")[0].rstrip("/") or "/"
    return list(_ROUTE_SUGGESTIONS.get(clean, _DEFAULT_SUGGESTIONS))


def article_for_route(route: str) -> HelpArticle | None:
    clean = (route or "/").split("?")[0].rstrip("/") or "/"
    for art in HELP_ARTICLES:
        if (art.route.rstrip("/") or "/") == clean:
            return art
    return None
