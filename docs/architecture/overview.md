# Architecture overview

Decisions and their reasons are recorded as ADRs in this folder
([index](ADR_INDEX.md)). This page is the map.

```
Browser ── HTTPS ──> Vercel (static React app)
   │
   └─ HTTPS /api/v1, cookies + CSRF ──> Railway: API (FastAPI, uvicorn)
                                           │   runtime DB role, row-level security
                                           ├──> PostgreSQL 16  <── migrations (owner role)
                                           ├──> Redis (rate limits, report cache), optional
                                           └──> providers over HTTPS: Stripe, Groq,
                                                QuickBooks, email API, WhatsApp, Slack
                     Railway: worker ── same image, claims app.background_jobs
```

## Backend (`backend/src/ledgerpilot/`)

One FastAPI application, split into modules that each own a router (HTTP),
services (rules and workflows) and models:

| Area | Modules |
|---|---|
| Identity and tenancy | `identity` (sign-in, MFA, sessions), `tenancy` (businesses, members, roles, plans), `billing` |
| Books | `accounting` (accounts, journals, periods), `sales`, `purchases`, `trade` (invoices, bills, payments), `banking` (feeds, rules, matching) |
| Evidence | `documents` (upload, scan, OCR, extraction) |
| Reporting and close | `reports`, `audit` (financial audit graph), `workspace` (close, automations, supplier payments) |
| AI | `ai` (adapter, guardrails, budgets), `autonomous` |
| Integrations | `connectors`, `provider_integrations.py` (Stripe, QuickBooks, public plans), `public_api` (developer tokens, outbound webhooks), `notifications` |
| Platform | `jobs` (queue, worker), `observability` (metrics), `shared` (errors, security headers, outbound HTTP, containment), `database.py`, `config.py` |

### Rules that hold everywhere

- **Tenant isolation in the database.** Every tenant table has forced row-level
  security keyed on `app.business_id` and `app.user_id`, set per transaction by
  `database.set_context`. The API connects with a runtime role that does not own
  the tables; a few cross-tenant operations (job claiming, token lookup) are
  `SECURITY DEFINER` functions with their own checks.
- **The ledger is append-only.** Posted journals balance, are never edited, and are
  corrected by new entries. Period locks are enforced in the database.
- **Writes are idempotent.** Mutating requests carry an idempotency key; a repeat
  returns the first result and a reused key with a different body is rejected.
- **Errors have one shape:** `{"error": {"code", "message", "fields"?}, "request_id"}`.
- **Outbound HTTP goes through `shared/outbound.py`:** HTTPS to public addresses
  only, no redirects, size-capped.
- **AI never decides numbers.** Computed values come from the ledger; the model may
  only reword named text fields, prompts are redacted first, and a monthly
  workspace budget applies. Nothing posts without a person approving it.
- **Unready features stay off when hosted.** Routes guarded by
  `shared/containment.guarded()` answer `ERR_FEATURE_UNAVAILABLE` unless the
  operation is named in `UNVERIFIED_OPERATIONS`.

### Background work

Requests queue jobs in `app.background_jobs`; the worker
(`python -m ledgerpilot.jobs.worker`) claims them with row locks, runs the
registered handler, retries with backoff and dead-letters after the last attempt.
See [the worker runbook](../runbooks/jobs-worker.md).

### Schema

Alembic migrations in `backend/migrations/versions/` (numbered `0001`…). The API
does not change the schema at start-up; readiness fails until the database is at
least at the migration the build ships with.

## Frontend (`frontend/src/`)

React with Vite and react-query. `main.tsx` loads only the landing page for a
first-time visitor and the full app otherwise. All API calls go through the typed
client in `api/runtime.ts`, generated from `docs/contracts/openapi.json`; CI fails
if a call site does not match the contract (`npm run integration:check`). Feature
screens live in `features/`, shared controls in `components/`.

## Contracts and tests

- `docs/contracts/openapi.json` is exported from the app and checked in CI.
- Backend: pytest against real PostgreSQL, including RLS and migration tests.
- Frontend: vitest for the API client and logic, Playwright with a mocked API for
  screens, and axe for WCAG 2.1 AA.
