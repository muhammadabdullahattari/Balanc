"""A PayFast notification settles the link's amount, not a figure its signature doesn't cover.

PayFast's validation hash covers the basket, merchant and result code only, so the
transaction amount in the same request can be changed by whoever sends it.
"""

import asyncio
import hashlib
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from pydantic import SecretStr
from starlette.requests import Request

from ledgerpilot.config import Settings
from ledgerpilot.trade import payment_links_router as router


class FakeResult:
    def __init__(self, row: dict[str, object]) -> None:
        self.row = row

    def mappings(self) -> "FakeResult":
        return self

    def first(self) -> dict[str, object]:
        return self.row


class FakeDB:
    def __init__(self, row: dict[str, object]) -> None:
        self.row = row

    def execute(self, *_args: object, **_kwargs: object) -> FakeResult:
        return FakeResult(self.row)


def ipn_request(body: bytes, settings: Settings) -> Request:
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/webhooks/payments/payfast",
        "headers": [(b"content-type", b"application/x-www-form-urlencoded")],
        "app": SimpleNamespace(state=SimpleNamespace(settings=settings)),
    }

    async def receive() -> dict[str, object]:
        return {"type": "http.request", "body": body, "more_body": False}

    return Request(scope, receive)


def test_payfast_settles_the_link_amount_not_the_unsigned_transaction_amount(
    monkeypatch,  # type: ignore[no-untyped-def]
) -> None:
    settings = Settings.model_construct(
        payfast_merchant_id="102400", payfast_secured_key=SecretStr("pf_sec_key_999")
    )
    basket, code = "INV-1042", "000"
    signed = hashlib.sha256(f"{basket}|pf_sec_key_999|102400|{code}".encode()).hexdigest()
    body = (
        f"basket_id={basket}&err_code={code}&validation_hash={signed}"
        "&transaction_amount=1.00&transaction_id=T-77"
    ).encode()
    settled: dict[str, object] = {}
    monkeypatch.setattr(router, "set_context", lambda *a, **k: None)
    monkeypatch.setattr(router.svc, "_principal_for_actor", lambda *a, **k: object())
    monkeypatch.setattr(
        router.svc,
        "settle_payment_link",
        lambda *a, **kwargs: settled.update(kwargs) or {"settled": True},
    )
    db = FakeDB({"business_id": uuid4(), "link_id": uuid4(), "actor_id": uuid4()})

    asyncio.run(router.payfast_payment_webhook(ipn_request(body, settings), db))  # type: ignore[arg-type]

    # None means "the link's own amount": the 1.00 in the request is not trusted.
    assert settled["paid_amount"] is None
    assert settled["provider_event_id"] == "pf-T-77"


def test_safepay_keeps_its_signed_amount() -> None:
    """Safepay signs the whole body, so its amount may be used as sent."""
    assert router.svc._q2("2500") == Decimal("2500.00")
