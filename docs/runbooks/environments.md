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
