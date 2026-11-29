"""scripts/db_backup.py backs up a live database and proves a restore matches it."""

import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from sqlalchemy.engine import make_url
from test_phase2_integration import accountant_context, client, database_settings  # noqa: F401

from ledgerpilot.local_setup import ROOT, FileSettings, credential_url, read_values

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)
SCRIPT = ROOT / "scripts/db_backup.py"


def tool(*args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        timeout=240,
        check=False,
    )


async def test_backup_then_verified_restore(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
    tmp_path,  # type: ignore[no-untyped-def]
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        made = await api.post(
            f"/api/v1/businesses/{bid}/accounts",
            json={"code": "1000", "name": "Bank", "kind": "asset"},
        )
        assert made.status_code == 201, made.text
    container = subprocess.run(
        ["docker", "compose", "ps", "-q", "postgres"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout.strip()
    assert container
    dbname = make_url(database_settings.database_url.get_secret_value()).database
    admin = make_url(
        credential_url(read_values(ROOT / ".env"), "POSTGRES_USER", "POSTGRES_PASSWORD")
    )
    source = admin.set(database=dbname).render_as_string(hide_password=False)
    made_backup = tool(
        "backup", "--out", str(tmp_path), "--docker", container,
        env={"BACKUP_DATABASE_URL": source},
    )  # fmt: skip
    assert made_backup.returncode == 0, made_backup.stderr[-500:]
    folder = made_backup.stdout.strip()
    manifest = json.loads((tmp_path / folder.split(os.sep)[-1] / "manifest.json").read_text())
    assert manifest["row_counts"]["accounts"] >= 1 and manifest["revision"]

    checked = tool(
        "verify", "--backup", folder, "--docker", container,
        env={"RESTORE_ADMIN_URL": admin.render_as_string(hide_password=False)},
    )  # fmt: skip
    assert checked.returncode == 0, checked.stderr[-500:]
    evidence = json.loads(Path(checked.stdout.strip()).read_text(encoding="utf-8"))
    assert evidence["passed"] is True and evidence["row_counts"] == manifest["row_counts"]

    # A damaged backup is refused before anything is restored.
    dump = tmp_path / folder.split(os.sep)[-1] / "database.dump"
    dump.write_bytes(dump.read_bytes()[:-10])
    damaged = tool(
        "verify", "--backup", folder, "--docker", container,
        env={"RESTORE_ADMIN_URL": admin.render_as_string(hide_password=False)},
    )  # fmt: skip
    assert damaged.returncode != 0 and "checksum" in damaged.stderr
