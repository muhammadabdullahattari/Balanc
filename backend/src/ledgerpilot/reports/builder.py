"""Custom Report Builder + Scheduled Delivery (Strict Allowlist, Zero Raw SQL)."""

from __future__ import annotations

import contextlib
import csv
import io
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Request, Response
from pydantic import Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from ledgerpilot.audit.service import record
from ledgerpilot.config import Settings
from ledgerpilot.identity.dependencies import DB, Identity
from ledgerpilot.identity.mail import enqueue_workspace_email
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.schemas import Schema
from ledgerpilot.tenancy.service import authorize, get_business

DatasetName = Literal["gl_lines", "invoices", "bills", "bank_transactions", "projects", "inventory"]
FilterOp = Literal["eq", "neq", "gt", "gte", "lt", "lte", "contains"]
DatePreset = Literal["this_month", "last_month", "ytd", "last_90d", "all"]

router = APIRouter(prefix="/businesses/{business_id}/saved-reports", tags=["custom-reports"])

# Static allowlisted SQL source and column definitions per dataset (zero user SQL tokens!)
DATASET_CONFIG: dict[DatasetName, dict[str, Any]] = {
    "gl_lines": {
        "from_sql": (
            "app.journal_lines l "
            "JOIN app.journals j ON j.business_id = l.business_id AND j.id = l.journal_id "
            "JOIN app.accounts a ON a.business_id = l.business_id AND a.id = l.account_id"
        ),
        "base_where": "l.business_id = :bid AND j.status = 'posted'",
        "date_col": "j.accounting_date",
        "columns": {
            "accounting_date": ("j.accounting_date", "date"),
            "memo": ("j.memo", "text"),
            "account_code": ("a.code", "text"),
            "account_name": ("a.name", "text"),
            "account_kind": ("a.kind", "text"),
            "source_kind": ("j.source_kind", "text"),
            "debit": ("l.debit", "numeric"),
            "credit": ("l.credit", "numeric"),
        },
        "default_columns": [
            "accounting_date",
            "account_code",
            "account_name",
            "memo",
            "debit",
            "credit",
        ],
    },
    "invoices": {
        "from_sql": (
            "app.trade_documents d "
            "JOIN app.parties p ON p.business_id = d.business_id AND p.id = d.party_id"
        ),
        "base_where": (
            "d.business_id = :bid AND d.kind IN ('invoice', 'sales_receipt', 'customer_credit')"
        ),
        "date_col": "d.accounting_date",
        "columns": {
            "number": ("d.number", "text"),
            "kind": ("d.kind", "text"),
            "customer_name": ("p.name", "text"),
            "accounting_date": ("d.accounting_date", "date"),
            "due_date": ("d.due_date", "date"),
            "total": ("d.total", "numeric"),
            "tax": ("d.tax", "numeric"),
            "disputed": ("d.disputed", "bool"),
        },
        "default_columns": [
            "number",
            "customer_name",
            "accounting_date",
            "due_date",
            "total",
            "tax",
        ],
    },
    "bills": {
        "from_sql": (
            "app.trade_documents d "
            "JOIN app.parties p ON p.business_id = d.business_id AND p.id = d.party_id"
        ),
        "base_where": "d.business_id = :bid AND d.kind IN ('bill', 'vendor_credit')",
        "date_col": "d.accounting_date",
        "columns": {
            "number": ("d.number", "text"),
            "kind": ("d.kind", "text"),
            "supplier_name": ("p.name", "text"),
            "accounting_date": ("d.accounting_date", "date"),
            "due_date": ("d.due_date", "date"),
            "total": ("d.total", "numeric"),
            "tax": ("d.tax", "numeric"),
            "disputed": ("d.disputed", "bool"),
        },
        "default_columns": [
            "number",
            "supplier_name",
            "accounting_date",
            "due_date",
            "total",
            "tax",
        ],
    },
    "bank_transactions": {
        "from_sql": "app.bank_rows br",
        "base_where": "br.business_id = :bid",
        "date_col": "br.accounting_date",
        "columns": {
            "accounting_date": ("br.accounting_date", "date"),
            "description": ("br.description", "text"),
            "amount": ("br.amount", "numeric"),
            "state": ("br.state", "text"),
            "external_id": ("br.external_id", "text"),
        },
        "default_columns": ["accounting_date", "description", "amount", "state"],
    },
    "projects": {
        "from_sql": (
            "app.projects pr "
            "LEFT JOIN app.parties pa ON pa.business_id = pr.business_id AND pa.id = pr.customer_id"
        ),
        "base_where": "pr.business_id = :bid",
        "date_col": None,
        "columns": {
            "project_name": ("pr.name", "text"),
            "customer_name": ("pa.name", "text"),
        },
        "default_columns": ["project_name", "customer_name"],
    },
    "inventory": {
        "from_sql": "app.p4_inventory_items inv",
        "base_where": "inv.business_id = :bid",
        "date_col": None,
        "columns": {
            "sku": ("inv.sku", "text"),
            "name": ("inv.name", "text"),
            "warehouse_location": ("inv.warehouse_location", "text"),
            "costing_method": ("inv.costing_method", "text"),
            "quantity_on_hand": ("inv.quantity_on_hand", "numeric"),
            "unit_cost": ("inv.unit_cost", "numeric"),
            "total_valuation": ("inv.total_valuation", "numeric"),
            "reorder_point": ("inv.reorder_point", "numeric"),
        },
        "default_columns": [
            "sku",
            "name",
            "warehouse_location",
            "quantity_on_hand",
            "unit_cost",
            "total_valuation",
            "reorder_point",
        ],
    },
}


