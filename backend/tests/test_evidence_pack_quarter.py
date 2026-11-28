"""A quarterly evidence pack must be complete, or not be produced at all.

A signed pack states that its contents are genuine, so a query that fails must
stop the pack rather than leave an empty file inside it. Workpapers must not
report a tie-out that nothing compared.
"""

import json
import os
from datetime import date
from io import BytesIO
from typing import Any
from uuid import UUID, uuid4
from zipfile import ZipFile

import httpx
import pytest
from sqlalchemy import text
from test_phase2_integration import accountant_context, client, database_settings  # noqa: F401
from test_phase3_integration import invoice, setup

from ledgerpilot.local_setup import FileSettings
from ledgerpilot.workspace.workpapers import build_workpapers_xlsx

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)


def sheet_text(book: bytes, sheet: int = 1) -> str:
    with ZipFile(BytesIO(book)) as archive:
        return archive.read(f"xl/worksheets/sheet{sheet}.xml").decode("utf-8")


def test_workpapers_never_claim_a_tie_out_that_was_not_compared() -> None:
    empty = sheet_text(
        build_workpapers_xlsx(
            business_name="Acme", period_start=date(2026, 1, 1), period_end=date(2026, 3, 31)
        )
    )
    assert "TIED" not in empty, "an empty sheet must not report a tie-out"
    assert "NOT COMPARED" in empty

    missing = sheet_text(
        build_workpapers_xlsx(
            business_name="Acme",
            period_start=date(2026, 1, 1),
            period_end=date(2026, 3, 31),
            sheet_data={"Bank Rec": [{"ref": "1000", "gl_balance": "100.00"}]},
        )
    )
    # A subledger figure that was never supplied must not be copied from the ledger.
    assert "TIED" not in missing, "a missing subledger balance must not create a tie-out"

    tied = sheet_text(
        build_workpapers_xlsx(
            business_name="Acme",
            period_start=date(2026, 1, 1),
            period_end=date(2026, 3, 31),
            sheet_data={
                "Bank Rec": [{"ref": "1000", "gl_balance": "100.00", "subledger_balance": "100.00"}]
            },
        )
    )
    assert "TIED" in tied


async def quarter_pack(api: httpx.AsyncClient, base: str) -> httpx.Response:
    return await api.get(base + "/exports/evidence-pack.zip", params={"quarter": "2026-Q4"})


async def test_quarter_pack_is_complete_and_scoped_to_its_period(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, accounts, party = await setup(api, bid)
        issued = await invoice(api, base, accounts, party)
        assert issued.status_code == 201, issued.text
        user = (await api.get("/api/v1/auth/me")).json()["id"]

        with api._transport.app.state.sessions.begin() as db:
            db.execute(
                text(
                    "SELECT set_config('app.user_id', :u, true), "
                    "set_config('app.business_id', :b, true)"
                ),
                {"u": user, "b": bid},
            )
            journal = db.execute(
                text("SELECT id FROM app.journals WHERE business_id = :b LIMIT 1"),
                {"b": UUID(bid)},
            ).scalar_one()
            line = db.execute(
                text("SELECT id FROM app.journal_lines WHERE journal_id = :j LIMIT 1"),
                {"j": journal},
            ).scalar_one()
            db.execute(
                text(
                    "INSERT INTO app.journal_line_evidence (id, business_id, journal_id, "
                    "journal_line_id, evidence_id, page, extraction_field, approved_by) "
                    "VALUES (:id, :b, :j, :l, :e, 2, 'total_amount', :u)"
                ),
                {
                    "id": uuid4(),
                    "b": UUID(bid),
                    "j": journal,
                    "l": line,
                    "e": uuid4(),
                    "u": UUID(user),
                },
            )

        reply = await quarter_pack(api, base)
        assert reply.status_code == 200, reply.text
        with ZipFile(BytesIO(reply.content)) as archive:
            names = set(archive.namelist())
            evidence: list[dict[str, Any]] = json.loads(archive.read("journal-line-evidence.json"))
            runs = json.loads(archive.read("ai-audit-trail.json"))
            manifest = json.loads(archive.read("manifest.json"))
            book = archive.read("workpapers.xlsx")
        assert {"manifest.json", "manifest.sig", "workpapers.xlsx"} <= names
        assert len(evidence) == 1, evidence
        assert evidence[0]["journal_id"] == str(journal)
        assert evidence[0]["page"] == 2 and evidence[0]["extraction_field"] == "total_amount"
        assert isinstance(runs, list)
        assert manifest["quarter"] == "2026-Q4"
        assert "TIED" not in sheet_text(book), "workpapers must not claim an unchecked tie-out"


async def test_a_failed_query_stops_the_pack_instead_of_signing_an_empty_file(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, accounts, party = await setup(api, bid)
        assert (await invoice(api, base, accounts, party)).status_code == 201

        from ledgerpilot.workspace import exports

        def broken(*_a: Any, **_k: Any) -> Any:
            raise RuntimeError("column does not exist")

        monkeypatch.setattr(exports, "quarter_evidence_rows", broken)
        try:
            reply = await quarter_pack(api, base)
        except RuntimeError:
            return  # the failure stopped the request; no pack was produced
        assert reply.status_code >= 500, reply.text
        assert not reply.content.startswith(b"PK"), "a signed archive was returned anyway"
