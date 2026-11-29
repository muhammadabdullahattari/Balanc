# AI feature proposals

**Status:** proposals for decision, not built. **Date:** 29 November 2026.

Each proposal builds on code that already exists and keeps the rules now enforced for
every model call: computed numbers come from the ledger, the model only rewords named
text fields, personal data is redacted first, the monthly workspace budget applies,
and nothing posts without a person approving it.

## Ranked by impact for effort

| # | Feature | Impact | Effort | Builds on |
|---|---|---|---|---|
| 1 | Receipt and bill capture to a reviewed draft | High | M | OCR service, `documents/extraction.py`, draft bills |
| 2 | Bank transaction categorisation that learns | High | S | `banking/merchants.py`, review queue, bank rules |
| 3 | Reconciliation suggestions with reasons | High | M | `banking/matching.py`, AI-01 explanation |
| 4 | Plain-language questions over reports | Medium | M | report service, read-only AI tools |
| 5 | Cash-flow forecast with explained drivers | Medium | M | `reports/forecast`, AI-08 scenarios |
| 6 | Unusual-entry and supplier-risk alerts | Medium | M | `trade/fraud_sentinel.py`, audit rules |
| 7 | Smarter collection reminders | Medium | S | chasing and reminders, channel preferences |

S is days, M is one to three weeks for one engineer, including tests.

## 1. Receipt and bill capture
Photograph or forward a receipt or bill; the local OCR service reads it, rules extract
supplier, date, totals and tax, and a draft bill appears for review with each field
marked by confidence. The model is used only to fill fields the rules could not read,
and its values are checked against the document text before they are shown.
**Why it beats QuickBooks:** works on low-quality phone photos and Urdu/English
mixed documents, keeps the original as evidence, and never posts on its own.
**Needs:** a confidence threshold per field, and a per-workspace monthly page budget
(the cost ledger already records pages).

## 2. Categorisation that learns
The review queue already suggests a merchant and category and remembers a person's
choice. Extend it to suggest the account, tax code and split from the business's own
history, and show why ("You chose Software for this merchant 6 times"). The model is
needed only for unseen descriptors, in batches, from the cheaper model.
**Needs:** the dead "LLM normalisation" path in `merchants.py` replaced with a real,
budgeted call, or removed.

## 3. Reconciliation suggestions
Rank candidate matches for each bank line (amount, date window, party, reference),
group many-to-one matches, and explain each suggestion in a sentence. Matching stays
deterministic; the model only writes the explanation, number-checked as today.

## 4. Questions over reports
"What did we spend on contractors last quarter compared with the one before?" answered
by choosing a report and parameters from a fixed list (no generated SQL), running it
under the user's permissions, and describing the result with numbers taken only from
it. Every answer links to the report it came from.

## 5. Cash-flow forecast with drivers
Combine open invoices and bills, recurring items and payroll into a 13-week forecast,
then explain the main drivers and risks. Accuracy is tracked against what actually
happened, which the forecast evaluation code already supports.

## 6. Unusual-entry and supplier-risk alerts
Flag journals unusual for this business (amount, account pair, timing, new supplier
with changed bank details, duplicate invoice numbers). Rules and statistics do the
detecting; the model summarises a week's alerts. Alerts never block posting on their
own.

## 7. Smarter reminders
Pick the channel and time that worked before for each customer, within quiet hours
and the reminder cap, and draft the message in the customer's language for a person
to approve on first use.

## Not proposed
- Automatic posting or payments by the model: conflicts with approval rules and the
  accounting controls.
- Free-form generated SQL over the ledger: replaced by proposal 4's fixed report list.

## Before any of these ship
- An evaluation set per feature (inputs, expected outputs, pass threshold) run in CI.
- A cheaper default model for short wording tasks, with the larger model kept for
  synthesis (the adapter has one model setting today).
- Response caching keyed by the redacted prompt, to avoid paying twice for the same
  request.
