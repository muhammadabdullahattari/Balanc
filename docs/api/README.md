# API guide

The full contract is `docs/contracts/openapi.json`. A local API also serves it
interactively at `/docs`.

## Two surfaces

| | App API | Developer API |
|---|---|---|
| Prefix | `/api/v1` | `/public/v1` |
| Used by | the LedgerPilot web app | your integrations |
| Auth | session cookie plus `X-CSRF-Token` header on writes | `Authorization: Bearer lp_pat_...` |
| Scope | the signed-in member's role in the selected business | the token's business and scopes |

The App API is not a stable integration surface; build on `/public/v1`.

## Developer API

Business owners create tokens in the app on the connected feeds and developer
access page. The token is shown once. Each token has scopes and a per-minute rate limit (default 120).

| Endpoint | Scope |
|---|---|
| `GET /public/v1/openapi.json` | none |
| `GET /public/v1/accounts` | `read:accounts` |
| `GET /public/v1/journals` | `read:journals` |
| `GET /public/v1/reports/profit-loss` | `read:reports` |
| `GET /public/v1/reports/balance-sheet` | `read:reports` |
| `POST /public/v1/drafts` | `write:drafts` (creates a draft for a person to review; it does not post) |

```
curl -H "Authorization: Bearer lp_pat_..." https://<api-host>/public/v1/accounts
```

Revoked, expired or out-of-scope tokens get `401` or `403`; going over the rate
limit gets `429`.

## Errors

Every error uses the same body:

```json
{"error": {"code": "ERR_VALIDATION", "message": "...", "fields": [...]}, "request_id": "..."}
```

Branch on `code`, not on `message`. Quote `request_id` when asking for support.

## Writes and retries

App API writes take an idempotency key. Sending the same key again returns the
first result; reusing a key for a different request returns `409
ERR_IDEMPOTENCY_CONFLICT`. Retry network failures with the same key.

## Webhooks

See [webhooks.md](webhooks.md) for event delivery, signatures and retries.

## Health

`GET /health/live` (process up, build version) and `GET /health/ready` (database
and schema ready) need no authentication.