class ReportFilter(Schema):
    column: str = Field(min_length=1, max_length=64)
    op: FilterOp = "eq"
    value: str = Field(max_length=200)


class ReportSpec(Schema):
    columns: list[str] = Field(default_factory=list, max_length=20)
    filters: list[ReportFilter] = Field(default_factory=list, max_length=15)
    group_by: str | None = Field(default=None, max_length=64)
    sort_by: str | None = Field(default=None, max_length=64)
    sort_dir: Literal["asc", "desc"] = "desc"
    date_preset: DatePreset = "ytd"
    start_date: date | None = None
    end_date: date | None = None
    limit: int = Field(default=250, ge=1, le=5000)


class ReportPreviewInput(Schema):
    dataset: DatasetName
    spec: ReportSpec = Field(default_factory=ReportSpec)


class SavedReportCreate(Schema):
    name: str = Field(min_length=1, max_length=160)
    dataset: DatasetName
    spec: ReportSpec = Field(default_factory=ReportSpec)
    schedule_cron: str | None = Field(default=None, max_length=64)
    recipients: list[str] = Field(default_factory=list, max_length=10)
    format: Literal["csv", "json"] = "csv"
    enabled: bool = False


def _resolve_date_bounds(
    spec: ReportSpec, today_dt: date | None = None
) -> tuple[date | None, date | None]:
    ref = today_dt or date.today()
    if spec.start_date or spec.end_date:
        return spec.start_date, spec.end_date
    if spec.date_preset == "this_month":
        return ref.replace(day=1), ref
    if spec.date_preset == "last_month":
        first_this = ref.replace(day=1)
        last_prev = first_this - timedelta(days=1)
        return last_prev.replace(day=1), last_prev
    if spec.date_preset == "ytd":
        return date(ref.year, 1, 1), ref
    if spec.date_preset == "last_90d":
        return ref - timedelta(days=90), ref
    return None, None


