"""Portal sync saves only what a person entered or the portal actually returned."""

import json
import os
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from test_phase2_integration import accountant_context, client, database_settings  # noqa: F401

from ledgerpilot.local_setup import FileSettings
from ledgerpilot.shared import outbound

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)


async def test_portal_sync_never_invents_an_invoice(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base = f"/api/v1/businesses/{bid}/p3/supplier-portals"
        defaults_only = await api.post(base, json={"vendor_name": "Utility"})
        assert defaults_only.status_code == 422  # no built-in URL, user or password
        made = await api.post(
            base,
            json={
                "vendor_name": "Utility",
                "portal_kind": "utility_portal",
                "portal_url": "https://portal.utility.example/api/latest",
                "login_username": "viewer",
                "password": "viewer-password",
                "totp_enabled": False,
            },
        )
        assert made.status_code == 200, made.text
        sync = f"{base}/{made.json()['id']}/sync"
        answers: list[Any] = [
            OSError("unreachable"),
            outbound.Reply(200, b"<html>login page</html>"),
            outbound.Reply(200, json.dumps({"invoice_number": "U-1"}).encode()),
            outbound.Reply(
                200,
                json.dumps(
                    {"invoice_number": "U-2", "total_amount": "120.50", "tax_amount": "10.50"}
                ).encode(),
            ),
        ]

        def send(method: str, url: str, **kwargs: Any) -> outbound.Reply:
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        monkeypatch.setattr(outbound, "send", send)
        for _ in range(3):
            refused = await api.post(sync, json={})
            assert refused.status_code == 502, refused.text
            assert "Nothing was saved" in refused.json()["error"]["message"]

        app = api._transport.app
        user = (await api.get("/api/v1/auth/me")).json()["id"]
        with app.state.sessions.begin() as db:
            db.execute(
                text(
                    "SELECT set_config('app.user_id', :u, true), "
                    "set_config('app.business_id', :b, true)"
                ),
                {"u": user, "b": bid},
            )
            assert db.scalar(text("SELECT count(*) FROM app.supplier_portal_ingestions")) == 0

        fetched = await api.post(sync, json={})
        assert fetched.status_code == 200, fetched.text
        assert fetched.json()["total_amount"] == "120.50"
        assert fetched.json()["provenance"]["portal_answered"] is True

        typed = await api.post(sync, json={"invoice_number": "U-3", "total_amount": "80.00"})
        assert typed.status_code == 200, typed.text
        assert typed.json()["provenance"]["adapter_source"] == "entered_by_user"
        assert typed.json()["provenance"]["portal_answered"] is False
