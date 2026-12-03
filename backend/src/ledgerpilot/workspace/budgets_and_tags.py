"""Project Profitability ranking, Flexible Accounting Tags/Classes, and Budget vs. Actual."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter
from pydantic import Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from ledgerpilot.audit.service import record
from ledgerpilot.identity.dependencies import DB, Identity, Principal
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.schemas import Schema
from ledgerpilot.tenancy.service import authorize, get_business

router = APIRouter(prefix="/businesses/{business_id}", tags=["projects-tags-budgets"])


class TagCreate(Schema):
    category: str = Field(default="class", min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)


class LineTagAssign(Schema):
    journal_line_id: UUID
    tag_id: UUID


class BudgetLineInput(Schema):
    account_id: UUID
    month_index: int = Field(ge=1, le=12)
    amount: str
    project_id: UUID | None = None
    tag_id: UUID | None = None


class BudgetCreate(Schema):
    name: str = Field(min_length=1, max_length=160)
    fiscal_year: int = Field(ge=2000, le=2100)
    status: Literal["draft", "active", "archived"] = "active"
    lines: list[BudgetLineInput] = Field(default_factory=list, max_length=1500)


# --- Project Profitability Ranking ---


@router.get("/projects/profitability")
def projects_profitability_report(
    business_id: UUID,
    identity: Identity,
    db: DB,
    start: date | None = None,
    end: date | None = None,
) -> dict[str, Any]:
    """Rank all projects by Revenue, Cost, Gross Margin, Margin %, and Unbilled Billable Costs."""
    authorize(db, identity, business_id)
    business = get_business(db, business_id)
    today_dt = date.today()
    s = start or date(today_dt.year, 1, 1)
    e = end or today_dt
    if e < s:
        raise DomainError("ERR_DATE", "Choose an ordered date range.", 422)

    proj_rows = (
        db.execute(
            text(
                """
                SELECT p.id, p.name, p.customer_id, pa.name AS customer_name
                FROM app.projects p
                LEFT JOIN app.parties pa
                  ON pa.business_id = p.business_id AND pa.id = p.customer_id
                WHERE p.business_id = :bid
                ORDER BY p.name ASC
                LIMIT 200
                """
            ),
            {"bid": business_id},
        )
        .mappings()
        .all()
    )

    items: list[dict[str, Any]] = []
    tot_inc = Decimal("0.00")
    tot_cost = Decimal("0.00")
    tot_unbilled = Decimal("0.00")

    for pr in proj_rows:
        pid = UUID(str(pr["id"]))
        row = (
            db.execute(
                text(
                    """
                WITH tagged AS (
                    SELECT l.id AS line_id, l.journal_id, l.position, l.debit, l.credit,
                           a.kind, j.accounting_date, t.billable
                    FROM app.project_line_tags t
                    JOIN app.journal_lines l ON l.business_id = t.business_id AND l.id = t.line_id
                    JOIN app.accounts a ON a.business_id = l.business_id AND a.id = l.account_id
                    JOIN app.journals j ON j.business_id = l.business_id AND j.id = l.journal_id
                    WHERE t.business_id = :bid AND t.project_id = :pid AND j.status = 'posted'
                ),
                activity AS (
                    SELECT debit, credit, kind FROM tagged WHERE accounting_date BETWEEN :s AND :e
                    UNION ALL
                    SELECT l.debit, l.credit, t.kind
                    FROM tagged t
                    JOIN app.journals j ON j.business_id = :bid AND j.reversal_of = t.journal_id
                    JOIN app.journal_lines l
                      ON l.business_id = j.business_id
                     AND l.journal_id = j.id
                     AND l.position = t.position
                    WHERE j.status = 'posted' AND j.accounting_date BETWEEN :s AND :e
                ),
                unbilled AS (
                    SELECT COALESCE(sum(t.debit), 0) AS amt
                    FROM tagged t
                    LEFT JOIN app.billable_allocations ba
                      ON ba.business_id = :bid
                     AND ba.source_line_id = t.line_id
                     AND ba.state = 'billed'
                    WHERE t.billable = true AND t.kind = 'expense' AND ba.source_line_id IS NULL
                      AND t.accounting_date BETWEEN :s AND :e
                )
                SELECT
                    COALESCE(sum(credit - debit) FILTER (WHERE kind = 'income'), 0) AS income,
                    COALESCE(sum(debit - credit) FILTER (WHERE kind = 'expense'), 0) AS cost,
                    (SELECT amt FROM unbilled) AS unbilled_cost
                FROM activity
                """
                ),
                {"bid": business_id, "pid": pid, "s": s, "e": e},
            )
            .mappings()
            .one()
        )

        income = Decimal(str(row["income"])).quantize(Decimal("0.01"))
        cost = Decimal(str(row["cost"])).quantize(Decimal("0.01"))
        margin = (income - cost).quantize(Decimal("0.01"))
        margin_pct = (
            ((margin / income) * Decimal("100")).quantize(Decimal("0.1"))
            if income > Decimal("0.00")
            else Decimal("0.0")
        )
        unbilled = Decimal(str(row["unbilled_cost"])).quantize(Decimal("0.01"))

        tot_inc += income
        tot_cost += cost
        tot_unbilled += unbilled
        items.append(
            {
                "project_id": str(pid),
                "project_name": str(pr["name"]),
                "customer_id": str(pr["customer_id"]),
                "customer_name": str(pr["customer_name"] or ""),
                "income": str(income),
                "cost": str(cost),
                "gross_margin": str(margin),
                "margin_pct": str(margin_pct),
                "unbilled_billable_cost": str(unbilled),
            }
        )

    items.sort(key=lambda x: -Decimal(x["gross_margin"]))
    tot_margin = (tot_inc - tot_cost).quantize(Decimal("0.01"))
    return {
        "currency": business.currency,
        "start": s.isoformat(),
        "end": e.isoformat(),
        "totals": {
            "income": str(tot_inc),
            "cost": str(tot_cost),
            "gross_margin": str(tot_margin),
            "unbilled_billable_cost": str(tot_unbilled),
        },
        "items": items,
    }


# --- Flexible Accounting Tags / Classes ---


@router.get("/tags")
def list_tags_endpoint(
    business_id: UUID,
    identity: Identity,
    db: DB,
    category: str | None = None,
) -> dict[str, Any]:
    authorize(db, identity, business_id)
    cat_filter = "AND category = :cat" if category else ""
    params: dict[str, Any] = {"bid": business_id}
    if category:
        params["cat"] = category.strip().lower()
    rows = (
        db.execute(
            text(
                f"""
                SELECT id, category, name, active, created_at
                FROM app.accounting_tags
                WHERE business_id = :bid {cat_filter}
                ORDER BY category ASC, name ASC
                LIMIT 200
                """
            ),
            params,
        )
        .mappings()
        .all()
    )
    return {
        "items": [
            {
                "id": str(r["id"]),
                "category": str(r["category"]),
                "name": str(r["name"]),
                "active": bool(r["active"]),
            }
            for r in rows
        ]
    }


@router.post("/tags", status_code=201)
def create_tag_endpoint(
    business_id: UUID,
    data: TagCreate,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, {"owner", "accountant", "bookkeeper"})
    tid = uuid4()
    row = (
        db.execute(
            text(
                """
                INSERT INTO app.accounting_tags (id, business_id, category, name, active)
                VALUES (:id, :bid, :cat, :name, true)
                ON CONFLICT (business_id, category, name) DO UPDATE SET active = true
                RETURNING id, category, name, active
                """
            ),
            {
                "id": tid,
                "bid": business_id,
                "cat": data.category.strip().lower(),
                "name": data.name.strip(),
            },
        )
        .mappings()
        .one()
    )
    record(db, identity.user.id, "tag.created", business_id, row["id"])
    return {
        "id": str(row["id"]),
        "category": str(row["category"]),
        "name": str(row["name"]),
        "active": bool(row["active"]),
    }


@router.post("/tags/assign", status_code=201)
def assign_line_tag_endpoint(
    business_id: UUID,
    data: LineTagAssign,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, {"owner", "accountant", "bookkeeper"})
    db.execute(
        text(
            """
            INSERT INTO app.journal_line_tags (id, business_id, journal_line_id, tag_id, created_by)
            VALUES (:id, :bid, :lid, :tid, :uid)
            ON CONFLICT (business_id, journal_line_id, tag_id) DO NOTHING
            """
        ),
        {
            "id": uuid4(),
            "bid": business_id,
            "lid": data.journal_line_id,
            "tid": data.tag_id,
            "uid": identity.user.id,
        },
    )
    record(db, identity.user.id, "tag.assigned", business_id, data.journal_line_id)
    return {
        "journal_line_id": str(data.journal_line_id),
        "tag_id": str(data.tag_id),
        "assigned": True,
    }


# --- Budgets & Budget vs. Actual ---


def create_budget(
    db: Session,
    who: Principal,
    bid: UUID,
    data: BudgetCreate,
) -> dict[str, Any]:
    authorize(db, who, bid, {"owner", "accountant"})
    budget_id = uuid4()
    row = (
        db.execute(
            text(
                """
                INSERT INTO app.budgets (id, business_id, name, fiscal_year, status, created_by)
                VALUES (:id, :bid, :name, :fy, :st, :uid)
                RETURNING id, name, fiscal_year, status, created_at
                """
            ),
            {
                "id": budget_id,
                "bid": bid,
                "name": data.name.strip(),
                "fy": data.fiscal_year,
                "st": data.status,
                "uid": who.user.id,
            },
        )
        .mappings()
        .one()
    )
    for ln in data.lines:
        amt = Decimal(str(ln.amount)).quantize(Decimal("0.01"))
        db.execute(
            text(
                """
                INSERT INTO app.budget_lines (
                    id, business_id, budget_id, account_id, month_index, amount, project_id, tag_id
                ) VALUES (
                    :id, :bid, :bgid, :aid, :mi, :amt, :pid, :tid
                )
                ON CONFLICT (business_id, budget_id, account_id, month_index) DO UPDATE SET
                    amount = EXCLUDED.amount,
                    project_id = EXCLUDED.project_id,
                    tag_id = EXCLUDED.tag_id
                """
            ),
            {
                "id": uuid4(),
                "bid": bid,
                "bgid": budget_id,
                "aid": ln.account_id,
                "mi": ln.month_index,
                "amt": amt,
                "pid": ln.project_id,
                "tid": ln.tag_id,
            },
        )
    record(db, who.user.id, "budget.created", bid, budget_id)
    return {
        "id": str(row["id"]),
        "name": str(row["name"]),
        "fiscal_year": int(row["fiscal_year"]),
        "status": str(row["status"]),
        "line_count": len(data.lines),
    }


@router.get("/budgets")
def list_budgets_endpoint(
    business_id: UUID,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id)
    rows = (
        db.execute(
            text(
                """
                SELECT b.id, b.name, b.fiscal_year, b.status, b.created_at,
                       (SELECT count(*) FROM app.budget_lines bl
                        WHERE bl.business_id = b.business_id AND bl.budget_id = b.id) AS line_count,
                       (SELECT COALESCE(sum(bl.amount), 0) FROM app.budget_lines bl
                        WHERE bl.business_id = b.business_id
                          AND bl.budget_id = b.id) AS total_budget
                FROM app.budgets b
                WHERE b.business_id = :bid
                ORDER BY b.fiscal_year DESC, b.created_at DESC
                LIMIT 50
                """
            ),
            {"bid": business_id},
        )
        .mappings()
        .all()
    )
    return {
        "items": [
            {
                "id": str(r["id"]),
                "name": str(r["name"]),
                "fiscal_year": int(r["fiscal_year"]),
                "status": str(r["status"]),
                "line_count": int(r["line_count"] or 0),
                "total_budget": str(Decimal(str(r["total_budget"] or 0)).quantize(Decimal("0.01"))),
            }
            for r in rows
        ]
    }


@router.post("/budgets", status_code=201)
def create_budget_endpoint(
    business_id: UUID,
    data: BudgetCreate,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    return create_budget(db, identity, business_id, data)


@router.get("/reports/budget-vs-actual")
def budget_vs_actual_report(
    business_id: UUID,
    identity: Identity,
    db: DB,
    budget_id: UUID,
    start: date | None = None,
    end: date | None = None,
) -> dict[str, Any]:
    """Compare fiscal-year budget lines against posted GL actuals with monthly trend series."""
    authorize(db, identity, business_id)
    business = get_business(db, business_id)
    budget = (
        db.execute(
            text(
                "SELECT id, name, fiscal_year, status FROM app.budgets "
                "WHERE business_id = :bid AND id = :bgid"
            ),
            {"bid": business_id, "bgid": budget_id},
        )
        .mappings()
        .one_or_none()
    )
    if budget is None:
        raise DomainError("ERR_NOT_FOUND", "Budget not found.", 404)

    fy = int(budget["fiscal_year"])
    s = start or date(fy, 1, 1)
    e = end or date(fy, 12, 31)
    if e < s:
        raise DomainError("ERR_DATE", "Choose an ordered date range.", 422)

    months_in_range = set(range(s.month, e.month + 1)) if s.year == e.year else set(range(1, 13))

    b_lines = (
        db.execute(
            text(
                """
                SELECT bl.account_id, bl.month_index, bl.amount,
                       a.code AS account_code, a.name AS account_name, a.kind AS account_kind
                FROM app.budget_lines bl
                JOIN app.accounts a
                  ON a.business_id = bl.business_id AND a.id = bl.account_id
                WHERE bl.business_id = :bid AND bl.budget_id = :bgid
                """
            ),
            {"bid": business_id, "bgid": budget_id},
        )
        .mappings()
        .all()
    )

    actual_rows = (
        db.execute(
            text(
                """
                SELECT l.account_id,
                       EXTRACT(MONTH FROM j.accounting_date)::int AS month_index,
                       a.code AS account_code, a.name AS account_name, a.kind AS account_kind,
                       COALESCE(sum(l.debit), 0) AS dr,
                       COALESCE(sum(l.credit), 0) AS cr
                FROM app.journal_lines l
                JOIN app.journals j
                  ON j.business_id = l.business_id AND j.id = l.journal_id
                JOIN app.accounts a
                  ON a.business_id = l.business_id AND a.id = l.account_id
                WHERE l.business_id = :bid
                  AND j.status = 'posted'
                  AND a.kind IN ('income', 'expense')
                  AND j.accounting_date BETWEEN :s AND :e
                GROUP BY
                    l.account_id,
                    EXTRACT(MONTH FROM j.accounting_date)::int,
                    a.code,
                    a.name,
                    a.kind
                """
            ),
            {"bid": business_id, "s": s, "e": e},
        )
        .mappings()
        .all()
    )

    acc_meta: dict[str, dict[str, str]] = {}
    budget_by_acc: dict[str, Decimal] = {}
    actual_by_acc: dict[str, Decimal] = {}
    monthly_budget: dict[int, Decimal] = {m: Decimal("0.00") for m in range(1, 13)}
    monthly_actual: dict[int, Decimal] = {m: Decimal("0.00") for m in range(1, 13)}

    for bl in b_lines:
        m = int(bl["month_index"])
        if m not in months_in_range:
            continue
        aid = str(bl["account_id"])
        amt = Decimal(str(bl["amount"])).quantize(Decimal("0.01"))
        acc_meta[aid] = {
            "account_code": str(bl["account_code"]),
            "account_name": str(bl["account_name"]),
            "account_kind": str(bl["account_kind"]),
        }
        budget_by_acc[aid] = (budget_by_acc.get(aid, Decimal("0.00")) + amt).quantize(
            Decimal("0.01")
        )
        signed_amt = amt if bl["account_kind"] == "income" else -amt
        monthly_budget[m] = (monthly_budget[m] + signed_amt).quantize(Decimal("0.01"))

    for ar in actual_rows:
        aid = str(ar["account_id"])
        m = int(ar["month_index"])
        dr = Decimal(str(ar["dr"]))
        cr = Decimal(str(ar["cr"]))
        act = ((cr - dr) if ar["account_kind"] == "income" else (dr - cr)).quantize(Decimal("0.01"))
        acc_meta.setdefault(
            aid,
            {
                "account_code": str(ar["account_code"]),
                "account_name": str(ar["account_name"]),
                "account_kind": str(ar["account_kind"]),
            },
        )
        actual_by_acc[aid] = (actual_by_acc.get(aid, Decimal("0.00")) + act).quantize(
            Decimal("0.01")
        )
        signed_act = act if ar["account_kind"] == "income" else -act
        if 1 <= m <= 12:
            monthly_actual[m] = (monthly_actual[m] + signed_act).quantize(Decimal("0.01"))

    rows_out: list[dict[str, Any]] = []
    tot_budget = Decimal("0.00")
    tot_actual = Decimal("0.00")

    for aid, meta in sorted(
        acc_meta.items(), key=lambda kv: (kv[1]["account_kind"], kv[1]["account_code"])
    ):
        b_amt = budget_by_acc.get(aid, Decimal("0.00"))
        a_amt = actual_by_acc.get(aid, Decimal("0.00"))
        variance = (a_amt - b_amt).quantize(Decimal("0.01"))
        var_pct = (
            ((variance / b_amt) * Decimal("100")).quantize(Decimal("0.1"))
            if b_amt != Decimal("0.00")
            else Decimal("0.0")
        )
        favorable = (variance >= 0) if meta["account_kind"] == "income" else (variance <= 0)
        tot_budget += b_amt if meta["account_kind"] == "income" else -b_amt
        tot_actual += a_amt if meta["account_kind"] == "income" else -a_amt
        rows_out.append(
            {
                "account_id": aid,
                "account_code": meta["account_code"],
                "account_name": meta["account_name"],
                "account_kind": meta["account_kind"],
                "budget": str(b_amt),
                "actual": str(a_amt),
                "variance": str(variance),
                "variance_pct": str(var_pct),
                "favorable": favorable,
            }
        )

    monthly_series = [
        {
            "month_index": m,
            "budget_net": str(monthly_budget[m]),
            "actual_net": str(monthly_actual[m]),
            "variance_net": str((monthly_actual[m] - monthly_budget[m]).quantize(Decimal("0.01"))),
        }
        for m in sorted(months_in_range)
    ]

    return {
        "budget_id": str(budget["id"]),
        "budget_name": str(budget["name"]),
        "fiscal_year": fy,
        "currency": business.currency,
        "start": s.isoformat(),
        "end": e.isoformat(),
        "summary": {
            "net_budget": str(tot_budget.quantize(Decimal("0.01"))),
            "net_actual": str(tot_actual.quantize(Decimal("0.01"))),
            "net_variance": str((tot_actual - tot_budget).quantize(Decimal("0.01"))),
        },
        "rows": rows_out,
        "monthly_trend": monthly_series,
    }
