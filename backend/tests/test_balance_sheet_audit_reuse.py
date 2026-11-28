"""Viewing the balance sheet again reuses its automatic audit until the ledger changes."""

import os

import httpx
import pytest
from sqlalchemy.engine import make_url
from test_phase2_integration import (  # noqa: F401
    accountant_context,
    client,
    database_settings,
    journal_request,
)
from test_phase3_integration import setup
from test_query_budgets import statements

from ledgerpilot.local_setup import ROOT, FileSettings, connect, credential_url, read_values

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)


async def test_repeat_views_reuse_the_audit_until_the_ledger_changes(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, api):
        base, accounts, _ = await setup(api, bid)
        app = api._transport.app
        dbname = make_url(database_settings.database_url.get_secret_value()).database
        assert dbname and dbname.startswith("ledgerpilot_test_")
        admin = make_url(
            credential_url(read_values(ROOT / ".env"), "POSTGRES_USER", "POSTGRES_PASSWORD")
        ).set(database=dbname)

        def audits() -> int:
            with connect(admin) as db:
                row = db.execute(
                    "SELECT count(*) FROM app.financial_audit_runs WHERE business_id = %s "
                    "AND trigger_source = 'balance_sheet_generated'",
                    (bid,),
                ).fetchone()
                return int(row[0]) if row else 0

        version = (await api.get(base)).json()["version"]
        posted = await api.post(
            base + "/journals", json=journal_request(accounts["bank"], accounts["income"], version)
        )
        assert posted.status_code == 201, posted.text

        url = base + "/reports/balance-sheet?as_of=2026-10-31"
        with statements(app.state.engine) as first_run:
            first = await api.get(url)
        assert first.status_code == 200, first.text
        assert audits() == 1
        with statements(app.state.engine) as second_run:
            second = await api.get(url)
        assert second.status_code == 200, second.text
        assert audits() == 1
        assert second.json()["items"] == first.json()["items"]
        assert len(second_run) < len(first_run) // 2, (len(first_run), len(second_run))

        # A new posting changes the ledger, so the next view audits it again.
        version = (await api.get(base)).json()["version"]
        again = await api.post(
            base + "/journals", json=journal_request(accounts["bank"], accounts["income"], version)
        )
        assert again.status_code == 201, again.text
        assert (await api.get(url)).status_code == 200
        assert audits() == 2


async def test_the_audit_cross_checks_match_the_standalone_reports(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    from datetime import date
    from uuid import UUID

    from sqlalchemy import text
    from test_phase3_integration import invoice

    from ledgerpilot.audit.loader import load_audit_dataset
    from ledgerpilot.reports import service as reports

    async with accountant_context(client, database_settings) as (bid, api):
        base, accounts, party = await setup(api, bid)
        assert (await invoice(api, base, accounts, party)).status_code == 201
        assert (await invoice(api, base, accounts, party, "bill")).status_code == 201
        app = api._transport.app
        user = (await api.get("/api/v1/auth/me")).json()["id"]
        end = date(2026, 10, 31)
        with app.state.sessions.begin() as db:
            db.execute(
                text(
                    "SELECT set_config('app.user_id', :u, true), "
                    "set_config('app.business_id', :b, true)"
                ),
                {"u": user, "b": bid},
            )
            dataset = load_audit_dataset(
                db,
                run_id="check",
                business_id=UUID(bid),
                period_start=date(2026, 10, 1),
                period_end=end,
            )
            standalone = {
                "computed_balance_sheet": reports.financial(
                    db, UUID(bid), date(1900, 1, 1), end, "accrual", "balance-sheet"
                ),
                "control_tieouts": reports.controls(db, UUID(bid), end),
                "tax_tieouts": reports.tax_support(db, UUID(bid), date(1900, 1, 1), end),
            }
        for field, expected in standalone.items():
            found = dict(getattr(dataset, field))
            assert found.pop("report_id") and expected.pop("report_id")
            assert found == expected, field
        assert dataset.computed_balance_sheet["items"], "the check compared an empty ledger"