def execute_custom_report(
    db: Session,
    bid: UUID,
    dataset: DatasetName,
    spec: ReportSpec,
) -> dict[str, Any]:
    """Compile and execute a strictly allowlisted parameterized custom report query."""
    cfg = DATASET_CONFIG[dataset]
    col_map: dict[str, tuple[str, str]] = cfg["columns"]

    selected_cols = spec.columns or list(cfg["default_columns"])
    for col in selected_cols:
        if col not in col_map:
            raise DomainError(
                "ERR_VALIDATION", f"Column '{col}' is not allowed for dataset '{dataset}'.", 422
            )

    where_clauses = [cfg["base_where"]]
    params: dict[str, Any] = {"bid": bid}

    date_col = cfg["date_col"]
    start_dt, end_dt = _resolve_date_bounds(spec)
    if date_col and start_dt:
        where_clauses.append(f"{date_col} >= :start_dt")
        params["start_dt"] = start_dt
    if date_col and end_dt:
        where_clauses.append(f"{date_col} <= :end_dt")
        params["end_dt"] = end_dt

    op_sql_map = {
        "eq": "=",
        "neq": "<>",
        "gt": ">",
        "gte": ">=",
        "lt": "<",
        "lte": "<=",
    }
    for idx, flt in enumerate(spec.filters):
        if flt.column not in col_map:
            raise DomainError(
                "ERR_VALIDATION", f"Filter column '{flt.column}' is not allowed.", 422
            )
        expr, kind = col_map[flt.column]
        pname = f"fp_{idx}"
        if flt.op == "contains":
            where_clauses.append(f"CAST({expr} AS text) ILIKE :{pname}")
            params[pname] = f"%{flt.value}%"
        else:
            sql_op = op_sql_map[flt.op]
            if kind == "numeric":
                try:
                    params[pname] = Decimal(flt.value)
                except Exception as exc:
                    raise DomainError(
                        "ERR_VALIDATION", f"Numeric filter value required for {flt.column}.", 422
                    ) from exc
            elif kind == "bool":
                params[pname] = flt.value.strip().lower() in {"true", "1", "yes"}
            else:
                params[pname] = flt.value
            where_clauses.append(f"{expr} {sql_op} :{pname}")

    where_sql = " AND ".join(where_clauses)
    row_cap = min(max(1, spec.limit), 5000)
    params["row_cap"] = row_cap

    if spec.group_by:
        if spec.group_by not in col_map:
            raise DomainError(
                "ERR_VALIDATION", f"Group-by column '{spec.group_by}' is not allowed.", 422
            )
        g_expr, _ = col_map[spec.group_by]
        agg_parts = [f"{g_expr} AS {spec.group_by}", "count(*)::int AS row_count"]
        out_cols = [spec.group_by, "row_count"]
        for col in selected_cols:
            if col == spec.group_by:
                continue
            expr, kind = col_map[col]
            if kind == "numeric":
                agg_parts.append(f"COALESCE(sum({expr}), 0) AS {col}")
                out_cols.append(col)
        order_col = spec.sort_by if spec.sort_by in out_cols else "row_count"
        order_dir = "ASC" if spec.sort_dir == "asc" else "DESC"
        sql = (
            f"SELECT {', '.join(agg_parts)} "
            f"FROM {cfg['from_sql']} "
            f"WHERE {where_sql} "
            f"GROUP BY {g_expr} "
            f"ORDER BY {order_col} {order_dir} "
            f"LIMIT :row_cap"
        )
    else:
        select_parts = [f"{col_map[c][0]} AS {c}" for c in selected_cols]
        out_cols = list(selected_cols)
        sort_col = spec.sort_by if (spec.sort_by and spec.sort_by in col_map) else selected_cols[0]
        sort_expr = col_map[sort_col][0]
        order_dir = "ASC" if spec.sort_dir == "asc" else "DESC"
        sql = (
            f"SELECT {', '.join(select_parts)} "
            f"FROM {cfg['from_sql']} "
            f"WHERE {where_sql} "
            f"ORDER BY {sort_expr} {order_dir} "
            f"LIMIT :row_cap"
        )

    raw_rows = db.execute(text(sql), params).mappings().all()
    rows_out: list[dict[str, Any]] = []
    for r in raw_rows:
        item: dict[str, Any] = {}
        for c in out_cols:
            val = r[c]
            if isinstance(val, Decimal):
                item[c] = str(val.quantize(Decimal("0.01")))
            elif hasattr(val, "isoformat"):
                item[c] = val.isoformat()
            else:
                item[c] = val
        rows_out.append(item)

    return {
        "dataset": dataset,
        "columns": out_cols,
        "row_count": len(rows_out),
        "truncated": len(rows_out) >= row_cap,
        "rows": rows_out,
    }


