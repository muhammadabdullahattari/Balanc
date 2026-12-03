"""A WhatsApp picture that cannot be downloaded is never stored as made-up evidence."""

import os
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import text
from test_phase2_integration import client, database_settings, new_business, new_identity  # noqa: F401

from ledgerpilot.database import set_context
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.workspace import whatsapp_two_way as wa

REAL = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)


@REAL
async def test_an_undownloadable_picture_asks_for_a_resend_and_stores_nothing(
    client: httpx.AsyncClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await new_identity(client)
    bid = UUID(await new_business(client))
    user = UUID((await client.get("/api/v1/auth/me")).json()["id"])

    def unavailable(*_args: object, **_kwargs: object) -> tuple[bytes, str, str]:
        raise DomainError("ERR_PROVIDER", "Media download failed.", 502)

    monkeypatch.setattr(wa, "_download_meta_media", unavailable)
    app = client._transport.app  # type: ignore[attr-defined]
    with app.state.sessions.begin() as db:
        set_context(db, user, bid)
        reply = wa.process_inbound_message(
            db,
            app.state.settings,
            business_id=bid,
            user_id=user,
            locale="en",
            provider_message_id=f"wamid.test.{uuid4().hex[:12]}",
            from_phone="923001234567",
            to_phone="sandbox-wa",
            message_type="image",
            media_id="media-123456789",
        )
        evidence = db.execute(
            text("SELECT count(*) FROM app.evidence WHERE business_id = :b"), {"b": bid}
        ).scalar_one()
        drafts = db.execute(
            text("SELECT count(*) FROM app.source_drafts WHERE business_id = :b"), {"b": bid}
        ).scalar_one()

    assert evidence == 0 and drafts == 0
    assert reply["status"] == "media_unavailable"
    assert "send" in reply["reply_text"].lower()


def test_business_today_follows_the_business_timezone(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import UTC, date, datetime
    from types import SimpleNamespace

    from ledgerpilot.tenancy import service as tenancy

    monkeypatch.setattr(tenancy, "now", lambda: datetime(2027, 1, 15, 2, 0, tzinfo=UTC))
    assert tenancy.business_today(SimpleNamespace(timezone="America/New_York")) == date(2027, 1, 14)
    assert tenancy.business_today(SimpleNamespace(timezone="Asia/Karachi")) == date(2027, 1, 15)


@REAL
async def test_a_whatsapp_receipt_is_dated_in_the_business_timezone(
    client: httpx.AsyncClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime

    from ledgerpilot.tenancy import service as tenancy

    await new_identity(client)
    bid = UUID(await new_business(client))  # America/New_York
    user = UUID((await client.get("/api/v1/auth/me")).json()["id"])
    # 02:00 UTC on 15 January is still 14 January in New York.
    monkeypatch.setattr(tenancy, "now", lambda: datetime(2027, 1, 15, 2, 0, tzinfo=UTC))
    app = client._transport.app  # type: ignore[attr-defined]
    with app.state.sessions.begin() as db:
        set_context(db, user, bid)
        wa.process_inbound_message(
            db,
            app.state.settings,
            business_id=bid,
            user_id=user,
            locale="en",
            provider_message_id=f"wamid.test.{uuid4().hex[:12]}",
            from_phone="923001234567",
            to_phone="sandbox-wa",
            message_type="document",
            body_text="Office supplies - 1200",
            media_bytes=b"%PDF-1.4\n%%EOF\n",
            media_filename="receipt.pdf",
        )
        dated = db.execute(
            text(
                "SELECT payload->>'accounting_date' FROM app.source_drafts WHERE business_id = :b"
            ),
            {"b": bid},
        ).scalar_one()
    assert dated == "2027-01-14"
