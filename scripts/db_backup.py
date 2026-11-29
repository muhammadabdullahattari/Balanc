"""Logical backup and restore drill for the LedgerPilot database and evidence files.

backup  Dump the database (pg_dump custom format), copy the evidence files, and
        write manifest.json with checksums, the migration revision and row counts.
verify  Restore a backup into a new, empty database, compare it with the manifest,
        and write restore-evidence.json (the file the release preflight asks for).
        The scratch database is dropped afterwards unless --keep is given.

Credentials come from the environment, never the command line:
  BACKUP_DATABASE_URL  a read-only backup role with BYPASSRLS. Row-level security
                       is forced on tenant tables, so pg_dump refuses to run as the
                       owner or the runtime role.
  RESTORE_ADMIN_URL    a superuser on the scratch or recovery server (verify only),
                       so the restore keeps the original table owners and grants.
Run pg_dump/pg_restore from PATH, or inside a container with --docker <name>.

The backup holds encrypted columns and evidence files. Restoring them is useless
without the same MFA_ENCRYPTION_KEY, EVIDENCE_ENCRYPTION_KEY and SESSION_SIGNING_KEY,
which must be kept in the secrets manager, never next to the backup.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import uuid4

# Tables whose row counts must survive a restore exactly.
COUNTED = (
    "businesses",
    "users",
    "memberships",
    "accounts",
    "journals",
    "journal_lines",
    "trade_documents",
    "payments",
    "allocations",
    "bank_rows",
    "evidence",
    "audit_events",
)


def parts(url: str) -> dict[str, str]:
    """Split a SQLAlchemy or libpq URL into libpq environment variables."""
    found = urlsplit(url.replace("postgresql+psycopg://", "postgresql://", 1))
    return {
        "PGHOST": found.hostname or "127.0.0.1",
        "PGPORT": str(found.port or 5432),
        "PGUSER": unquote(found.username or ""),
        "PGPASSWORD": unquote(found.password or ""),
        "PGDATABASE": found.path.lstrip("/"),
    }


def run(
    tool: list[str],
    env: dict[str, str],
    docker: str | None,
    image: str | None = None,
    **kw: object,
) -> bytes:
    if image:
        # A client image for a remote server; credentials again travel as environment.
        command = [
            "docker",
            "run",
            "--rm",
            "-i",
            *[f"-e{k}" for k in env],
            image,
            *tool,
        ]
        environ = {**os.environ, **env}
    elif docker:
        # Inside the container the server is local; pass credentials as environment.
        # "-e NAME" makes docker read the value from this process's environment,
        # so the password never appears in a command line.
        flags = [f"-e{k}" for k in env if k not in {"PGHOST", "PGPORT"}]
        command = ["docker", "exec", "-i", *flags, docker, *tool]
        environ = {
            **os.environ,
            **{k: v for k, v in env.items() if k not in {"PGHOST", "PGPORT"}},
        }
    else:
        command, environ = tool, {**os.environ, **env}
    done = subprocess.run(command, env=environ, capture_output=True, check=False, **kw)  # type: ignore[call-overload]
    if done.returncode != 0:
        # Error text can include connection details; show only the tool and code.
        raise SystemExit(f"{tool[0]} failed with exit code {done.returncode}")
    return bytes(done.stdout)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def facts(url: str) -> dict[str, object]:
    import psycopg

    with psycopg.connect(
        url.replace("postgresql+psycopg://", "postgresql://", 1)
    ) as conn:
        revision = conn.execute(
            "SELECT version_num FROM app.alembic_version"
        ).fetchone()
        counts = {}
        for table in COUNTED:
            exists = conn.execute(
                "SELECT to_regclass(%s)", (f"app.{table}",)
            ).fetchone()
            if exists and exists[0]:
                row = conn.execute(f"SELECT count(*) FROM app.{table}").fetchone()
                counts[table] = int(row[0]) if row else 0
    return {"revision": revision[0] if revision else None, "row_counts": counts}


def backup(args: argparse.Namespace) -> None:
    url = os.environ["BACKUP_DATABASE_URL"]
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    target = Path(args.out) / f"ledgerpilot-{stamp}"
    target.mkdir(parents=True)
    env = parts(url)
    dump = target / "database.dump"
    before = facts(url)
    dump.write_bytes(
        run(["pg_dump", "-Fc", env["PGDATABASE"]], env, args.docker, args.image)
    )
    evidence = Path(args.evidence) if args.evidence else None
    if evidence and evidence.exists():
        shutil.make_archive(str(target / "evidence"), "gztar", evidence)
    manifest = {
        "created_at": stamp,
        "database": env["PGDATABASE"],
        **before,
        "files": {
            p.name: {"bytes": p.stat().st_size, "sha256": sha256(p)}
            for p in target.iterdir()
        },
        "note": "Counts were read just before the dump; writes during the dump may differ.",
    }
    (target / "manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    print(target)


def verify(args: argparse.Namespace) -> None:
    import psycopg
    from psycopg import sql

    source = Path(args.backup)
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    for name, meta in manifest["files"].items():
        if sha256(source / name) != meta["sha256"]:
            raise SystemExit(
                f"{name} does not match its checksum; the backup is damaged"
            )
    admin_url = os.environ["RESTORE_ADMIN_URL"].replace(
        "postgresql+psycopg://", "postgresql://", 1
    )
    scratch = f"ledgerpilot_restore_{uuid4().hex[:12]}"
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(scratch)))
    env = parts(admin_url)
    env["PGDATABASE"] = scratch
    try:
        run(
            ["pg_restore", "--exit-on-error", "-d", scratch],
            env,
            args.docker,
            args.image,
            input=(source / "database.dump").read_bytes(),
        )
        restored_url = admin_url.rsplit("/", 1)[0] + "/" + scratch
        found = facts(restored_url)
        problems = []
        if found["revision"] != manifest["revision"]:
            problems.append(f"revision {found['revision']} != {manifest['revision']}")
        for table, count in manifest["row_counts"].items():
            if found["row_counts"].get(table) != count:  # type: ignore[union-attr]
                problems.append(f"{table}: {found['row_counts'].get(table)} != {count}")  # type: ignore[union-attr]
        evidence = {
            "verified_at": datetime.now(UTC).isoformat(),
            "backup": source.name,
            "revision": found["revision"],
            "row_counts": found["row_counts"],
            "passed": not problems,
            "problems": problems,
        }
        (source / "restore-evidence.json").write_text(
            json.dumps(evidence, indent=2), "utf-8"
        )
        if problems:
            raise SystemExit(
                "Restore does not match the backup: " + "; ".join(problems)
            )
        print(source / "restore-evidence.json")
    finally:
        if not args.keep:
            with psycopg.connect(admin_url, autocommit=True) as admin:
                admin.execute(
                    sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                        sql.Identifier(scratch)
                    )
                )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("backup")
    make.add_argument("--out", required=True)
    make.add_argument("--evidence", help="EVIDENCE_STORAGE_ROOT to include")
    make.add_argument("--docker", help="run pg_dump inside this container")
    make.add_argument(
        "--image", help="run pg_dump from this client image (remote server)"
    )
    make.set_defaults(handler=backup)
    check = commands.add_parser("verify")
    check.add_argument("--backup", required=True)
    check.add_argument("--docker", help="run pg_restore inside this container")
    check.add_argument(
        "--image", help="run pg_restore from this client image (remote server)"
    )
    check.add_argument("--keep", action="store_true", help="keep the scratch database")
    check.set_defaults(handler=verify)
    args = parser.parse_args()
    args.handler(args)


if __name__ == "__main__":
    sys.exit(main())
