"""QuickBooks tokens refresh before they expire, and disconnecting revokes and forgets them."""

import json
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr

from ledgerpilot import provider_integrations as qb
from ledgerpilot.config import Settings
from ledgerpilot.shared.errors import DomainError

BUSINESS = uuid4()


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    settings = Settings(app_env="test").model_copy(
        update={"mfa_encryption_key": SecretStr(Fernet.generate_key().decode())}
    )
    store: dict[str, Any] = {}
    calls: list[dict[str, Any]] = []
    state: dict[str, Any] = {"fail": False}

    def provider(method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        calls.append({"url": url, **kwargs})
        if state["fail"]:
            raise DomainError("ERR_PROVIDER", "down", 502)
        return {"access_token": "new-access", "refresh_token": "new-refresh", "expires_in": 3600}

    monkeypatch.setattr(qb, "provider", provider)
    monkeypatch.setattr(qb, "quickbooks_config", lambda s: ("client", "secret", "https://cb"))
    monkeypatch.setattr(qb, "load", lambda db, bid, name: dict(store.get(name, {})))
    monkeypatch.setattr(qb, "save", lambda db, bid, name, data: store.__setitem__(name, data))
    monkeypatch.setattr(qb, "authorize", lambda *a, **k: None)
    monkeypatch.setattr(qb, "record", lambda *a, **k: None)

    def connect(**tokens: Any) -> None:
        cipher = qb.encryption(settings)
        store["quickbooks"] = {
            "realm_id": "123",
            "tokens": cipher.encrypt(json.dumps(tokens).encode()).decode(),
        }

    return {
        "settings": settings,
        "store": store,
        "calls": calls,
        "state": state,
        "connect": connect,
    }


def saved_tokens(world: dict[str, Any]) -> dict[str, Any]:
    cipher = qb.encryption(world["settings"])
    return json.loads(cipher.decrypt(world["store"]["quickbooks"]["tokens"].encode()))


def request(world: dict[str, Any]) -> Any:
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=world["settings"])))


def test_fresh_tokens_are_used_as_they_are(world: dict[str, Any]) -> None:
    world["connect"](
        access_token="a", refresh_token="r", expires_in=3600, obtained_at=int(time.time())
    )
    tokens = qb.quickbooks_tokens(
        MagicMock(), world["settings"], BUSINESS, world["store"]["quickbooks"]
    )
    assert tokens["access_token"] == "a" and world["calls"] == []


def test_tokens_near_expiry_are_refreshed_and_saved(world: dict[str, Any]) -> None:
    world["connect"](
        access_token="a", refresh_token="r", expires_in=3600, obtained_at=int(time.time()) - 3500
    )
    tokens = qb.quickbooks_tokens(
        MagicMock(), world["settings"], BUSINESS, world["store"]["quickbooks"]
    )
    assert tokens["access_token"] == "new-access"
    assert world["calls"][0]["data"] == {"grant_type": "refresh_token", "refresh_token": "r"}
    assert saved_tokens(world)["refresh_token"] == "new-refresh"
    assert saved_tokens(world)["obtained_at"] >= int(time.time()) - 5


def test_a_refused_refresh_asks_to_reconnect(world: dict[str, Any]) -> None:
    world["connect"](access_token="a", refresh_token="r", expires_in=3600, obtained_at=1)
    world["state"]["fail"] = True
    with pytest.raises(DomainError) as refused:
        qb.quickbooks_tokens(MagicMock(), world["settings"], BUSINESS, world["store"]["quickbooks"])
    assert refused.value.code == "ERR_PROVIDER_RECONNECT"


def test_tokens_entered_by_hand_are_never_refreshed(world: dict[str, Any]) -> None:
    world["connect"](access_token="typed", refresh_token="")
    tokens = qb.quickbooks_tokens(
        MagicMock(), world["settings"], BUSINESS, world["store"]["quickbooks"]
    )
    assert tokens["access_token"] == "typed" and world["calls"] == []


@pytest.mark.parametrize("intuit_fails", [False, True])
def test_disconnect_revokes_and_always_forgets_the_tokens(
    world: dict[str, Any], intuit_fails: bool
) -> None:
    world["connect"](access_token="a", refresh_token="r", expires_in=3600, obtained_at=1)
    world["state"]["fail"] = intuit_fails
    reply = qb.disconnect_quickbooks(BUSINESS, request(world), MagicMock(), MagicMock())
    assert world["calls"][0]["url"] == qb.QB_REVOKE_URL
    assert world["calls"][0]["json"] == {"token": "r"}
    assert "tokens" not in world["store"]["quickbooks"]
    assert reply["connected"] is False and reply["revoked"] is (not intuit_fails)
    if intuit_fails:
        assert "Intuit account" in reply["message"]


def test_status_shows_no_secrets(world: dict[str, Any]) -> None:
    world["connect"](
        access_token="secret-access", refresh_token="secret-refresh", expires_in=3600,
        obtained_at=1000,
    )  # fmt: skip
    db = MagicMock()
    db.execute.return_value.scalar_one_or_none.return_value = None
    status = qb.quickbooks_status(BUSINESS, request(world), MagicMock(), db)
    assert status["connected"] is True and status["access_expires_at"] == 4600
    assert "secret" not in json.dumps(status)


def test_a_typed_access_token_is_never_stored_as_the_refresh_token(world: dict[str, Any]) -> None:
    qb.connect_quickbooks_workspace(
        BUSINESS,
        qb.QuickBooksConnectInput(realm_id="123", access_token="typed-access"),
        request(world),
        MagicMock(),
        MagicMock(),
    )
    assert saved_tokens(world) == {"access_token": "typed-access", "refresh_token": ""}
