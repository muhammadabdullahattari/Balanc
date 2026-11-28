"""A plan someone paid for unlocks only the business it was bought for."""

import os
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from test_phase2_integration import (  # noqa: F401
    accountant_context,
    client,
    database_settings,
    new_business,
)

from ledgerpilot.local_setup import ROOT, FileSettings, connect, credential_url, read_values
from ledgerpilot.tenancy.service import has_paid_subscription

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)


async def test_a_personal_plan_does_not_unlock_other_businesses(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (shared, member):
        own = await new_business(member)
        user = (await member.get("/api/v1/auth/me")).json()["id"]
        dbname = make_url(database_settings.database_url.get_secret_value()).database
        assert dbname and dbname.startswith("ledgerpilot_test_")
        admin = make_url(
            credential_url(read_values(ROOT / ".env"), "POSTGRES_USER", "POSTGRES_PASSWORD")
        ).set(database=dbname)
        with connect(admin) as db:
            for status, business in (("claimed", own), ("paid", None)):
                db.execute(
                    "INSERT INTO app.onboarding_subscriptions "
                    "(checkout_session_id, user_id, plan, status, business_id) "
                    "VALUES (%s, %s, 'growth', %s, %s)",
                    ("cs_" + uuid4().hex, user, status, business),
                )
        app = member._transport.app
        for business, expected in ((own, True), (shared, False)):
            with app.state.sessions.begin() as db:
                db.execute(
                    text(
                        "SELECT set_config('app.user_id', :u, true), "
                        "set_config('app.business_id', :b, true)"
                    ),
                    {"u": user, "b": business},
                )
                assert has_paid_subscription(db, UUID(business)) is expected, business
