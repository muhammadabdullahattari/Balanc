# Background job worker

The API queues work it should not do inside a request (outbound webhook deliveries,
email, QuickBooks imports, report builds, document disposal) in `app.background_jobs`.
A separate worker process claims and runs those jobs. **Without a running worker,
queued jobs wait forever**: webhooks are never delivered and imports never finish.

## What runs

- Entry point: `python -m ledgerpilot.jobs.worker` (in the API image:
  `/app/.venv/bin/python -m ledgerpilot.jobs.worker`).
- Options: `--queues` (default `default,webhook,email,quickbooks,reports,disposal`),
  `--concurrency` (default 4), `--poll-interval` seconds (default 1.0).
- It uses the same settings as the API and connects with the **runtime** role.
  Claiming goes through `app.claim_background_job`, which works without a business
  selected.
- On SIGTERM it stops claiming, lets running jobs finish, and exits 0. Give it at
  least 45 seconds to stop.
- It serves no HTTP, so the image's `/health/ready` health check must be turned off
  for it.

## Locally

```
docker compose -f docker-compose.yml -f docker-compose.worker.yml up -d --build worker
docker compose -f docker-compose.yml -f docker-compose.worker.yml logs -f worker
```

The database must be migrated first (`cd backend && uv run alembic upgrade head`).
A healthy start logs `Worker <id> started on queues=[...]`.

## On Railway

Create a second service in the same project from the same repository and root
(`backend`), so it builds the same image as the API:

1. **Start command:** `/app/.venv/bin/python -m ledgerpilot.jobs.worker`
2. **Health check path:** none (leave empty). **Public networking:** off.
3. **Variables:** reference the API service's variables (the same `DATABASE_URL`
   with the runtime role, encryption keys, provider keys, `APP_ENV`). The worker does
   not need `MIGRATION_DATABASE_URL`; migrations run in the release workflow.
4. **Restart policy:** on failure.
5. **Replicas:** one is enough to start; claiming uses row locks, so more replicas
   can be added safely.
6. Deploy, then confirm the log line above and that `app.background_jobs` rows move
   from `queued` to `succeeded`.

## Watching it

- Queue depth: `/metrics` (protected by the metrics token) exports
  `ledgerpilot_job_queue_depth` per queue, and `deploy/prometheus/alerts.yml` alerts
  above 500. A depth that only grows means the worker is down or stuck.
- Failed jobs keep their error and can be replayed by an owner from the API.

## Scheduled automations are not deployed

`ledgerpilot.jobs.scheduler` leases due schedule rows and records them as
`completed` **without running the automation** (amortization, accruals, flux,
document chasing). Do not deploy it until each kind dispatches its real handler and
records the handler's outcome. Until then those automations run only when started
from the app.
