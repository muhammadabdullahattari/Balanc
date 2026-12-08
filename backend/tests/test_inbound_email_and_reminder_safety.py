"""Inbound email authentication and reminder delivery rules."""

import hashlib
import hmac
import io
import json
import time
import urllib.error
import urllib.request
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import SecretStr

from ledgerpilot.config import Settings
from ledgerpilot.connectors import router as connectors
from ledgerpilot.identity.dependencies import db_session
from ledgerpilot.shared import outbound as outbound_http
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.workspace import p3_automation as p3

SECRET = "inbound-test-secret-value"
BUSINESS = UUID("1a2b3c4d-1111-4222-8333-444455556666")
OTHER = UUID("9f8e7d6c-1111-4222-8333-444455556666")
INBOX = "bills+acme-1a2b3c4d@in.ledgerpilot.app"
PLATFORM_ENV = {
    "WHATSAPP_ACCESS_TOKEN": "platform-wa-token",
    "WHATSAPP_PHONE_NUMBER_ID": "1000000001",
    "WHATSAPP_DEFAULT_RECIPIENT": "+15550100001",
    "SLACK_WEBHOOK_URL": "https://hooks.slack.com/services/platform",
    "SLACK_BOT_TOKEN": "platform-bot-token",
    "SLACK_DEFAULT_CHANNEL": "#platform",
}


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("RAILWAY_PROJECT_ID", "RAILWAY_ENVIRONMENT", "RAILWAY_SERVICE_ID"):
        monkeypatch.delenv(name, raising=False)
    for name in PLATFORM_ENV:
        monkeypatch.delenv(name, raising=False)


def settings(app_env: str = "test", **changes: Any) -> Settings:
    # Blank the messaging fields so a developer's .env cannot change the outcome.
    blank = {
        "whatsapp_access_token": None,
        "whatsapp_phone_number_id": "",
        "whatsapp_default_recipient": "",
        "slack_webhook_url": None,
        "slack_bot_token": None,
        "slack_default_channel": "",
        "unverified_operations": frozenset(),
        "inbound_email_webhook_secret": SecretStr(SECRET),
        "inbound_email_domain": "in.ledgerpilot.app",
    }
    present = {key: value for key, value in blank.items() if key in Settings.model_fields}
    return Settings(app_env="test").model_copy(update={**present, "app_env": app_env, **changes})


# --- Inbound email ---------------------------------------------------------


def webhook(configured: Settings, db: MagicMock) -> TestClient:
    app = FastAPI()
    app.state.settings = configured
    app.include_router(connectors.router)
    app.dependency_overrides[db_session] = lambda: db

    @app.exception_handler(DomainError)
    async def domain_error(request: Request, error: DomainError) -> JSONResponse:
        return JSONResponse({"error": {"code": error.code}}, error.status)

    return TestClient(app, raise_server_exceptions=False)


def send(api: TestClient, payload: dict[str, Any], key: str | None = SECRET, age: int = 0) -> Any:
    raw = json.dumps(payload).encode()
    headers = {}
    if key is not None:
        stamp = int(time.time()) - age
        mac = hmac.new(key.encode(), f"{stamp}.".encode() + raw, hashlib.sha256).hexdigest()
        headers["x-inbound-signature"] = f"t={stamp},v1={mac}"
    return api.post("/webhooks/inbound-email", content=raw, headers=headers)


def test_stale_or_untimed_signatures_are_rejected() -> None:
    db = MagicMock()
    api = webhook(settings(), db)
    assert send(api, {"to": INBOX, "message_id": "m"}, age=301).status_code == 401
    raw = json.dumps({"to": INBOX, "message_id": "m"}).encode()
    body_only = hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()
    untimed = api.post(
        "/webhooks/inbound-email", content=raw, headers={"x-inbound-signature": body_only}
    )
    assert untimed.status_code == 401
    assert db.mock_calls == []


def test_an_email_without_a_message_id_is_refused() -> None:
    db = MagicMock()
    db.scalar.return_value = BUSINESS
    assert send(webhook(settings(), db), {"to": INBOX}).status_code == 422
    db.execute.assert_not_called()


