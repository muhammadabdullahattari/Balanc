"""Rehearse scripts/move_to_restricted_roles.py on a single-identity database.

The source is owned by and used as one superuser. It is built the way a deployment
got there: an older revision plus the tables the API used to create at start-up, then
upgraded in place to the current head. It holds data made through the API.
"""

import os
import subprocess
import sys
from uuid import uuid4

import httpx
import pytest
from alembic import command as migrations
from alembic.config import Config
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from test_phase2_integration import (  # noqa: F401
    ORIGIN,
    accountant_context,
    client,
    database_settings,
    journal_request,
)
from test_phase3_integration import setup

from ledgerpilot.ai.schema_sync import ensure_extended_schema
from ledgerpilot.local_setup import ROOT, FileSettings, connect, credential_url, read_values
from ledgerpilot.main import create_app

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)
SCRIPT = ROOT / "scripts/move_to_restricted_roles.py"


def container() -> str:
    found = subprocess.run(
        ["docker", "compose", "ps", "-q", "postgres"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout.strip()
    assert found
    return found


async def test_move_a_superuser_database_onto_restricted_roles(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    values = read_values(ROOT / ".env")
    admin = make_url(credential_url(values, "POSTGRES_USER", "POSTGRES_PASSWORD"))
    superuser = values["POSTGRES_USER"]
    tag = uuid4().hex[:10]
    source_db, target_db = f"ledgerpilot_test_live_{tag}", f"ledgerpilot_test_moved_{tag}"
    app_user, owner = f"lp_rt_{tag}", f"lp_own_{tag}"
    passwords = {"APP_DB_PASSWORD": uuid4().hex + "A1", "MIGRATION_DB_PASSWORD": uuid4().hex + "B2"}
    source_url = admin.set(database=source_db).render_as_string(hide_password=False)

    async with accountant_context(client, database_settings) as (bid, accountant):
        base, accounts, _ = await setup(accountant, bid)
        version = (await accountant.get(base)).json()["version"]
        posted = await accountant.post(
            base + "/journals", json=journal_request(accounts["bank"], accounts["income"], version)
        )
        assert posted.status_code == 201, posted.text
        live_data = make_url(database_settings.database_url.get_secret_value()).database
        cookies = dict(accountant.cookies)
    try:
        # 1. A single-identity source: everything owned by the superuser.
        with connect(admin) as db:
            db.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(source_db)))
        with connect(admin.set(database=source_db)) as db:
            db.execute(
                sql.SQL("CREATE SCHEMA app AUTHORIZATION {}").format(sql.Identifier(superuser))
            )
        config = Config(str(ROOT / "backend/alembic.ini"))
        config.set_main_option("script_location", str(ROOT / "backend/migrations"))
        with pytest.MonkeyPatch.context() as env:
            env.setenv("MIGRATION_DATABASE_URL", source_url)
            env.setenv("MIGRATION_DB_USER", superuser)
            env.setenv("APP_DB_USER", superuser)
            env.setenv("RAILWAY_ENVIRONMENT", "rehearsal")  # one identity for everything
            migrations.upgrade(config, "0047")
            engine = create_engine(source_url)
            with engine.begin() as conn:
                ensure_extended_schema(conn)
            engine.dispose()
            # Then in place to the current head, so the copied data fits the schema.
            migrations.upgrade(config, "head")
        dump = subprocess.run(
            ["docker", "exec", container(), "pg_dump", "-U", superuser, "-Fc", "--data-only",
             "--schema=app", "--exclude-table-data=app.alembic_version", live_data],
            capture_output=True, timeout=120, check=True,
        )  # fmt: skip
        subprocess.run(
            ["docker", "exec", "-i", container(), "pg_restore", "-U", superuser, "--data-only",
             "--disable-triggers", "--exit-on-error", "-d", source_db],
            input=dump.stdout, capture_output=True, timeout=120, check=True,
        )  # fmt: skip

        # 2. The move, step by step, exactly as the runbook runs it.
        env = {**os.environ, "SOURCE_URL": source_url, **passwords}
        for step in ("check", "prepare", "migrate", "copy", "verify"):
            done = subprocess.run(
                [sys.executable, str(SCRIPT), step, "--target-db", target_db,
                 "--app-user", app_user, "--migration-user", owner, "--docker", container()],
                env=env, capture_output=True, text=True, timeout=300, check=False,
            )  # fmt: skip
            assert done.returncode == 0, f"{step}: {done.stdout[-400:]} {done.stderr[-800:]}"
        again = subprocess.run(
            [sys.executable, str(SCRIPT), "check", "--target-db", target_db],
            env=env, capture_output=True, text=True, timeout=60, check=False,
        )  # fmt: skip
        assert again.returncode != 0 and "already exists" in again.stderr

        # 3. The same signed-in person keeps working against the moved database.
        runtime = admin.set(
            database=target_db, username=app_user, password=passwords["APP_DB_PASSWORD"]
        )
        moved = create_app(
            database_settings.model_copy(
                update={
                    "database_url": SecretStr(runtime.render_as_string(hide_password=False)),
                    "app_db_user": app_user,
                }
            )
        )
        async with (
            moved.router.lifespan_context(moved),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=moved),
                base_url="https://api.ledgerpilot.test",
                headers={"Origin": ORIGIN},
                cookies=cookies,
            ) as api,
        ):
            ledger = await api.get(
                f"/api/v1/businesses/{bid}/ledger",
                params={"start": "2026-01-01", "end": "2026-12-31"},
            )
            assert ledger.status_code == 200, ledger.text
            assert ledger.json()["items"], "the copied journal is missing"
    finally:
        with connect(admin) as db:
            for name in (target_db, source_db):
                db.execute(
                    sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
                )
            for role in (app_user, owner):
                db.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))
