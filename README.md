# LedgerPilot

LedgerPilot is a responsive web finance office for small businesses. The first release is web-only: a modular FastAPI backend, React/TypeScript/Vite frontend, and PostgreSQL. No native mobile application is included.

Backend: [foundation](docs/phase-2-backend-foundation.md), [business modules](docs/phase-3-business-modules.md) and [local verification](docs/phase-4-backend-verification.md). Web implementation and acceptance: [Phase 5](docs/phase-5-responsive-frontend.md). Governing status: [implementation tracker](docs/Implementation_Plan.md), [P3, P4, AI & Audit record](docs/P3_P4_AI_and_Audit_Implementation_Record.md), [Brief Gap Plan (Phases A–H)](docs/Brief_Gap_Implementation_Plan.md), [AI Benchmarks](docs/benchmarks/README.md), and [End-to-End Demo Script](docs/demo/script.md).

## Prerequisites

- Git
- Python 3.12 and `uv`
- Node.js 22 and npm (the repository includes `.nvmrc`)
- Docker Desktop with Docker Compose for local PostgreSQL and container builds

## Fresh local setup

1. Install locked backend dependencies and prepare local credentials. The helper generates missing random secrets, aligns runtime/migration URLs, preserves unrelated settings and prints only variable names:

   ```powershell
   cd backend
   uv sync --locked --all-groups
   uv run python -m ledgerpilot.local_setup prepare
   cd ..
   ```

   If a pre-existing secret is too short, preparation stops without changing the file. Before the first database start, use `prepare --replace-weak-local-secrets` to replace undersized values. After a database exists, follow the rotation procedure in [Phase 1 setup](docs/phase-1-service-setup.md). Never reuse local credentials in a hosted environment.

2. Start PostgreSQL: `docker compose up -d --wait --wait-timeout 90 postgres`. A fresh volume initializes separate runtime/migration roles. For an existing volume, run `./scripts/bootstrap-local-db.ps1` to apply current local role settings without erasing data. If port 5432 is occupied, run `uv run python -m ledgerpilot.local_setup prepare --port 15432` from `backend`, then rerun Compose. It updates `POSTGRES_PORT` and both URLs together. This workstation uses port 15432 after Windows rejected the previous binding; the template defaults to 5432.

3. From `backend`, run `uv run python -m ledgerpilot.local_setup verify`. To test password rotation, stop API/workers first and use `verify --check-rotation`; this temporarily changes and restores the runtime password. Apply migrations with `uv run alembic upgrade head`, then start the API with `uv run uvicorn ledgerpilot.main:app --reload`.

4. In a second terminal, install and start the web client:

   ```powershell
   cd frontend
   npm ci
   npm run dev
   ```

5. Open the Vite URL shown in the terminal. API docs are at `http://localhost:8000/docs`; the liveness endpoint is `http://localhost:8000/health/live`.

The API's `DATABASE_URL` must use the restricted runtime role. Use `MIGRATION_DATABASE_URL` only for Alembic/operator work; do not configure the running API with the migration credential. To erase and recreate the disposable local PostgreSQL database, run `./scripts/reset-local-db.ps1 -ConfirmReset` from PowerShell. This deletes the local Compose volume and all of its data. Real-service tests seed disposable databases; development books are not automatically populated with sample financial entries.

## Local verification

Run these commands before a pull request:

```powershell
cd backend
uv sync --locked --all-groups
uv run ruff check src tests
uv run mypy
uv run coverage run -m pytest -q
uv run coverage report
uv run python -m compileall -q src
cd ..\frontend
npm ci
npm run build
cd ..
docker build -f backend/Dockerfile -t ledgerpilot-api:local backend
```

The backend CI job also generates isolated credentials, starts real PostgreSQL, verifies restricted roles and password rotation, and removes its disposable CI volume. Unit tests use explicit synthetic settings; database checks do not require paid provider credentials. Database-backed integration tests must use a local/test database, never production data.

## Repository boundaries