@pytest.mark.parametrize("secret", [None, SecretStr(""), SecretStr("   ")])
def test_without_a_configured_secret_nothing_is_accepted(secret: SecretStr | None) -> None:
    db = MagicMock()
    api = webhook(settings(inbound_email_webhook_secret=secret), db)
    for key in (None, "", "anything"):
        response = send(api, {"business_id": str(BUSINESS), "to": INBOX}, key)
        assert response.status_code == 401, response.text
    assert db.mock_calls == []


@pytest.mark.parametrize("key", [None, "the-wrong-secret"])
def test_unsigned_or_wrongly_signed_email_is_rejected(key: str | None) -> None:
    db = MagicMock()
    assert send(webhook(settings(), db), {"to": INBOX}, key).status_code == 401
    assert db.mock_calls == []


@pytest.mark.parametrize(
    "recipient",
    [
        "someone@in.ledgerpilot.app",
        "bills+acme-1a2b3c4d@attacker.example",
        "bills+a@in.ledgerpilot.app",
        "bills+acme@in.ledgerpilot.app",
    ],
)
def test_body_business_id_and_loose_addresses_select_nothing(recipient: str) -> None:
    db = MagicMock()
    payload = {"business_id": str(BUSINESS), "to": recipient}
    assert send(webhook(settings(), db), payload).status_code == 404
    assert db.mock_calls == []


def test_a_lookup_that_returns_another_business_is_refused() -> None:
    db = MagicMock()
    db.scalar.return_value = OTHER  # e.g. a business whose name matches the short ID
    assert send(webhook(settings(), db), {"to": INBOX}).status_code == 404
    db.execute.assert_not_called()


