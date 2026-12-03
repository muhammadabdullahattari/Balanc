# Zero-Downtime Railway PostgreSQL Password Rotation Runbook

Use this runbook whenever any PostgreSQL role password (`postgres`, `ledgerpilot_app`, or `ledgerpilot_migrator`) is rotated on Railway (`Postgres-1I3L`).

## Security Rules
- **Never** paste credentials into chat, git commits, screenshots, or shell history that gets shared.
- Generate 32-byte URL-safe random passwords locally (alphanumeric + `-` / `_` only, avoiding URL-reserved characters `@`, `:`, `/`, `?`, `#`):

```powershell
python -c "import secrets; print('APP:', secrets.token_urlsafe(28)); print('MIG:', secrets.token_urlsafe(28)); print('PG :', secrets.token_urlsafe(28))"
```

---

## Step 1 — Rotate `ledgerpilot_migrator` (Zero Downtime)
`ledgerpilot_migrator` is only used during manual `alembic upgrade head` runs, so rotating it has zero live traffic impact.

1. Connect to `Postgres-1I3L` as `postgres` (via Railway Data tab or `psql` using `DATABASE_PUBLIC_URL`):
   ```sql
   ALTER ROLE ledgerpilot_migrator WITH PASSWORD '<NEW_MIGRATOR_PASSWORD>';
   ```
2. Update your local migration command environment variable only when running migrations:
   ```powershell
   $env:MIGRATION_DATABASE_URL = "postgresql+psycopg://ledgerpilot_migrator:<NEW_MIGRATOR_PASSWORD>@<RAILWAY_PUBLIC_HOST>:<PORT>/ledgerpilot"
   cd d:\Balanc-ledger\backend
   uv run alembic current
   ```
3. Verify `alembic current` prints the current head (`0062` or latest).

---

## Step 2 — Rotate `ledgerpilot_app` (Fast Cutover, <30s Rolling Deploy)
Both **`Balanc`** (API) and **`balanc-worker`** use `DATABASE_URL` with role `ledgerpilot_app`.

1. Open **Railway → Project `balance` → `production`** and prepare the new `DATABASE_URL` string:
   ```text
   postgresql+psycopg://ledgerpilot_app:<NEW_APP_PASSWORD>@postgres-1i3l.railway.internal:5432/ledgerpilot
   ```
2. Run the SQL password update on `Postgres-1I3L`:
   ```sql
   ALTER ROLE ledgerpilot_app WITH PASSWORD '<NEW_APP_PASSWORD>';
   ```
3. Immediately update **`DATABASE_URL`** on **both** Railway services:
   - Service **`Balanc`** → Variables → `DATABASE_URL` → Save & Deploy
   - Service **`balanc-worker`** → Variables → `DATABASE_URL` → Save & Deploy
4. Verify live readiness and worker heartbeat:
   ```powershell
   Invoke-RestMethod https://balanc-production.up.railway.app/health/live
   (Invoke-WebRequest https://balanc-production.up.railway.app/health/ready -UseBasicParsing).StatusCode
   ```
   Confirm `/health/ready` returns `200` and `balanc-worker` Deploy Logs show clean job/scheduler polls with zero `28P01` errors.

---

## Step 3 — Rotate `postgres` Superuser Password
1. In Railway **`Postgres-1I3L`** → Variables, rotate `POSTGRES_PASSWORD` (or update via SQL if self-managed):
   ```sql
   ALTER ROLE postgres WITH PASSWORD '<NEW_POSTGRES_PASSWORD>';
   ```
2. Confirm **`Balanc`** and **`balanc-worker`** do **NOT** reference `postgres` anywhere (only `ledgerpilot_app`).

---

## Step 4 — Verification Checklist
- [ ] Attempting to connect with any old password fails with PostgreSQL SQLSTATE `28P01` (`password authentication failed`).
- [ ] `https://balanc-production.up.railway.app/health/ready` returns `200`.
- [ ] `balanc-worker` logs show zero DB authentication failures.
- [ ] `uv run alembic current` succeeds with the new `ledgerpilot_migrator` password.
- [ ] Local `.env` (if used) has no stale Railway secrets.