- `backend/src/ledgerpilot/`: FastAPI modules; routers handle HTTP, services handle workflows/accounting rules, and repositories own persistence.
- `frontend/`: responsive React/TypeScript/Vite client. The browser never connects directly to PostgreSQL or receives private credentials.
- `docs/`: SRS, governing implementation plan, standards, and architecture decisions.
- `deploy/`: demo and future production deployment assets.
- `.github/`: CI/CD workflows and SRS-linked issue/pull request templates.

## CI and deployments

The "CI and Deployment Gate" workflow runs on every pull request and push: locked
dependencies, Ruff, mypy, the backend suite against real PostgreSQL, migration
cycle checks, the OpenAPI contract and frontend call-site inventory, frontend tests
and build, dependency and secret scans, the API container build with a Trivy scan,
and a k6 smoke test. On `main` it then deploys the web app to Vercel.

Railway builds and runs the API from `main` through its GitHub integration. The
**Release API** workflow then migrates with the migration role, waits until the
new build is serving and requires readiness, first for staging and then, after
approval, for production. A `v*` tag publishes the tested API image to GitHub
Container Registry.

## Operations

- [Deploy and roll back](docs/runbooks/deploy-and-rollback.md)
- [Environments](docs/runbooks/environments.md)
- [Monitoring and alerting](docs/runbooks/monitoring-and-alerting.md)
- [Background job worker](docs/runbooks/jobs-worker.md) (`docker-compose.worker.yml`)
- [Backup and restore](docs/runbooks/backup-and-restore.md)
- [Move to restricted database roles](docs/runbooks/move-to-restricted-database-roles.md)
- [Architecture overview](docs/architecture/overview.md) and [API guide](docs/api/README.md)

The older AWS EC2 demo assets remain in `deploy/aws/` but no workflow deploys them.

## Accounting and security invariants

Posted journals must be balanced, immutable, idempotent, auditable, and scoped to the active business. Period locks and subledger/control-account tie-outs are enforced by backend services and PostgreSQL. Bank transactions are evidence of cash movement; uncertain transactions remain in review rather than being silently posted as income or expense. The SRS is the source of requirements; record architecture changes as ADRs and update the SRS before implementation.

## Financial audit (LangGraph + RAG + Groq polishing)

LedgerPilot provides a read-only **Financial Audit** engine (`backend/src/ledgerpilot/audit/` and `/financial-audit` in the web client) supporting **monthly** (`YYYY-MM`), **yearly** (fiscal or calendar year), **emergency / on-demand** (earliest record or custom `start_date` through `end_date`, sync or `run_async` background job), and **auto-triggered** audits whenever a Balance Sheet is generated or an accounting period is locked/packaged. All math, balance sheet reconciliations, opening/closing continuities, subledger tie-outs, banking/payment rule checks, and anomaly detections run deterministically in `Decimal` tools, enriched with tenant-scoped RAG policy citations and polished into plain English via `GROQ_API_KEY` (with automatic numeric-hallucination rejection and deterministic template fallback). See [Financial Audit & LangGraph Workflow](docs/financial-audit-langgraph.md) for the full architecture diagram, API examples, and guide to adding new rules.

## Visual financial & audit reporting (Grafana + PDF/HTML/email charts)

All financial reports (**Profit & Loss**, **Monthly / Yearly summaries**, **Balance Sheet**, **Trial Balance**, **13-Week Cash Forecast**) and **Financial Audit** reports include interactive KPI stat panels and charts alongside their verifiable accounting tables, plus one-click **PDF**, **HTML**, and **Email** visual exports:

- **Provisioned Grafana OSS + Image Renderer (`docker-compose.grafana.yml`, `deploy/grafana/`):** Connects via the strictly read-only `ledgerpilot_grafana_ro` PostgreSQL role (`default_transaction_read_only = on`, `SELECT`-only RLS policies from migration `0043`) with version-controlled variable dashboards (`lp-financial-reports` and `lp-audit-reports`).
- **Offline / Cloud Fallback:** When Grafana or its `/render/d-solo/...` Image Renderer is unreachable or not deployed, LedgerPilot explicitly discloses the status and renders matching PNG charts server-side (`matplotlib` + `reportlab`) from the identical SQL figures, degrading gracefully to table-only if chart rendering fails.
- Full setup, how to run Grafana, how to add a new chart, and light/dark theme configuration: [Grafana Visual Reporting Guide](docs/grafana-visual-reporting.md).

