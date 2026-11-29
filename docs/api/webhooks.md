# Outbound webhooks

LedgerPilot sends each event as a JSON `POST` to the HTTPS address you register,
with this header:

```
X-LedgerPilot-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256>
```

`v1` is the HMAC-SHA256 of `<t>.<raw request body>`, keyed with the endpoint's
signing secret (shown once, when the endpoint is created).

To accept a delivery:

1. Split the header on `,` and read `t` and `v1`.
2. Compute the HMAC over the timestamp, a full stop, and the body bytes exactly as
   received, and compare it with `v1` in constant time.
3. Reject the delivery if `t` is more than five minutes from your clock. This stops
   a captured delivery from being replayed later.
4. Use the event's `id` to ignore a delivery you have already processed; retries
   carry the same `id` with a new timestamp and signature.

```python
import hashlib, hmac, time

def verify(secret: str, header: str, body: bytes, tolerance: int = 300) -> bool:
    parts = dict(item.split("=", 1) for item in header.split(","))
    stamp, received = int(parts["t"]), parts["v1"]
    expected = hmac.new(secret.encode(), f"{stamp}.".encode() + body, hashlib.sha256)
    return abs(time.time() - stamp) <= tolerance and hmac.compare_digest(
        received, expected.hexdigest()
    )
```

## Retries

Answer with any 2xx status within five seconds. Otherwise the delivery is retried
with growing waits (30 seconds, then doubling), up to six attempts in total, and is
then marked failed. Redirects are not followed, and only public HTTPS addresses on
port 443 are accepted.

# Inbound email webhook

The mail relay posts each received supplier email to `/api/v1/webhooks/inbound-email`
as JSON, signed the same way with `INBOUND_EMAIL_WEBHOOK_SECRET`:

```
X-Inbound-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of "<t>.<raw body>">
```

Requests older than five minutes, unsigned, or signed over the body alone are
refused. The body must include `to` (the `bills+<id>@` inbox address, which alone
selects the business), `message_id` (used to recognise repeated deliveries) and
`spf_dkim_passed: true` for the email to be processed rather than quarantined.
