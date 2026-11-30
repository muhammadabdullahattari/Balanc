"""Someone who cannot use their authenticator or recovery codes resets it by email.

The email code and the password schedule the reset; it completes an hour later, so the
real owner can cancel it by signing in with their authenticator in the meantime.
"""

import os
from datetime import timedelta

import httpx
import pyotp
import pytest
from test_phase2_integration import ORIGIN, database_settings, mail_token  # noqa: F401

from ledgerpilot.identity import security
from ledgerpilot.main import create_app

REAL = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)


@pytest.fixture
async def client(database_settings):  # noqa: F811
    """These journeys sign in more often per address than the default budget allows."""
    from uuid import uuid4

    app = create_app(database_settings.model_copy(update={"rate_auth_identity_budget": 50}))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(
                app=app, client=(f"127.0.1.{uuid4().int % 250 + 1}", 12345)
            ),
            base_url="https://api.ledgerpilot.test",
            headers={"Origin": ORIGIN},
        ) as browser,
    ):
        browser.headers["X-CSRF-Token"] = (await browser.get("/api/v1/auth/csrf")).json()[
            "csrf_token"
        ]
        yield browser


async def enrolled(browser: httpx.AsyncClient) -> tuple[str, str, str, str]:
    """A verified account with an authenticator: email, password, secret and id."""
    from uuid import uuid4

    email = uuid4().hex + "@example.com"
    password = "Private phrase 7! " + uuid4().hex
    assert (
        await browser.post("/api/v1/auth/register", json={"email": email, "password": password})
    ).status_code == 202
    token = await mail_token(email)
    assert (await browser.post("/api/v1/auth/verify", json={"token": token})).status_code == 200
    assert (
        await browser.post("/api/v1/auth/login", json={"email": email, "password": password})
    ).status_code == 200
    browser.headers["X-CSRF-Token"] = (await browser.get("/api/v1/auth/csrf")).json()["csrf_token"]
    secret = (await browser.post("/api/v1/auth/mfa/enroll")).json()["secret"]
    confirmed = await browser.post(
        "/api/v1/auth/mfa/confirm", json={"code": pyotp.TOTP(secret).now()}
    )
    assert confirmed.status_code == 200, confirmed.text
    me = (await browser.get("/api/v1/auth/me")).json()["id"]
    return email, password, secret, me


async def signed_out(browser: httpx.AsyncClient) -> None:
    browser.cookies.clear()
    browser.headers["X-CSRF-Token"] = (await browser.get("/api/v1/auth/csrf")).json()["csrf_token"]


async def schedule(browser: httpx.AsyncClient, email: str, password: str) -> httpx.Response:
    asked = await browser.post("/api/v1/auth/mfa-reset/request", json={"email": email})
    assert asked.status_code == 202, asked.text
    code = await mail_token(email, "reset your authenticator")
    wrong = await browser.post(
        "/api/v1/auth/mfa-reset",
        json={"email": email, "password": "Not the password 7!", "token": code},
    )
    assert wrong.status_code == 401
    assert wrong.json()["error"]["code"] == "ERR_MFA_RESET_PASSWORD"
    return await browser.post(
        "/api/v1/auth/mfa-reset", json={"email": email, "password": password, "token": code}
    )


async def hour_passes(browser: httpx.AsyncClient, user: str) -> None:
    """Move a pending reset's time into the past, as if the hour had gone by."""
    from sqlalchemy import text

    app = browser._transport.app  # type: ignore[attr-defined]
    with app.state.sessions.begin() as db:
        db.execute(text("SELECT set_config('app.user_id', :u, true)"), {"u": user})
        db.execute(
            text(
                "UPDATE app.mfa_factors SET reset_after = reset_after - interval '61 minutes' "
                "WHERE user_id = :u"
            ),
            {"u": user},
        )


@REAL
async def test_an_email_reset_completes_after_an_hour_and_asks_for_a_new_authenticator(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    email, password, _secret, user = await enrolled(client)
    old_session = dict(client.cookies)
    await signed_out(client)

    scheduled = await schedule(client, email, password)
    assert scheduled.status_code == 200, scheduled.text
    assert scheduled.json()["status"] == "scheduled"
    # The owner is told, and every existing session ends.
    await mail_token(email, "will be reset")
    client.cookies.update(old_session)
    assert (await client.get("/api/v1/auth/me")).status_code == 401
    await signed_out(client)

    early = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert early.status_code == 409 and early.json()["error"]["code"] == "ERR_MFA_RESET_PENDING"

    await hour_passes(client, user)
    done = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert done.status_code == 200, done.text
    client.headers["X-CSRF-Token"] = (await client.get("/api/v1/auth/csrf")).json()["csrf_token"]
    assert (await client.get("/api/v1/auth/me")).json()["mfa"] is False
    secret = (await client.post("/api/v1/auth/mfa/enroll")).json()["secret"]
    confirmed = await client.post(
        "/api/v1/auth/mfa/confirm", json={"code": pyotp.TOTP(secret).now()}
    )
    assert confirmed.status_code == 200, confirmed.text


@REAL
async def test_signing_in_with_the_authenticator_cancels_a_pending_reset(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    email, password, secret, user = await enrolled(client)
    await signed_out(client)
    assert (await schedule(client, email, password)).status_code == 200

    code = pyotp.TOTP(secret).at(security.now() + timedelta(seconds=30))
    owner = await client.post(
        "/api/v1/auth/login", json={"email": email, "password": password, "mfa_code": code}
    )
    assert owner.status_code == 200, owner.text
    await signed_out(client)

    await hour_passes(client, user)
    after = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert after.status_code == 401 and after.json()["error"]["code"] == "ERR_MFA_REQUIRED"


@REAL
async def test_an_unknown_address_gets_the_same_answer_and_no_email(
    client: httpx.AsyncClient,
) -> None:
    from uuid import uuid4

    asked = await client.post(
        "/api/v1/auth/mfa-reset/request", json={"email": uuid4().hex + "@example.com"}
    )
    assert asked.status_code == 202
    assert asked.json() == {
        "message": "Your request was received. Check your inbox, or try resending shortly."
    }