## AI accounting assistant, enterprise automation & email configuration

- **AI Accounting Assistant (`/ai-assistant`, `backend/src/ledgerpilot/ai/`):** Implements W0 Foundation and AI-01 through AI-10 with strictly read-only RLS-scoped tools, content-hash-bound human approvals, redacted evidence exports, monthly AI budget/pause controls, entry impact previews, bank matching, client document requests, saved accounting rules, multilingual English/Urdu voice entry (`Permissions-Policy: microphone=(self)` + deterministic SHA-256 `recording_id` reply caching), contract verification, 13-week cash-flow scenarios, and month-end readiness checks. See [AI Features Plan & Tracker](docs/AI_Features_Implementation_Plan.md) and [ADR-022](docs/architecture/ADR-022-trustworthy-ai-langgraph-audit-and-ux-hardening.md).
- **Manage & Advanced Operations (`frontend/src/features/p3-automation.tsx`, `backend/src/ledgerpilot/workspace/p3_automation.py`):** WhatsApp and Slack connectors, supplier portal sync (entered by a person or fetched from the portal), and supplier payments that are exported for the bank after a verified beneficiary, an authenticator code and a second approver; LedgerPilot does not send money itself. Operations not yet verified for hosted use, including supplier payment approval, portal sync, online data migrations, disaster-recovery drills and bulk ingestion, are blocked on hosted deployments unless named in `UNVERIFIED_OPERATIONS` (see `UnverifiedOperation` in `backend/src/ledgerpilot/config.py`). Full summary: [P3, P4, AI & Audit Implementation Record](docs/P3_P4_AI_and_Audit_Implementation_Record.md).
- **Hosted outbound email delivery (`backend/src/ledgerpilot/identity/mail.py`):** Client document requests and email reminders only mark sends as `sent` after provider confirmation (`502` on failure). On cloud hosts that block outbound TCP port `587` (such as Railway), configure an HTTPS email API key (`BREVO_API_KEY` + `BREVO_FROM`, `RESEND_API_KEY` + verified `RESEND_FROM`, or `SENDGRID_API_KEY` + `SENDGRID_FROM`).

## Local identity mailbox

Mailpit's browser port is configured with `MAILPIT_UI_PORT` (default `8025`); this sets both the Compose host port and the local mailbox link. It does not change `SMTP_PORT` (default `1025`). Pending signup survives a temporary SMTP outage; use the original registration browser to resend when delivery recovers. No automatic email queue is configured. `RATE_WINDOW_SECONDS` and `RATE_COOLDOWN_MAX_SECONDS` default to `60` and support values from 1 to 3600; defaults need no `.env` changes. See [the QA resolution record](docs/qa-findings-resolution.md).

Start `docker compose -f docker-compose.auth.yml up -d` from the repository root and enable `AUTH_DELIVERY_ENABLED=true` in the private environment. Mailpit captures real local verification/reset messages at `http://127.0.0.1:8025`. Keep the generated MFA encryption key backed up privately. Browser authentication requires HTTPS and an explicitly allowed origin; see the Phase 2 record for Secure-cookie and CSRF setup.

## Local document scanning and OCR

Run `uv run python -m ledgerpilot.local_setup prepare` from `backend` to prepare missing local secrets without displaying them. Preserve the evidence encryption and export signing keys in private backup; replacing them can make originals unreadable or break signing continuity. Set `OCR_ENABLED=true` in the ignored root environment, then run `docker compose -f docker-compose.documents.yml up -d --build --wait --wait-timeout 300` from the root. ClamAV and the Tesseract/Poppler parser are local services without a paid API. They require downloads, local disk and RAM; their configured memory ceilings total 6 GiB.

