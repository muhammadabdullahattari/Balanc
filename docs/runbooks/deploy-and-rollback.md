# Deploy and roll back

LedgerPilot runs as three pieces:

| Piece | Where | Built from | Deployed by |
|---|---|---|---|
| Web app | Vercel | `frontend` | CI job "Deploy Frontend to Vercel" on push to `main`, after all checks pass |
| API | Railway service | `backend/Dockerfile` | Railway's GitHub integration on push to `main` |
| Job worker | Railway service (to be created) | same image | same; see [jobs-worker.md](jobs-worker.md) |

## Release order

1. Merge to `main` only after the "CI and Deployment Gate" checks pass.
2. Railway builds the API image from that commit. Vercel deploys the web app.
3. Run the **Release API** workflow (Actions → Release API → Run workflow) for
   `staging`, then `production`. For each environment it:
   - fails if `API_URL`, `MIGRATION_DATABASE_URL` (secrets) or `APP_DB_USER`,
     `MIGRATION_DB_USER` (variables) are missing in that GitHub environment;
   - runs `alembic upgrade head` as the migration role;
   - waits up to 15 minutes until `/health/live` reports this commit's short SHA;
   - requires `/health/ready` to return 200 (database reachable, schema at or past
     the migration this build ships with).

   Production runs only after staging succeeds for the same commit, and waits for a
   reviewer if the `production` environment has required reviewers (GitHub →
   Settings → Environments).

On Railway the API also migrates at start-up unless `AUTO_MIGRATE=0`. Set
`AUTO_MIGRATE=0` once the release workflow is configured (and always after the move
to restricted roles, since the runtime role cannot change the schema), so that
only the migration role changes the schema.

Migrations run **before** the new build serves traffic, so every migration must
keep working with the previous build: add columns and tables first; remove or
rename only in a later release once nothing reads the old shape. The previous
build stays ready while the database is ahead of it.

## Confirming what is live

```
curl -s https://<api-host>/health/live
curl -s https://<api-host>/health/ready
```

`/health/live` returns `{"status": "ok", "version": "<short sha>"}`. The version is
`RAILWAY_GIT_COMMIT_SHA` (or `GIT_COMMIT_SHA`) cut to 12 characters, or `unknown`
when neither is set.

## Rolling back

Roll back the code, not the database. A failed release leaves the database
migrated, and the previous build accepts the newer schema (see above).

- **API (Railway):** Project → API service → Deployments → last good deployment →
  **Redeploy**. Confirm `/health/live` shows that deployment's commit and
  `/health/ready` is 200. Do the same for the worker service.
- **Web (Vercel):** Project → Deployments → last good production deployment →
  **Promote to Production** (instant; no rebuild).
- **Database:** only if a migration itself damaged data. Restore from backup into
  a new database as described in [backup-and-restore.md](backup-and-restore.md),
  verify it, then point the services at it. Never run `alembic downgrade` on
  production data without a verified backup taken just before.

After any rollback, write an incident note with the bad commit and the failing
step (the workflow log names it), then revert or fix the commit on `main` so the
next push does not redeploy it.

## Tagged images

Pushing a tag `v*` runs "Publish API container", which publishes the exact image CI
tested to `ghcr.io/<owner>/<repo>/api`, tagged with the tag and commit SHA. Railway
does not use this image today; it is kept for audit and for other hosts.