def render_report_csv(report: dict[str, Any]) -> str:
    buf = io.StringIO()
    cols = report["columns"]
    writer = csv.writer(buf)
    writer.writerow(cols)
    for row in report["rows"]:
        safe: list[str] = []
        for c in cols:
            s = "" if row.get(c) is None else str(row.get(c))
            if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
                s = "'" + s
            safe.append(s)
        writer.writerow(safe)
    return buf.getvalue()


def run_scheduled_reports(
    db: Session,
    settings: Settings,
    bid: UUID,
    actor_id: UUID,
    as_of: date,
) -> tuple[int, dict[str, Any]]:
    """Execute due saved reports for a workspace and email digests via encrypted outbox."""
    business = get_business(db, bid)
    rows = (
        db.execute(
            text(
                """
                SELECT * FROM app.saved_reports
                WHERE business_id = :bid
                  AND enabled = true
                  AND (next_run_at IS NULL OR next_run_at <= now())
                ORDER BY created_at ASC
                LIMIT 20
                """
            ),
            {"bid": bid},
        )
        .mappings()
        .all()
    )
    sent = 0
    for r in rows:
        spec_raw = r["spec"] if isinstance(r["spec"], dict) else json.loads(r["spec"] or "{}")
        spec = ReportSpec.model_validate(spec_raw)
        result = execute_custom_report(db, bid, r["dataset"], spec)
        csv_preview = render_report_csv(result)[:4000]
        recipients = list(r["recipients"] or [])
        for email in recipients:
            ok, _prov, _errs, _jid = enqueue_workspace_email(
                db,
                settings,
                business_id=bid,
                actor_id=actor_id,
                recipient=str(email),
                subject=f"[{business.name}] Scheduled report: {r['name']} ({as_of.isoformat()})",
                body_text=(
                    f"Scheduled Report: {r['name']} (Dataset: {r['dataset']})\n"
                    f"Rows: {result['row_count']}\n\n{csv_preview}"
                ),
                tag="scheduled_report",
                idempotency_key=f"saved-rep:{r['id']}:{as_of.isoformat()}:{email}",
                prefer_sync=True,
            )
            if ok:
                sent += 1
        db.execute(
            text(
                """
                UPDATE app.saved_reports
                SET last_run_at = now(),
                    next_run_at = now() + interval '7 days'
                WHERE business_id = :bid AND id = :rid
                """
            ),
            {"bid": bid, "rid": r["id"]},
        )
    return sent, {"as_of": as_of.isoformat(), "reports_run": len(rows), "emails_queued": sent}


@router.get("/schema")
def report_builder_schema(business_id: UUID, identity: Identity, db: DB) -> dict[str, Any]:
    authorize(db, identity, business_id)
    return {
        "datasets": {
            ds: {
                "columns": [{"name": col, "type": meta[1]} for col, meta in cfg["columns"].items()],
                "default_columns": cfg["default_columns"],
                "supports_date_range": cfg["date_col"] is not None,
            }
            for ds, cfg in DATASET_CONFIG.items()
        }
    }


@router.post("/preview")
def preview_custom_report(
    business_id: UUID,
    data: ReportPreviewInput,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id)
    return execute_custom_report(db, business_id, data.dataset, data.spec)