Apply `uv run alembic upgrade head` from `backend`. Uploads remain encrypted and quarantined until a scoped worker successfully scans them. Run one job with `uv run python -m ledgerpilot.documents.worker --actor USER_UUID --business BUSINESS_UUID`. This command uses an existing authorized member, not a public impersonation endpoint. Supported extraction formats, manual fallbacks, resource limits and worker recovery are in the [Phase 3 record](docs/phase-3-business-modules.md) and [extraction contract](docs/contracts/document-extraction.md). No scanning or OCR result posts accounting entries automatically.

### Responsive web development and acceptance

The web implementation and evidence are recorded in [Phase 5](docs/phase-5-responsive-frontend.md). Use `http://127.0.0.1:5173` consistently with `FRONTEND_ORIGINS`; Vite proxies `/api` to `127.0.0.1:8000`. Start the API and the approved scoped evidence worker for upload processing. The frontend never needs database credentials or signing keys.

From `frontend`, run `npm run test:ui`, `npm run test:api` and `npm run test:live`. The last command needs PostgreSQL/Mailpit/ClamAV and an unused local port 8000; it creates and removes an isolated synthetic database. On Linux set `LEDGERPILOT_TEST_PYTHON` to the backend virtual environment's Python. Results are written to ignored `tmp/phase5/live-results.json`; CI retains them as an artifact.

For Vercel, configure `VITE_API_ORIGIN` to the approved HTTPS API origin before building; the checked-in SPA rewrite supports deep links. Hosted cookie/CORS behavior still needs the Phase 9 deployment checks. Prefer web/API hostnames under the same approved site; a cross-site arrangement needs explicit SameSite/credentialed-CORS and browser verification. No hosted deployment is performed by these local checks.

### Phase 6 UI acceptance

From `frontend`, run `npm ci`, `npx playwright install chromium`, then `npm run test:phase6`. This builds the production frontend and tests it on a dedicated loopback preview server at port 4176 using isolated synthetic API responses. It does not require the database or provider keys. Browser evidence is written to `tmp/phase6/`; failure traces/screenshots are under `frontend/test-results/`. CI runs the browser gate and uploads evidence. See [the Phase 6 record](docs/phase-6-ui-testing.md) for scope and Phase 10 deferrals.

### Phase 7 real API integration

`npm run integration:check` in frontend verifies the recorded OpenAPI call-site inventory. With local PostgreSQL, Mailpit and ClamAV healthy and port 8000 unused, `npm run test:phase7` runs contracts, UI/transport/build/browser checks and isolated real-service journeys. Set LEDGERPILOT_TEST_PYTHON on Linux. Only VITE_API_ORIGIN belongs in frontend configuration; it must contain an origin without credentials, path, query or fragment. See [the integration record](docs/phase-7-api-integration.md) for environment and hosted-cookie boundaries.

### Phase 8 independent integrated acceptance

With the local PostgreSQL/Mailpit/ClamAV/OCR services healthy, run the full backend pytest suite with the four service flags described in [Phase 8](docs/phase-8-integration-testing.md). From frontend, `npm run test:phase8` runs contract, build, UI/browser and real-service integration checks. `npm run test:browser:live` alone creates a disposable API/database fixture and drives the built frontend in Chromium on port 4178; port 8000 must be free. Install dependencies and Chromium first. After successful checks, run `node scripts/record-phase8-candidate.mjs` from the repository root to identify the tested source candidate. Secrets and raw local fixtures are excluded from the candidate manifest.

### Password, cookie and CSRF transport boundary

Hosted profiles reject non-HTTPS API requests before reading credential bodies, except GET/HEAD health probes, and issue HSTS on HTTPS responses. TLS must terminate at the trusted proxy; keep API port 8000 private and configure Uvicorn FORWARDED_ALLOW_IPS with only the actual proxy peers. Do not trust arbitrary X-Forwarded-Proto headers or set a public wildcard. Validate proxy forwarding during Phase 9/10. The browser transport permits HTTP only for same-origin loopback development. HttpOnly protects cookies from scripts; browser-owner DevTools can still inspect cookies and request payloads. See [the focused security review](docs/password-session-csrf-security.md).
