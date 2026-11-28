"""Every literal SQL statement in the application must fit the migrated schema.

Each ``text("...")`` literal is PREPAREd (parsed and analysed, never executed)
against a freshly migrated database. Statements built at runtime are not covered;
their number is reported.
"""

import ast
import os
import re
from pathlib import Path

import psycopg
import pytest
from sqlalchemy.engine import make_url
from test_phase2_integration import database_settings  # noqa: F401

from ledgerpilot.local_setup import ROOT, FileSettings, connect, read_values

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)
SOURCE = Path(__file__).resolve().parents[1] / "src" / "ledgerpilot"
# Definitely wrong whatever the parameter types are.
BROKEN = {
    "42703": "undefined column",
    "42P01": "undefined table",
    "42601": "syntax error",
    "42P10": "invalid column reference",
}
BIND = re.compile(r"(?<![:\\\w]):([A-Za-z_]\w*)")


def literal_statements() -> tuple[list[tuple[str, str]], int]:
    found: list[tuple[str, str]] = []
    dynamic = 0
    for path in sorted(SOURCE.rglob("*.py")):
        if path.name == "schema_sync.py":
            continue  # DDL, not application queries
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and getattr(node.func, "id", getattr(node.func, "attr", "")) == "text"
                and node.args
            ):
                value = node.args[0]
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    sql = value.value.strip()
                    if sql.split(None, 1)[0].upper() in {
                        "SELECT",
                        "INSERT",
                        "UPDATE",
                        "DELETE",
                        "WITH",
                    }:
                        where = f"{path.relative_to(SOURCE).as_posix()}:{node.lineno}"
                        found.append((where, sql))
                else:
                    dynamic += 1
    return found, dynamic


def numbered(sql: str) -> str:
    names: dict[str, int] = {}

    def replace(match: re.Match[str]) -> str:
        return f"${names.setdefault(match.group(1), len(names) + 1)}"

    return BIND.sub(replace, sql).replace("\\:", ":")


def test_literal_sql_matches_the_migrated_schema(
    database_settings: FileSettings,  # noqa: F811
) -> None:
    owner = make_url(read_values(ROOT / ".env")["MIGRATION_DATABASE_URL"]).set(
        database=make_url(database_settings.database_url.get_secret_value()).database
    )
    statements, dynamic = literal_statements()
    broken: list[str] = []
    undetermined = 0
    with connect(owner) as db:
        for index, (where, sql) in enumerate(statements):
            try:
                db.execute(f"PREPARE s{index} AS {numbered(sql)}".encode())
                db.execute(f"DEALLOCATE s{index}".encode())
            except psycopg.Error as error:
                if error.sqlstate in BROKEN:
                    broken.append(f"{where} {BROKEN[error.sqlstate]}: {error.diag.message_primary}")
                else:
                    undetermined += 1  # parameter types cannot be inferred without values
    print(
        f"checked={len(statements)} broken={len(broken)} "
        f"undetermined={undetermined} runtime-built={dynamic}"
    )
    assert not broken, "SQL that cannot run against the schema:\n" + "\n".join(broken)