@router.get("")
def list_saved_reports(business_id: UUID, identity: Identity, db: DB) -> dict[str, Any]:
    authorize(db, identity, business_id)
    rows = (
        db.execute(
            text(
                """
                SELECT id, name, dataset, spec, schedule_cron, recipients, format,
                       enabled, next_run_at, last_run_at, created_at
                FROM app.saved_reports
                WHERE business_id = :bid
                ORDER BY created_at DESC
                LIMIT 100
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
                "dataset": str(r["dataset"]),
                "spec": r["spec"] if isinstance(r["spec"], dict) else json.loads(r["spec"] or "{}"),
                "schedule_cron": r["schedule_cron"],
                "recipients": list(r["recipients"] or []),
                "format": str(r["format"]),
                "enabled": bool(r["enabled"]),
                "next_run_at": r["next_run_at"].isoformat() if r["next_run_at"] else None,
                "last_run_at": r["last_run_at"].isoformat() if r["last_run_at"] else None,
            }
            for r in rows
        ]
    }


@router.post("", status_code=201)
def create_saved_report(
    business_id: UUID,
    data: SavedReportCreate,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, {"owner", "accountant", "bookkeeper"})
    business = get_business(db, business_id)
    # Validate spec immediately
    execute_custom_report(db, business_id, data.dataset, data.spec)

    rid = uuid4()
    next_run = (datetime.now(UTC) + timedelta(days=1)) if data.enabled else None
    row = (
        db.execute(
            text(
                """
                INSERT INTO app.saved_reports (
                    id, business_id, name, dataset, spec, schedule_cron,
                    recipients, format, enabled, next_run_at, created_by
                ) VALUES (
                    :id, :bid, :name, :ds, CAST(:spec AS jsonb), :cron,
                    CAST(:rec AS text[]), :fmt, :en, :nxt, :uid
                )
                RETURNING id, name, dataset, spec, schedule_cron,
                          recipients, format, enabled, next_run_at
                """
            ),
            {
                "id": rid,
                "bid": business_id,
                "name": data.name.strip(),
                "ds": data.dataset,
                "spec": json.dumps(data.spec.model_dump(mode="json")),
                "cron": data.schedule_cron,
                "rec": [e.strip() for e in data.recipients if e.strip()],
                "fmt": data.format,
                "en": data.enabled,
                "nxt": next_run,
                "uid": identity.user.id,
            },
        )
        .mappings()
        .one()
    )
    if data.enabled:
        from ledgerpilot.jobs.scheduler import upsert_scheduled_job

        with contextlib.suppress(Exception), db.begin_nested():
            upsert_scheduled_job(
                db,
                business_id=business_id,
                actor_id=identity.user.id,
                job_kind="scheduled_reports",
                timezone=business.timezone,
                enabled=True,
            )
    record(db, identity.user.id, "saved_report.created", business_id, rid)
    return {
        "id": str(row["id"]),
        "name": str(row["name"]),
        "dataset": str(row["dataset"]),
        "spec": row["spec"],
        "schedule_cron": row["schedule_cron"],
        "recipients": list(row["recipients"] or []),
        "format": str(row["format"]),
        "enabled": bool(row["enabled"]),
        "next_run_at": row["next_run_at"].isoformat() if row["next_run_at"] else None,
    }


@router.post("/{report_id}/run")
def run_saved_report_endpoint(
    business_id: UUID,
    report_id: UUID,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id)
    row = (
        db.execute(
            text("SELECT * FROM app.saved_reports WHERE business_id = :bid AND id = :rid"),
            {"bid": business_id, "rid": report_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise DomainError("ERR_NOT_FOUND", "Saved report not found.", 404)
    spec_raw = row["spec"] if isinstance(row["spec"], dict) else json.loads(row["spec"] or "{}")
    return execute_custom_report(
        db, business_id, row["dataset"], ReportSpec.model_validate(spec_raw)
    )


@router.get(
    "/{report_id}/export.csv",
    response_class=Response,
    responses={200: {"content": {"text/csv": {"schema": {"type": "string"}}}}},
)
def export_saved_report_csv(
    business_id: UUID,
    report_id: UUID,
    request: Request,
    identity: Identity,
    db: DB,
) -> Response:
    _ = request
    result = run_saved_report_endpoint(business_id, report_id, identity, db)
    csv_text = render_report_csv(result)
    return Response(
        csv_text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="custom-report-{str(report_id)[:8]}.csv"',
            "Cache-Control": "no-store",
        },
    )