@pytest.mark.parametrize("verdict", [None, "false", "true", False])
def test_sender_check_must_be_explicitly_true(
    verdict: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = MagicMock()
    owner = uuid4()
    db.scalar.side_effect = [BUSINESS, owner]
    contexts: list[UUID] = []
    monkeypatch.setattr(connectors, "set_context", lambda _db, _u, bid: contexts.append(bid))
    monkeypatch.setattr(connectors, "get_business", lambda _db, _bid: MagicMock())
    payload: dict[str, Any] = {"to": INBOX, "business_id": str(OTHER), "message_id": "m-1"}
    if verdict is not None:
        payload["spf_dkim_passed"] = verdict
    response = send(webhook(settings(), db), payload)
    assert response.json()["status"] == "quarantined_sender", response.text
    assert contexts == [BUSINESS]


# --- Shared credentials and recipients -------------------------------------


@pytest.fixture
def outbound(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every outbound request; each one succeeds."""
    calls: list[str] = []

    class Reply(io.BytesIO):
        status = 200

    def urlopen(request: urllib.request.Request, timeout: float = 0) -> Reply:
        calls.append(request.full_url)
        return Reply(json.dumps({"ok": True, "messages": [{"id": "wamid.mocked"}]}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    def send(method: str, url: str, **_k: object) -> outbound_http.Reply:
        calls.append(url)
        return outbound_http.Reply(200, b"ok")

    monkeypatch.setattr(outbound_http, "send", send)
    return calls


@pytest.fixture
def platform_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in PLATFORM_ENV.items():
        monkeypatch.setenv(name, value)


@pytest.mark.usefixtures("platform_credentials")
def test_hosted_sends_never_use_shared_credentials(outbound: list[str]) -> None:
    hosted = settings("production")
    _, whatsapp = p3._send_whatsapp_cloud_message(hosted, "+15550100002", "private text")
    _, slack = p3._send_slack_reminder_message(hosted, "#any", "private text")
    assert outbound == []
    assert not p3._reminder_delivered(hosted, whatsapp)
    assert not p3._reminder_delivered(hosted, slack)
    status = p3._build_channels_status(hosted, {})
    assert status["whatsapp_mode"] == status["slack_mode"] == "sandbox"
    for field in (
        "default_whatsapp_recipient",
        "default_slack_channel",
        "whatsapp_phone_number_id",
        "slack_workspace_name",
        "whatsapp_token_masked",
        "slack_credentials_masked",
    ):
        assert status[field] == "", field


@pytest.mark.usefixtures("platform_credentials")
def test_shared_credentials_work_only_when_enabled(outbound: list[str]) -> None:
    allowed = settings(
        "production", unverified_operations=frozenset({"shared_messaging_credentials"})
    )
    _, slack = p3._send_slack_reminder_message(allowed, "#any", "text")
    assert outbound == [PLATFORM_ENV["SLACK_WEBHOOK_URL"]]
    assert p3._reminder_delivered(allowed, slack)


@pytest.mark.usefixtures("platform_credentials")
def test_a_failing_business_connection_does_not_fall_back_to_the_shared_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def fail(request: urllib.request.Request, timeout: float = 0) -> None:
        calls.append(request.full_url)
        raise urllib.error.URLError("down")

    def send_fail(method: str, url: str, **_k: object) -> outbound_http.Reply:
        calls.append(url)
        raise OSError("down")

    monkeypatch.setattr(urllib.request, "urlopen", fail)
    monkeypatch.setattr(outbound_http, "send", send_fail)
    own = "https://hooks.slack.com/services/own"
    _, result = p3._send_slack_reminder_message(
        settings("local"), "#own", "text", override_webhook_url=own
    )
    assert calls == [own]
    # A failed real attempt is never "delivered", not even in a local profile.
    assert not p3._reminder_delivered(settings("local"), result)


@pytest.mark.parametrize("number", ["", "   ", "no digits"])
def test_there_is_no_built_in_whatsapp_recipient(number: str, outbound: list[str]) -> None:
    with pytest.raises(DomainError) as error:
        p3._send_whatsapp_cloud_message(
            settings("local"), number, "text", override_token="t", override_phone_id="1"
        )
    assert error.value.code == "ERR_REMINDER_NO_DESTINATION"
    assert outbound == []


def test_slack_rejection_is_not_a_delivery(monkeypatch: pytest.MonkeyPatch) -> None:
    class Rejected(io.BytesIO):
        status = 200

    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda *_a, **_k: Rejected(b'{"ok": false, "error": "channel_not_found"}'),
    )
    _, result = p3._send_slack_reminder_message(
        settings("local"), "#gone", "text", override_bot_token="own-bot-token"
    )
    assert result["mode"] == "slack_sandbox_fallback"


def test_stored_placeholder_columns_are_not_used_as_recipients() -> None:
    db = MagicMock()
    db.execute.return_value.mappings.return_value.first.return_value = {
        "default_whatsapp_recipient": "+15550100003",
        "default_slack_channel": "#placeholder",
        "encrypted_config": "",
    }
    assert p3._load_workspace_channel_config(db, settings(), BUSINESS) == {}


def test_entered_recipients_are_still_used() -> None:
    configured = settings(evidence_encryption_key=SecretStr(Fernet.generate_key().decode()))
    entered = {"default_whatsapp_recipient": "+15550100004", "default_slack_channel": "#mine"}
    db = MagicMock()
    db.execute.return_value.mappings.return_value.first.return_value = {
        "default_whatsapp_recipient": "+15550100004",
        "default_slack_channel": "#mine",
        "encrypted_config": p3.encrypt_secret(configured, json.dumps(entered)),
    }
    assert p3._load_workspace_channel_config(db, configured, BUSINESS) == entered


# --- Dispatch records only what was delivered ------------------------------


def dispatch(
    configured: Settings,
    channel: str,
    config: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[dict[str, Any], MagicMock]:
    db = MagicMock()
    result = db.execute.return_value
    result.mappings.return_value.first.return_value = None  # no replay, no preference
    result.scalar_one.return_value = 0  # no earlier attempts
    result.scalar_one_or_none.return_value = None
    monkeypatch.setattr(p3, "require_role", lambda *_a: None)
    monkeypatch.setattr(p3, "_record_p3_audit", lambda *_a, **_k: None)
    monkeypatch.setattr(p3, "_load_workspace_channel_config", lambda *_a: dict(config))
    user = MagicMock()
    user.user.id = uuid4()
    user.user.email = "member@example.test"
    reply = p3.dispatch_multichannel_reminder(
        business_id=BUSINESS,
        payload=p3.ReminderDispatchInput(
            target_kind="approval",
            target_label="Review open items",
            recipient_key="finance-owner",
            channel=channel,
            current_hour_override=12,
        ),
        user=user,
        db=db,
        settings=configured,
    )
    return reply, db


def inserted(db: MagicMock) -> bool:
    statements = (str(call.args[0]) for call in db.execute.call_args_list)
    return any("INSERT INTO app.channel_reminders" in sql for sql in statements)


@pytest.mark.parametrize("channel", ["slack", "whatsapp"])
def test_hosted_dispatch_without_a_connection_records_nothing(
    channel: str, outbound: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import datetime as real_datetime

    class Noon(real_datetime):
        """Hosted profiles ignore the hour override; keep the test out of quiet hours."""

        @classmethod
        def now(cls, tz: Any = None) -> "Noon":  # type: ignore[override]
            return cls(2026, 11, 2, 12, 0, tzinfo=tz)

    monkeypatch.setattr(p3, "datetime", Noon)
    config = {"default_whatsapp_recipient": "+15550100005"}
    with pytest.raises(DomainError) as error:
        dispatch(settings("production"), channel, config, monkeypatch)
    assert error.value.code == "ERR_REMINDER_NOT_DELIVERED"
    assert outbound == []


def test_failed_delivery_is_not_saved_as_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_a: object, **_k: object) -> None:
        raise urllib.error.URLError("down")

    monkeypatch.setattr(urllib.request, "urlopen", fail)
    monkeypatch.setattr(outbound_http, "send", fail)
    config = {"slack_webhook_url": "https://hooks.slack.com/services/own"}
    with pytest.raises(DomainError) as error:
        dispatch(settings("local"), "slack", config, monkeypatch)
    assert error.value.code == "ERR_REMINDER_NOT_DELIVERED"


def test_confirmed_delivery_is_saved_as_sent(
    outbound: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    config = {"slack_webhook_url": "https://hooks.slack.com/services/own"}
    reply, db = dispatch(settings("local"), "slack", config, monkeypatch)
    assert reply["status"] == "sent"
    assert outbound == [config["slack_webhook_url"]]
    assert inserted(db)


def test_whatsapp_dispatch_uses_active_workspace_binding_when_pref_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = MagicMock()
    result = db.execute.return_value
    result.mappings.return_value.first.return_value = None
    result.scalar_one.return_value = 0
    result.scalar_one_or_none.return_value = "+923412685261"
    monkeypatch.setattr(p3, "require_role", lambda *_a: None)
    monkeypatch.setattr(p3, "_record_p3_audit", lambda *_a, **_k: None)
    monkeypatch.setattr(
        p3,
        "_load_workspace_channel_config",
        lambda *_a: {
            "whatsapp_access_token": "tok",
            "whatsapp_phone_number_id": "1421331371072846",
        },
    )
    sent_to: list[str] = []

    def fake_send(
        _settings: Settings, phone: str, _body: str, *_args: Any, **_kwargs: Any
    ) -> tuple[str, dict[str, Any]]:
        sent_to.append(phone)
        return "wamid.test", {"mode": "meta_cloud_text_live", "to": phone}

    monkeypatch.setattr(p3, "_send_whatsapp_cloud_message", fake_send)
    user = MagicMock()
    user.user.id = uuid4()
    user.user.email = "member@example.test"
    reply = p3.dispatch_multichannel_reminder(
        business_id=BUSINESS,
        payload=p3.ReminderDispatchInput(
            target_kind="bill",
            target_label="Bill #BILL-QB-90",
            recipient_key="finance-team",
            channel="whatsapp",
            current_hour_override=12,
        ),
        user=user,
        db=db,
        settings=settings("local"),
    )
    assert sent_to == ["+923412685261"]
    assert reply["status"] == "sent"
    assert reply["destination"] == "+923412685261"
    assert inserted(db)
