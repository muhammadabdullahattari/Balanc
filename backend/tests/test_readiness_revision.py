"""Readiness requires the schema this code expects, and tolerates a newer one."""

import os

import httpx
import pytest
from sqlalchemy.engine import make_url
from test_phase2_integration import client, database_settings  # noqa: F401

from ledgerpilot.local_setup import ROOT, FileSettings, connect, credential_url, read_values
from ledgerpilot.main import migration_head

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)


async def test_ready_only_when_the_schema_is_not_behind(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    dbname = make_url(database_settings.database_url.get_secret_value()).database
    assert dbname and dbname.startswith("ledgerpilot_test_")
    admin = make_url(
        credential_url(read_values(ROOT / ".env"), "POSTGRES_USER", "POSTGRES_PASSWORD")
    ).set(database=dbname)
    head = f"{migration_head():04d}"

    def stamp(revision: str) -> None:
        with connect(admin) as db:
            db.execute("UPDATE app.alembic_version SET version_num = %s", (revision,))

    try:
        assert (await client.get("/health/ready")).status_code == 200
        stamp(f"{migration_head() - 1:04d}")
        assert (await client.get("/health/ready")).status_code == 503
        stamp(f"{migration_head() + 1:04d}")
        assert (await client.get("/health/ready")).status_code == 200
    finally:
        stamp(head)
