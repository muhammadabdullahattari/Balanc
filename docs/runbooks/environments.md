# Environments

| | Local (dev) | Staging | Production |
|---|---|---|---|
| `APP_ENV` | `local` | `staging` | `production` |
| Web | Vite on `127.0.0.1:5173` | Vercel preview or staging project | Vercel production |
| API | `uvicorn --reload` on 8000 | Railway, staging environment | Railway, production environment |
| Worker | `docker-compose.worker.yml` | Railway worker service | Railway worker service |
| Database | compose `postgres` (separate runtime and migration roles) | Railway PostgreSQL | Railway PostgreSQL |
| Email | Mailpit (`docker-compose.auth.yml`) | provider sandbox | provider (Brevo, Resend or SendGrid) |
| Stripe | test keys | test keys | live keys |
| Data | synthetic only | synthetic only | customer books |

## Rules

- Settings come from environment variables (and the ignored root `.env` locally).
  `.env.example` lists them. Never copy a value between environments, and never put
  a production credential in staging or local files.
- Hosted environments (`staging`, `production`) refuse to start without
  `MFA_ENCRYPTION_KEY`, `EVIDENCE_ENCRYPTION_KEY` and `EXPORT_SIGNING_PRIVATE_KEY`,
  require HTTPS, and block features not yet verified for hosted use.
- The running API uses the runtime role in `DATABASE_URL`; only migrations use
  `MIGRATION_DATABASE_URL`. To move a deployment that uses one identity for both,
  follow [move-to-restricted-database-roles.md](move-to-restricted-database-roles.md).
- Keep `FRONTEND_ORIGINS` (API) and `VITE_API_ORIGIN` (web build) matched per
  environment.
- `METRICS_TOKEN` protects `/metrics`; hosted without it, the endpoint answers 404.

## GitHub settings for releases

Create `staging` and `production` environments with:

- secrets `API_URL` and `MIGRATION_DATABASE_URL`;
- variables `APP_DB_USER` and `MIGRATION_DB_USER`;
- on `production`: required reviewers, and deployment branches limited to `main`.

The web deploy job uses repository secrets `VERCEL_TOKEN`, `VERCEL_ORG_ID` and
`VERCEL_PROJECT_ID`.

## Railway Worker, Async Email Outbox & Post-Cutover Lock-Down

Deploy a second Railway service (`balanc-worker`) in the same project from `/backend`
using the existing `backend/Dockerfile`:

- **Custom Start Command:**
  `/app/.venv/bin/python -m ledgerpilot.jobs.worker --with-scheduler --concurrency 4 --poll-interval 0.5`
- **Healthcheck:** Disabled (the worker does not serve HTTP; monitor `app.worker_heartbeats`
  and `ledgerpilot_worker_last_heartbeat_seconds` on `/metrics`).
- **Required Shared Variables (API + Worker):**
  - `DATABASE_URL` using restricted role `ledgerpilot_app` (`NOBYPASSRLS`)
  - `APP_DB_USER=ledgerpilot_app`, `AUTO_MIGRATE=0`, `REQUIRE_RESTRICTED_DB_ROLE=1`
  - `MFA_ENCRYPTION_KEY`, `EVIDENCE_ENCRYPTION_KEY`, `EXPORT_SIGNING_PRIVATE_KEY`
  - `EVIDENCE_STORAGE_BACKEND=s3`, `S3_ENDPOINT_URL`, `S3_BUCKET`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`
  - `CLAMAV_HOST=clamav.railway.internal`, `CLAMAV_PORT=3310` (private Railway ClamAV service)
  - `AUTH_DELIVERY_ENABLED=1`, `EMAIL_ASYNC_OUTBOX=1`
  - `RESEND_API_KEY`, `RESEND_FROM="LedgerPilot <no-reply@mail.<yourdomain>>"` (verified SPF/DKIM/DMARC)
  - `BREVO_API_KEY`, `BREVO_FROM="no-reply@mail.<yourdomain>"` (failover)
  - `EMAIL_WEBHOOK_SECRET` (for `POST /api/v1/webhooks/email-events` bounce/complaint suppression)
  - `INBOUND_EMAIL_WEBHOOK_SECRET`, `INBOUND_EMAIL_DOMAIN=in.<yourdomain>`
- **Connection Budget:** `API_REPLICAS=1`, `DB_POOL_SIZE=5`, `DB_MAX_OVERFLOW=5`,
  `RATE_DB_POOL_SIZE=2`, `WORKER_REPLICAS=1`, `WORKER_POOL_SIZE=4`, `ADMIN_DB_HEADROOM=10`
  (26 total connections, well below Railway Postgres `max_connections=100`).
