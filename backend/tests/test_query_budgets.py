"""Read endpoints must not issue more SQL statements as a business's data grows.

Every business GET route is called with a small and then a larger dataset. A route
whose statement count rises has a per-row query. Set LEDGERPILOT_QUERY_REPORT to a
path to save the measurements. Routes that returned no records are listed as not
exercised: a constant count proves nothing for them.
"""

import json
import os
import re
import statistics
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import Engine, event
from test_phase2_integration import accountant_context, client, database_settings  # noqa: F401
from test_phase3_integration import setup

from ledgerpilot.local_setup import FileSettings

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1", reason="Requires live PostgreSQL"
)
SMALL, LARGE = 2, 10
DAY, START, END = "2026-10-01", "2026-01-01", "2026-12-31"


@contextmanager
def statements(engine: Engine) -> Iterator[list[str]]:
    seen: list[str] = []

    def observe(conn: Any, cursor: Any, statement: str, *_: Any) -> None:
        seen.append(" ".join(statement.split())[:200])

    event.listen(engine, "before_cursor_execute", observe)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", observe)


async def post(api: httpx.AsyncClient, url: str, body: dict[str, Any]) -> dict[str, Any]:
    reply = await api.post(url, json=body)
    assert reply.status_code in (200, 201), f"{url}: {reply.status_code} {reply.text}"
    return dict(reply.json())


async def command(api: httpx.AsyncClient, base: str) -> dict[str, Any]:
    version = (await api.get(base)).json()["version"]
    return {"idempotency_key": uuid4().hex, "expected_version": version}


async def seed(api: httpx.AsyncClient, base: str, accounts: dict[str, str], index: int) -> None:
    """One more of everything the measured routes list."""
    party = (
        await post(
            api,
            base + "/parties",
            {"name": f"Party {index} {uuid4().hex[:6]}", "roles": ["customer", "supplier"]},
        )
    )["id"]
    for kind, control, category in (
        ("invoice", "ar", "income"),
        ("bill", "ap", "cost"),
    ):
        document = await post(
            api,
            base + "/trade-documents",
            {
                **await command(api, base),
                "kind": kind,
                "number": f"{kind}-{index}-{uuid4().hex[:6]}",
                "party_id": party,
                "accounting_date": DAY,
                "due_date": "2026-11-01",
                "control_account_id": accounts[control],
                "lines": [
                    {"account_id": accounts[category], "description": "Work", "amount": "100"}
                ],
            },
        )
        await post(
            api,
            base + "/payments",
            {
                **await command(api, base),
                "kind": "receipt" if kind == "invoice" else "payment",
                "party_id": party,
                "accounting_date": DAY,
                "bank_account_id": accounts["bank"],
                "control_account_id": accounts[control],
                "amount": "40",
                "allocations": [{"document_id": document["id"], "amount": "40"}],
            },
        )
    await post(
        api,
        base + "/journals",
        {
            **await command(api, base),
            "accounting_date": DAY,
            "memo": f"Sale {index}",
            "currency": "USD",
            "lines": [
                {"account_id": accounts["bank"], "debit": "10"},
                {"account_id": accounts["income"], "credit": "10"},
            ],
        },
    )
    content = "date,amount,description,id\n" + "".join(
        f"{DAY},{index + 1}.{row:02d},Deposit {index}-{row},r-{index}-{row}-{uuid4().hex[:6]}\n"
        for row in range(3)
    )
    mapping = {
        "date_column": "date",
        "amount_column": "amount",
        "description_column": "description",
        "external_id_column": "id",
    }
    request = {"account_id": accounts["bank"], "content": content, "mapping": mapping}
    preview = await post(api, base + "/bank-imports/preview", request)
    await post(api, base + "/bank-imports", {**request, "expected_hash": preview["file_hash"]})


def routes(app: Any, prefix: str, accounts: dict[str, str], period: str) -> dict[str, str]:
    values = {
        "as_of": END,
        "start": START,
        "end": END,
        "bank_ids": accounts["bank"],
        "period_id": period,
        "account_id": accounts["bank"],
        "q": "Party",
        "kind": "receivable",
    }
    found: dict[str, str] = {}
    marker = "/businesses/{business_id}"
    for path, operations in app.openapi()["paths"].items():
        operation = operations.get("get")
        if not operation or not path.startswith(prefix + marker) or path.count("{") != 1:
            continue
        query = [
            f"{p['name']}={values[p['name']]}"
            for p in operation.get("parameters", [])
            if p["in"] == "query" and p.get("required") and p["name"] in values
        ]
        name = path.split(marker, 1)[1] or "/"
        found[name] = path + ("?" + "&".join(query) if query else "")
    return found


def records(body: Any) -> int:
    """Largest list anywhere in the response: how much data the route actually showed."""
    if isinstance(body, list):
        return max([len(body), *(records(item) for item in body)])
    if isinstance(body, dict):
        return max([0, *(records(item) for item in body.values())])
    return 0


async def measure(
    api: httpx.AsyncClient, engine: Engine, bid: str, found: dict[str, str]
) -> dict[str, dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}
    for name, template in found.items():
        url = template.replace("{business_id}", bid)
        durations, runs = [], []
        for _ in range(3):
            with statements(engine) as seen:
                began = time.perf_counter()
                reply = await api.get(url)
                durations.append((time.perf_counter() - began) * 1000)
            runs.append(seen)
        # Periodic housekeeping (such as refreshing a session's last-seen time) lands
        # in one call at random; a per-row query appears in every call.
        seen = min(runs, key=len)
        results[name] = {
            "status": reply.status_code,
            "queries": len(seen),
            "ms": round(statistics.median(durations), 1),
            "records": records(reply.json())
            if reply.headers.get("content-type", "").startswith("application/json")
            else 0,
            "repeated": max((seen.count(s) for s in set(seen)), default=0),
        }
    return results


async def test_read_routes_use_a_constant_number_of_queries(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    roomy = database_settings.model_copy(
        update={
            "rate_user_budget": 1_000_000,
            "rate_workspace_budget": 1_000_000,
            "rate_workspace_member_budget": 1_000_000,
        }
    )
    async with accountant_context(client, roomy) as (bid, api):
        base, accounts, _ = await setup(api, bid)
        period = (await api.get(base + "/periods")).json()["items"][0]["id"]
        app = api._transport.app
        found = routes(app, roomy.api_v1_prefix, accounts, period)
        for index in range(SMALL):
            await seed(api, base, accounts, index)
        before = await measure(api, app.state.engine, bid, found)
        for index in range(SMALL, LARGE):
            await seed(api, base, accounts, index)
        after = await measure(api, app.state.engine, bid, found)

    report = {name: {"small": before[name], "large": after[name]} for name in sorted(found)}
    target = os.environ.get("LEDGERPILOT_QUERY_REPORT")
    if target:
        Path(target).write_text(json.dumps(report, indent=1), encoding="utf-8")
    growing = {
        name: (row["small"]["queries"], row["large"]["queries"])
        for name, row in report.items()
        if row["large"]["status"] == 200 and row["large"]["queries"] > row["small"]["queries"]
    }
    assert not growing, "query count grows with data (small, large): " + re.sub(
        r"\s+", " ", json.dumps(growing)
    )
