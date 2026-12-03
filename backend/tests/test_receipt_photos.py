"""Receipt photos are read for real, and a picture that is not a receipt gets no total."""

import base64
import json
import os

import httpx
import pytest
from test_phase2_integration import client, database_settings, new_business, new_identity  # noqa: F401

from ledgerpilot.ai.adapter import GroqModelAdapter
from ledgerpilot.documents import receipt_reader

REAL = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64


def test_picture_formats_are_recognised() -> None:
    assert receipt_reader.media_type(JPEG) == "image/jpeg"
    assert receipt_reader.media_type(b"\x89PNG\r\n\x1a\n....") == "image/png"
    assert receipt_reader.media_type(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "image/webp"
    heic = b"\x00\x00\x00\x18ftypheic" + b"\x00" * 8
    assert receipt_reader.media_type(heic) is None and receipt_reader.is_image(heic)
    assert not receipt_reader.is_image(b"%PDF-1.7")


def groq_answering(answer: dict[str, object], monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    seen: list[dict] = []

    def send(request, timeout):  # type: ignore[no-untyped-def]
        seen.append(json.loads(request.data))
        body = {
            "model": "vision-test",
            "choices": [{"message": {"content": json.dumps(answer)}}],
            "usage": {"prompt_tokens": 80, "completion_tokens": 40, "total_tokens": 120},
        }
        return 200, {}, json.dumps(body).encode()

    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setattr(
        receipt_reader,
        "GroqModelAdapter",
        lambda settings: GroqModelAdapter(settings, http_sender=send, force_live_in_test=True),
    )
    return seen


async def upload(browser: httpx.AsyncClient, bid: str, name: str) -> httpx.Response:
    return await browser.post(
        f"/api/v1/businesses/{bid}/documents/ingest",
        json={
            "channel": "mobile_capture",
            "filename": name,
            "raw_text": "",
            "content_base64": base64.b64encode(JPEG).decode(),
            "create_draft": True,
        },
    )


async def captured(browser: httpx.AsyncClient, bid: str) -> list[dict]:
    reply = await browser.get(f"/api/v1/businesses/{bid}/documents/fingerprints")
    assert reply.status_code == 200, reply.text
    return list(reply.json()["items"])


@REAL
async def test_a_photo_name_is_never_read_as_a_total(
    client: httpx.AsyncClient,  # noqa: F811
) -> None:
    await new_identity(client)
    bid = await new_business(client)
    # No AI key in tests: the photo can't be read, so nothing is guessed or saved.
    reply = await upload(client, bid, "WhatsApp Image 2026-05-15 at 8.39.15 PM.jpeg")
    assert reply.status_code == 201, reply.text
    body = reply.json()
    assert body["status"] == "needs_details" and body["extraction"] is None
    assert body["message"]
    assert await captured(client, bid) == []


@REAL
async def test_a_picture_that_is_not_a_receipt_is_refused(
    client: httpx.AsyncClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await new_identity(client)
    bid = await new_business(client)
    groq_answering(
        {"is_receipt": False, "reason": "This is a photo of a house.", "text": "12.50"},
        monkeypatch,
    )
    body = (await upload(client, bid, "domicile.jpeg")).json()
    assert body["status"] == "not_a_receipt" and body["extraction"] is None
    assert body["message"].startswith("This is a photo of a house.")
    assert await captured(client, bid) == []


@REAL
async def test_a_receipt_photo_is_read_into_a_draft(
    client: httpx.AsyncClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await new_identity(client)
    bid = await new_business(client)
    seen = groq_answering(
        {
            "is_receipt": True,
            "reason": "A till receipt from a cafe.",
            "text": "Cafe Clifton\n2026-11-20\nLatte 4.50\nTax 0.50\nTotal 48.50 USD",
        },
        monkeypatch,
    )
    body = (await upload(client, bid, "IMG_0042.jpg")).json()
    assert body["status"] == "extracted", body
    assert body["extraction"]["total_amount"] == "48.50"
    assert body["extraction"]["vendor_name"] == "Cafe Clifton"
    content = seen[0]["messages"][1]["content"]
    assert content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert len(await captured(client, bid)) == 1


@REAL
async def test_a_phone_sized_photo_is_accepted_for_reading(
    client: httpx.AsyncClient,  # noqa: F811
) -> None:
    """A shrunk phone photo is a few hundred KB; base64 makes it a third larger."""
    await new_identity(client)
    bid = await new_business(client)
    photo = b"\xff\xd8\xff\xe0" + b"\x00" * (600 * 1024)
    reply = await client.post(
        f"/api/v1/businesses/{bid}/documents/ingest",
        json={
            "channel": "mobile_capture",
            "filename": "IMG_2041.jpg",
            "raw_text": "",
            "content_base64": base64.b64encode(photo).decode(),
            "create_draft": True,
        },
    )
    # Not refused for size: without an AI key it reaches the reader and asks for details.
    assert reply.status_code == 201, reply.text
    assert reply.json()["status"] == "needs_details"
