"""Move a deployment that runs as a database superuser onto restricted roles.

The service then connects as a runtime role that row-level security applies to,
and migrations run as a separate, non-superuser owner. Rather than rewriting the
grants and policies of the existing database, a new database is built by the
migrations (which already know both roles) and the data is copied into it. The
old database is left untouched, so going back means restoring the old connection
settings.

Steps, run in order; each checks before it changes anything:
  check    read-only: source is reachable as a superuser, target does not exist yet
  prepare  create the two roles and the empty target database
  migrate  run the migrations into the target as the owner role
  copy     copy every row from the source (except the migration marker)
  verify   compare row counts table by table, and prove the runtime role is restricted

Environment (never pass secrets as arguments):
  SOURCE_URL               superuser URL of the database in use today
  APP_DB_PASSWORD          password to set for the runtime role
  MIGRATION_DB_PASSWORD    password to set for the owner role
Run pg_dump/pg_restore from PATH, inside a running container (--docker), or from
an image (--image postgres:16, for a remote server).
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SKIP_TABLES = {"alembic_version"}


def libpq(url: str) -> str:
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


def with_database(
    url: str, database: str, user: str | None = None, password: str = ""
) -> str:
    parts = urlsplit(libpq(url))
    host = parts.hostname or "127.0.0.1"
    port = f":{parts.port}" if parts.port else ""
    login = quote(user if user is not None else unquote(parts.username or ""), safe="")
    secret = quote(
        password if user is not None else unquote(parts.password or ""), safe=""
    )
    query = f"?{parts.query}" if parts.query else ""
    return f"postgresql://{login}:{secret}@{host}{port}/{database}{query}"


def pg_env(url: str) -> dict[str, str]:
    parts = urlsplit(libpq(url))
    return {
        "PGHOST": parts.hostname or "127.0.0.1",
        "PGPORT": str(parts.port or 5432),
        "PGUSER": unquote(parts.username or ""),
        "PGPASSWORD": unquote(parts.password or ""),
        "PGDATABASE": parts.path.lstrip("/"),
    }


def tool(args: argparse.Namespace, command: list[str], url: str) -> list[str]:
    """Build the command line; credentials travel as environment, not arguments."""
    names = ["PGUSER", "PGPASSWORD", "PGDATABASE"]
    if args.docker:  # the server runs in this container: connect locally
        return [
            "docker",
            "exec",
            "-i",
            *[f"-e{n}" for n in names],
            args.docker,
            *command,
        ]
    if args.image:
        names += ["PGHOST", "PGPORT"]
        return [
            "docker",
            "run",
            "--rm",
            "-i",
            *[f"-e{n}" for n in names],
            args.image,
            *command,
        ]
    return command


def environ(url: str) -> dict[str, str]:
    return {**os.environ, **pg_env(url)}


def connect(url: str, autocommit: bool = False):  # type: ignore[no-untyped-def]
    import psycopg

    return psycopg.connect(libpq(url), autocommit=autocommit)


def names(args: argparse.Namespace) -> tuple[str, str, str]:
    source = os.environ["SOURCE_URL"]
    return source, args.app_user, args.migration_user


def check(args: argparse.Namespace) -> None:
    source, app_user, owner = names(args)
    with connect(source) as db:
        superuser = db.execute(
            "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
        revision = db.execute("SELECT version_num FROM app.alembic_version").fetchone()
        target = db.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (args.target_db,)
        ).fetchone()
        roles = db.execute(
            "SELECT rolname, rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = ANY(%s)",
            ([app_user, owner],),
        ).fetchall()
        tables = db.execute(
            "SELECT count(*) FROM pg_tables WHERE schemaname = 'app'"
        ).fetchone()
    problems = []
    if not (superuser and superuser[0]):
        problems.append("SOURCE_URL must connect as a superuser")
    if target:
        problems.append(f"database {args.target_db} already exists")
    for role, privileged in roles:
        if privileged:
            problems.append(f"role {role} exists and is privileged")
    print(
        f"source revision {revision[0] if revision else None}, {tables[0] if tables else 0} tables"
    )
    print(f"existing roles: {[r for r, _ in roles] or 'none'}")
    if problems:
        raise SystemExit("Not ready: " + "; ".join(problems))
    print("ready")


def prepare(args: argparse.Namespace) -> None:
    from psycopg import sql

    source, app_user, owner = names(args)
    passwords = {
        app_user: os.environ["APP_DB_PASSWORD"],
        owner: os.environ["MIGRATION_DB_PASSWORD"],
    }
    if (
        len(set(passwords.values())) != 2
        or min(len(p) for p in passwords.values()) < 16
    ):
        raise SystemExit("Use two different passwords of at least 16 characters")
    with connect(source, autocommit=True) as db:
        for role, password in passwords.items():
            exists = db.execute(
                "SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)
            ).fetchone()
            verb = "ALTER" if exists else "CREATE"
            db.execute(
                sql.SQL(
                    "{} ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    "NOREPLICATION NOINHERIT NOBYPASSRLS"
                ).format(sql.SQL(verb), sql.Identifier(role), sql.Literal(password))
            )
        db.execute(
            sql.SQL("CREATE DATABASE {} OWNER {}").format(
                sql.Identifier(args.target_db), sql.Identifier(owner)
            )
        )
    with connect(with_database(source, args.target_db), autocommit=True) as db:
        target, a, o = (sql.Identifier(x) for x in (args.target_db, app_user, owner))
        db.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(target))
        db.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}, {}").format(target, a, o)
        )
        db.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        db.execute(sql.SQL("CREATE SCHEMA app AUTHORIZATION {}").format(o))
        db.execute(sql.SQL("GRANT USAGE ON SCHEMA app TO {}").format(a))
        db.execute(
            sql.SQL(
                "ALTER DEFAULT PRIVILEGES FOR ROLE {} REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC"
            ).format(o)
        )
        for role in (a, o):
            db.execute(
                sql.SQL(
                    "ALTER ROLE {} IN DATABASE {} SET search_path = app, pg_catalog"
                ).format(role, target)
            )
    print(f"created roles {app_user}, {owner} and database {args.target_db}")


def migrate(args: argparse.Namespace) -> None:
    source, app_user, owner = names(args)
    url = with_database(
        source, args.target_db, owner, os.environ["MIGRATION_DB_PASSWORD"]
    )
    env = {
        **os.environ,
        "MIGRATION_DATABASE_URL": url.replace(
            "postgresql://", "postgresql+psycopg://", 1
        ),
        "MIGRATION_DB_USER": owner,
        "APP_DB_USER": app_user,
    }
    done = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"],
        cwd=ROOT / "backend",
        env=env,
        check=False,
    )
    if done.returncode:
        raise SystemExit(
            "Migrations failed; the target database can be dropped and rebuilt"
        )


def copy(args: argparse.Namespace) -> None:
    source, _, _ = names(args)
    target = with_database(source, args.target_db)
    dump = subprocess.run(
        tool(
            args,
            ["pg_dump", "-Fc", "--data-only", "--schema=app"]
            + [f"--exclude-table-data=app.{t}" for t in SKIP_TABLES],
            source,
        ),
        env=environ(source),
        capture_output=True,
        check=False,
    )
    if dump.returncode:
        raise SystemExit(f"pg_dump failed with exit code {dump.returncode}")
    # Triggers stay off while loading (superuser only), so immutability and balance
    # checks do not reject rows that were already valid in the source.
    loaded = subprocess.run(
        tool(
            args,
            ["pg_restore", "--data-only", "--disable-triggers", "--exit-on-error", "-d",
             args.target_db],
            target,
        ),
        env=environ(target),
        input=dump.stdout,
        capture_output=True,
        check=False,
    )  # fmt: skip
    if loaded.returncode:
        detail = loaded.stderr.decode(errors="replace").splitlines()[-3:]
        raise SystemExit("pg_restore failed: " + " | ".join(detail))
    print(f"copied {len(dump.stdout)} bytes of data")


def counts(url: str) -> dict[str, int]:
    from psycopg import sql

    with connect(url) as db:
        tables = [
            r[0]
            for r in db.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'app' ORDER BY 1"
            ).fetchall()
            if r[0] not in SKIP_TABLES
        ]
        found = {}
        for table in tables:
            row = db.execute(
                sql.SQL("SELECT count(*) FROM app.{}").format(sql.Identifier(table))
            ).fetchone()
            found[table] = int(row[0]) if row else 0
        return found


def verify(args: argparse.Namespace) -> None:
    source, app_user, _ = names(args)
    before, after = counts(source), counts(with_database(source, args.target_db))
    problems = [
        f"{table}: {count} in source, {after.get(table)} in target"
        for table, count in before.items()
        if after.get(table) != count
    ]
    runtime = with_database(
        source, args.target_db, app_user, os.environ["APP_DB_PASSWORD"]
    )
    with connect(runtime) as db:
        flags = db.execute(
            "SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
        visible = db.execute("SELECT count(*) FROM app.businesses").fetchone()
    if flags is None or flags[0]:
        problems.append("the runtime role can bypass row-level security")
    if visible is None or visible[0] != 0:
        problems.append("the runtime role sees businesses without a selected business")
    total = sum(before.values())
    print(f"{len(before)} tables, {total} rows compared")
    if problems:
        raise SystemExit("Verification failed: " + "; ".join(problems))
    print("verified: every row copied, runtime role restricted")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "step", choices=["check", "prepare", "migrate", "copy", "verify"]
    )
    parser.add_argument("--target-db", required=True)
    parser.add_argument("--app-user", default="ledgerpilot_app")
    parser.add_argument("--migration-user", default="ledgerpilot_migrator")
    where = parser.add_mutually_exclusive_group()
    where.add_argument(
        "--docker", help="run pg_dump/pg_restore in this server container"
    )
    where.add_argument("--image", help="run pg_dump/pg_restore from this image")
    args = parser.parse_args()
    {
        "check": check,
        "prepare": prepare,
        "migrate": migrate,
        "copy": copy,
        "verify": verify,
    }[args.step](args)


if __name__ == "__main__":
    main()
