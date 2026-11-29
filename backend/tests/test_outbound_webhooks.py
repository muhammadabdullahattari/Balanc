"""Outbound webhooks are signed with a timestamp, retried with backoff, then marked failed."""

import hashlib
import hmac
import os
import time
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from test_phase2_integration import accountant_context, client, database_settings  # noqa: F401

from ledgerpilot.jobs import handlers
from ledgerpilot.local_setup import FileSettings
from ledgerpilot.public_api import router as webhooks
from ledgerpilot.shared import outbound

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)


async def test_signed_retried_and_finally_failed(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with accountant_context(client, database_settings) as (bid, accountant):
        base = f"/api/v1/businesses/{bid}/developer/webhooks"
        made = await client.post(
            base, json={"target_url": "https://hooks.example.com/in", "events": ["draft.created"]}
        )
        assert made.status_code == 201, made.text
        secret, endpoint = made.json()["signing_secret"], made.json()["id"]
        first = await client.post(f"{base}/{endpoint}/test")
        assert first.status_code == 201, first.text
        assert first.json()["signature_header"].startswith("t=")

        hosted = database_settings.model_copy(update={"app_env": "production"})
        sent: list[dict[str, Any]] = []
        replies = iter([OSError("down"), outbound.Reply(204, b"")])

        def send(method: str, url: str, **kwargs: Any) -> outbound.Reply:
            sent.append(kwargs)
            reply = next(replies)
            if isinstance(reply, Exception):
                raise reply
            return reply

        monkeypatch.setattr(outbound, "send", send)
        app = accountant._transport.app
        owner = (await client.get("/api/v1/auth/me")).json()["id"]
        delivery = UUID(first.json()["delivery_id"])

        def attempt() -> dict[str, Any]:
            with app.state.sessions.begin() as db:
                db.execute(
                    text(
                        "SELECT set_config('app.user_id', :u, true), "
                        "set_config('app.business_id', :b, true)"
                    ),
                    {"u": owner, "b": bid},
                )
                return webhooks.attempt_webhook_delivery(db, hosted, delivery)

        assert attempt()["status"] == "queued_retry"
        done = attempt()
        assert done["status"] == "delivered" and done["attempts"] == 3

        # The receiver can check both the signature and how old it is.
        header = sent[-1]["headers"]["X-LedgerPilot-Signature"]
        stamp, mac = (part.split("=", 1)[1] for part in header.split(","))
        expected = hmac.new(
            secret.encode(), f"{stamp}.".encode() + sent[-1]["body"], hashlib.sha256
        ).hexdigest()
        assert hmac.compare_digest(mac, expected)
        assert abs(time.time() - int(stamp)) < 60

        # The retry job keeps failing until the attempt limit, then records a failure,
        # and a final delivery is never sent again.
        calls: list[str] = []

        def down(method: str, url: str, **kwargs: Any) -> outbound.Reply:
            calls.append(url)
            return outbound.Reply(503, b"")

        monkeypatch.setattr(handlers, "get_settings", lambda: hosted)
        second = await client.post(f"{base}/{endpoint}/test")  # attempt 1, simulated here
        monkeypatch.setattr(outbound, "send", down)
        retry = UUID(second.json()["delivery_id"])
        outcomes = []
        for _ in range(webhooks.WEBHOOK_MAX_ATTEMPTS):
            with app.state.sessions.begin() as db:
                db.execute(
                    text(
                        "SELECT set_config('app.user_id', :u, true), "
                        "set_config('app.business_id', :b, true)"
                    ),
                    {"u": owner, "b": bid},
                )
                try:
                    outcomes.append(
                        handlers.handle_webhook_delivery(
                            db, UUID(bid), UUID(owner), {"delivery_id": str(retry)}
                        )["status"]
                    )
                except RuntimeError:
                    outcomes.append("retry")
        limit = webhooks.WEBHOOK_MAX_ATTEMPTS - 1  # attempts left after the first
        assert outcomes == ["retry"] * (limit - 1) + ["failed", "failed"]
        assert len(calls) == limit
