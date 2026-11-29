# Monitoring and alerting

## Signals the API exposes

- `GET /health/live`: the process is up, plus the running build version.
- `GET /health/ready`: database reachable and schema at least this build's migration.
  Use this for uptime and load balancer checks.
- `GET /metrics`: Prometheus text format. Requires `Authorization: Bearer
  <METRICS_TOKEN>` when a token is set; hosted without a token it answers 404.
  Includes database pool use, job queue depth and oldest job age, worker heartbeat,
  dead-lettered jobs, admission rejections, Redis health and event loop lag.
- Logs on stdout, collected by Railway.

## Alert rules

`deploy/prometheus/alerts.yml` defines these rules. CI checks them with `promtool`,
including the unit tests in `alerts_test.yml`.

| Alert | Fires when |
|---|---|
| DatabasePoolNearExhaustion | more than 80% of pool connections in use |
| JobQueueDepthHigh, JobQueueBacklogGrowth | over 500 queued jobs, or the oldest is older than 5 minutes |
| JobOldestAgeHigh | the oldest queued job is older than 5 minutes |
| WorkerDown | no worker heartbeat for 3 minutes |
| DeadLetterGrowth, WorkerCrashLoop | more than 5 jobs dead-lettered in 5 minutes |
| AdmissionRejectionSpike | more than 10 requests per second turned away |
| WorkspaceLockContentionSpike | p95 lock hold above 5 ms |
| RedisDown | Redis unreachable or erroring |
| EventLoopLagHigh | p95 event loop lag above 100 ms |

## Without a Prometheus server

The rules fire only where a Prometheus server scrapes the API. Without one, set up
at least:

1. An external uptime check on `https://<api-host>/health/ready` every minute,
   alerting after 3 failures.
2. Railway notifications for failed deploys and crashes of the API and worker.
3. Vercel notifications for failed deployments.

To turn the rules on, run Prometheus (or a hosted equivalent) with a scrape job for
`https://<api-host>/metrics` using the bearer token, load `alerts.yml`, and route
Alertmanager to the on-call channel. The rules' `runbook_url` values point to an
internal host that does not exist; replace them with links to these runbooks then.

## First checks in an incident

1. `/health/live` version: is the expected build running?
2. `/health/ready`: `not_ready` means the database is unreachable or behind this build.
3. Railway logs for the API and the worker.
4. Recent releases (Actions → Release API). Roll back per
   [deploy-and-rollback.md](deploy-and-rollback.md) if a release caused it.
