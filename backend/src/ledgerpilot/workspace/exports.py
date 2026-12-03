"""Bounded private evidence pack with relative paths and a signed hash manifest."""

import hashlib
import html
import io
import json
import logging
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.encoders import jsonable_encoder
from sqlalchemy import Select, Text, cast, func, select, text
from sqlalchemy.orm import Session

from ledgerpilot.accounting.models import Journal
from ledgerpilot.banking.models import BankRule, Statement
from ledgerpilot.config import Settings
from ledgerpilot.documents import storage
from ledgerpilot.identity.dependencies import Principal
from ledgerpilot.reports import service as reports
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.query_limits import bounded_scalars as limited_scalars
from ledgerpilot.shared.telemetry import emit
from ledgerpilot.tenancy.service import get_business
from ledgerpilot.trade.models import TradeDocument
from ledgerpilot.workspace.models import (
    DocumentIdentity,
    Evidence,
    EvidenceLink,
    EvidenceNote,
    OpeningCashPolicy,
    OpeningCorrection,
    OpeningItem,
)
from ledgerpilot.workspace.service import journal_csv


def bounded_scalars[T](db: Session, query: Select[T]) -> list[T]:
    # Reject oversized JSON/text metadata in SQL before constructing ORM objects.
    rows = query.limit(10001).subquery()
    size = db.scalar(select(func.sum(func.octet_length(cast(rows.table_valued(), Text))))) or 0
    if size > 10 * 1024 * 1024:
        raise DomainError("ERR_QUOTA", "Narrow the pack metadata to at most 10 MiB.", 413)
    return limited_scalars(db, query)


def signing_key(settings: Settings) -> Ed25519PrivateKey:
    if settings.export_signing_private_key is None:
        raise DomainError("ERR_EXPORT_UNAVAILABLE", "Export signing is not configured.", 503)
    return Ed25519PrivateKey.from_private_bytes(
        bytes.fromhex(settings.export_signing_private_key.get_secret_value())
    )


def public_key(settings: Settings) -> dict[str, str]:
    key = signing_key(settings).public_key()
    raw = key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return {
        "algorithm": "Ed25519",
        "public_key_hex": raw.hex(),
        "sha256_fingerprint": hashlib.sha256(raw).hexdigest(),
    }


def quarter_bounds(quarter: str) -> tuple[date, date]:
    """Convert 'YYYY-Q1'..'YYYY-Q4' into exact inclusive calendar quarter start/end dates."""
    year_str, q_str = quarter.strip().upper().split("-Q")
    year = int(year_str)
    q_num = int(q_str)
    if q_num == 1:
        return date(year, 1, 1), date(year, 3, 31)
    if q_num == 2:
        return date(year, 4, 1), date(year, 6, 30)
    if q_num == 3:
        return date(year, 7, 1), date(year, 9, 30)
    if q_num == 4:
        return date(year, 10, 1), date(year, 12, 31)
    raise DomainError("ERR_VALIDATION", "Quarter must be Q1 through Q4.", 422)


def quarter_evidence_rows(
    db: Session,
    bid: UUID,
    journal_ids: list[UUID],
    start: date,
    end: date,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Line-level evidence links and AI runs for the journals this pack covers."""
    evidence_rows: list[dict[str, Any]] = []
    if journal_ids:
        evidence_rows = [
            dict(row)
            for row in db.execute(
                text(
                    """
                    SELECT e.id, e.journal_id, l.position AS line_position, e.journal_line_id,
                           e.evidence_id, e.page, e.region, e.model_version, e.extraction_field,
                           e.approved_by, e.created_at
                    FROM app.journal_line_evidence e
                    LEFT JOIN app.journal_lines l
                      ON l.business_id = e.business_id AND l.id = e.journal_line_id
                    WHERE e.business_id = :bid AND e.journal_id = ANY(CAST(:jids AS uuid[]))
                    ORDER BY e.created_at ASC
                    LIMIT 5000
                    """
                ),
                {"bid": bid, "jids": [str(j) for j in journal_ids]},
            )
            .mappings()
            .all()
        ]
    ai_rows = [
        dict(row)
        for row in db.execute(
            text(
                """
                SELECT id, feature_id, model_name, prompt_version, status,
                       confidence_score, approval_state, approved_by, created_at
                FROM app.ai_runs
                WHERE business_id = :bid AND created_at >= :start AND created_at < :after_end
                ORDER BY created_at DESC
                LIMIT 1000
                """
            ),
            {"bid": bid, "start": start, "after_end": end + timedelta(days=1)},
        )
        .mappings()
        .all()
    ]
    return evidence_rows, ai_rows


def pack(
    db: Session,
    settings: Settings,
    bid: UUID,
    start: date,
    end: date,
    who: Principal,
    *,
    full_quarter: bool = False,
    quarter: str | None = None,
) -> bytes:
    from ledgerpilot.workspace.service import save_report

    max_files = 2500 if full_quarter else 20
    max_evidence_bytes = (250 * 1024 * 1024) if full_quarter else (5 * 1024 * 1024)
    max_pack_bytes = (300 * 1024 * 1024) if full_quarter else (10 * 1024 * 1024)

    journal_ids = list(
        bounded_scalars(
            db,
            select(Journal.id)
            .where(
                Journal.business_id == bid,
                Journal.status == "posted",
                Journal.accounting_date >= start,
                Journal.accounting_date <= end,
            )
            .limit(10001),
        )
    )
    if len(journal_ids) > 10000:
        raise DomainError("ERR_QUOTA", "Narrow the evidence pack to at most 10,000 journals.", 413)
    documents = list(
        bounded_scalars(
            db,
            select(TradeDocument.id).where(
                TradeDocument.business_id == bid, TradeDocument.journal_id.in_(journal_ids)
            ),
        )
    )
    links = list(
        bounded_scalars(
            db,
            select(EvidenceLink.evidence_id).where(
                EvidenceLink.business_id == bid,
                EvidenceLink.resource_id.in_([*journal_ids, *documents]),
            ),
        )
    )
    statements = list(
        bounded_scalars(
            db,
            select(Statement).where(
                Statement.business_id == bid, Statement.as_of >= start, Statement.as_of <= end
            ),
        )
    )
    links += [s.evidence_id for s in statements]
    evidence = list(
        bounded_scalars(
            db, select(Evidence).where(Evidence.business_id == bid, Evidence.id.in_(set(links)))
        )
    )
    if len(evidence) > max_files or sum(e.size for e in evidence) > max_evidence_bytes:
        ev_mib = max_evidence_bytes // (1024 * 1024)
        raise DomainError(
            "ERR_QUOTA",
            f"The evidence pack supports at most {max_files} files / {ev_mib} MiB. Narrow dates.",
            413,
        )
    if any(e.status not in {"clean", "unsupported", "extracted"} for e in evidence):
        raise DomainError(
            "ERR_EVIDENCE_QUARANTINED", "Selected evidence has not passed scanning.", 409
        )

    pack_mib = max_pack_bytes // (1024 * 1024)

    class BudgetFiles(dict[str, bytes]):
        size = 0

        def __setitem__(self, name: str, body: bytes) -> None:
            next_size = self.size - len(self.get(name, b"")) + len(body)
            if next_size > max_pack_bytes:
                raise DomainError("ERR_QUOTA", f"Narrow the pack to at most {pack_mib} MiB.", 413)
            super().__setitem__(name, body)
            self.size = next_size

    files = BudgetFiles()
    files["journals.csv"] = journal_csv(db, bid, start, end).encode("utf-8")

    def add_json(name: str, value: Any) -> None:
        output = io.BytesIO()
        for chunk in json.JSONEncoder(sort_keys=True, indent=2).iterencode(jsonable_encoder(value)):
            encoded = chunk.encode()
            if files.size + output.tell() + len(encoded) > max_pack_bytes:
                raise DomainError("ERR_QUOTA", f"Narrow the pack to at most {pack_mib} MiB.", 413)
            output.write(encoded)
        files[name] = output.getvalue()

    add_json(
        "opening-balances.json",
        [
            {
                **{
                    k: getattr(r, k)
                    for k in (
                        "id",
                        "kind",
                        "party_id",
                        "reference",
                        "original_date",
                        "due_date",
                        "cutover_date",
                        "equity_account_id",
                        "document_id",
                        "loan_movement_id",
                        "reviewed_by",
                        "review_reason",
                    )
                },
                "amount": str(r.amount),
            }
            for r in bounded_scalars(
                db,
                select(OpeningItem)
                .where(OpeningItem.business_id == bid, OpeningItem.cutover_date <= end)
                .order_by(OpeningItem.id),
            )
        ],
    )

    add_json(
        "opening-corrections.json",
        [
            {
                **{
                    k: getattr(r, k)
                    for k in (
                        "id",
                        "opening_id",
                        "accounting_date",
                        "document_id",
                        "loan_movement_id",
                        "journal_id",
                        "reason",
                        "reviewed_by",
                    )
                },
                "delta": str(r.delta),
            }
            for r in bounded_scalars(
                db,
                select(OpeningCorrection).where(
                    OpeningCorrection.business_id == bid, OpeningCorrection.accounting_date <= end
                ),
            )
        ],
    )
    add_json(
        "opening-cash-policies.json",
        [
            {
                k: getattr(r, k)
                for k in (
                    "id",
                    "opening_id",
                    "treatment",
                    "tax_treatment",
                    "components",
                    "reason",
                    "evidence_id",
                    "reviewed_by",
                )
            }
            for r in bounded_scalars(
                db, select(OpeningCashPolicy).where(OpeningCashPolicy.business_id == bid)
            )
        ],
    )
    add_json(
        "reports/profit-loss.json",
        save_report(db, who, bid, reports.financial(db, bid, start, end, "accrual", "profit-loss")),
    )
    add_json(
        "reports/balance-sheet.json",
        save_report(
            db, who, bid, reports.financial(db, bid, start, end, "accrual", "balance-sheet")
        ),
    )
    add_json("reports/controls.json", save_report(db, who, bid, reports.controls(db, bid, end)))
    add_json(
        "reports/tax-support.json",
        save_report(db, who, bid, reports.tax_support(db, bid, start, end)),
    )
    add_json(
        "statements.json",
        [
            {
                "id": str(s.id),
                "as_of": s.as_of,
                "account_id": str(s.account_id),
                "closing_balance": str(s.closing_balance),
                "ledger_balance": str(s.ledger_balance),
                "outstanding": s.outstanding,
                "reviewer_id": str(s.reviewer_id),
                "evidence_id": str(s.evidence_id),
            }
            for s in statements
        ],
    )
    add_json(
        "posting-provenance.json",
        [
            {
                k: getattr(j, k)
                for k in (
                    "id",
                    "accounting_date",
                    "source_kind",
                    "source_id",
                    "approved_by",
                    "posted_at",
                    "period_id",
                    "policy_id",
                    "operation_key",
                    "book",
                )
            }
            for j in bounded_scalars(
                db, select(Journal).where(Journal.business_id == bid, Journal.id.in_(journal_ids))
            )
        ],
    )
    add_json(
        "rules.json",
        [
            {
                k: getattr(r, k)
                for k in (
                    "id",
                    "name",
                    "contains",
                    "account_id",
                    "version",
                    "active",
                    "history",
                )
            }
            for r in bounded_scalars(
                db, select(BankRule).where(BankRule.business_id == bid).limit(201)
            )
        ],
    )
    notes = list(
        bounded_scalars(
            db,
            select(EvidenceNote)
            .where(
                EvidenceNote.business_id == bid,
                EvidenceNote.evidence_id.in_([e.id for e in evidence]),
            )
            .limit(201),
        )
    )
    if len(notes) > 200:
        raise DomainError("ERR_QUOTA", "Narrow the pack to at most 200 evidence annotations.", 413)
    add_json(
        "evidence-notes.json",
        [
            {
                k: getattr(n, k)
                for k in (
                    "id",
                    "evidence_id",
                    "note",
                    "fields",
                    "created_by",
                    "created_at",
                )
            }
            for n in notes
        ],
    )
    add_json(
        "evidence-identities.json",
        [
            {
                **{
                    k: getattr(r, k)
                    for k in (
                        "id",
                        "evidence_id",
                        "supplier",
                        "normalized_supplier",
                        "document_date",
                        "currency",
                        "version",
                        "reason",
                        "reviewed_by",
                    )
                },
                "total": str(r.total),
            }
            for r in bounded_scalars(
                db,
                select(DocumentIdentity)
                .where(
                    DocumentIdentity.business_id == bid,
                    DocumentIdentity.evidence_id.in_([e.id for e in evidence]),
                )
                .order_by(DocumentIdentity.evidence_id, DocumentIdentity.version),
            )
        ],
    )
    index = []
    for item in evidence:
        # Generated filenames keep original untrusted names out of archive paths.
        name = f"evidence/{item.id}{Path(item.filename).suffix.lower()}"
        try:
            files[name] = storage.get(settings, item.object_key, item.content_hash)
        except DomainError as error:
            emit(
                "export.evidence_failed",
                level=logging.ERROR,
                error=error,
                code=error.code,
                resource_id=item.id,
                business_id=bid,
            )
            raise
        index.append(f'<li><a href="{name}">{html.escape(item.filename)}</a></li>')
    files["index.html"] = (
        '<!doctype html><meta charset="utf-8"><title>LedgerPilot evidence pack</title>'
        "<h1>LedgerPilot evidence pack</h1>"
        "<p>Hashes evidence integrity, not truth of source content.</p>"
        "<p>Compare the public-key fingerprint with the authenticated verification-key endpoint "
        "before trusting the signature. Local report JSON and journals CSV are included.</p><ul>"
        + "".join(index)
        + "</ul>"
    ).encode()
    if full_quarter:
        # A failure here must stop the pack: a signed archive containing an empty
        # file would assert that no evidence exists.
        line_ev_rows, ai_run_rows = quarter_evidence_rows(db, bid, journal_ids, start, end)
        add_json("journal-line-evidence.json", line_ev_rows)
        add_json("ai-audit-trail.json", ai_run_rows)
        from ledgerpilot.workspace.workpapers import build_workpapers_xlsx

        files["workpapers.xlsx"] = build_workpapers_xlsx(
            business_name=get_business(db, bid).name,
            period_start=start,
            period_end=end,
        )

    manifest_doc: dict[str, Any] = {
        "business_id": str(bid),
        "start": start,
        "end": end,
        "files": {
            name: {"sha256": hashlib.sha256(body).hexdigest(), "size": len(body)}
            for name, body in sorted(files.items())
        },
        "verification_key": public_key(settings),
    }
    if quarter:
        manifest_doc["quarter"] = quarter
    add_json("manifest.json", manifest_doc)
    files["manifest.sig"] = signing_key(settings).sign(files["manifest.json"])
    if sum(len(body) for body in files.values()) > max_pack_bytes:
        raise DomainError(
            "ERR_QUOTA", "Pilot evidence packs are capped at 10 MiB before compression.", 413
        )
    output = io.BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for name, body in files.items():
            archive.writestr(name, body)
    return output.getvalue()


def _csv_bytes(headers: list[str], rows: list[list[Any]]) -> bytes:
    import csv

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for row in rows:
        safe_row: list[str] = []
        for val in row:
            s = "" if val is None else str(val)
            if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
                s = "'" + s
            safe_row.append(s)
        writer.writerow(safe_row)
    return buf.getvalue().encode("utf-8")


def build_full_workspace_archive(
    db: Session,
    settings: Settings,
    bid: UUID,
    actor_id: UUID,
    *,
    include_evidence: bool = True,
) -> tuple[bytes, dict[str, Any]]:
    """Build a complete No-Lock-In signed workspace archive (CSV + JSON + optional evidence)."""
    from datetime import UTC, datetime

    business = get_business(db, bid)
    today_dt = date.today()
    start_dt = date(2000, 1, 1)
    files: dict[str, bytes] = {}

    # 1. Chart of accounts
    coa_rows = (
        db.execute(
            text(
                """
            SELECT id, code, name, kind, control, active, version
            FROM app.accounts
            WHERE business_id = :bid
            ORDER BY code ASC
            LIMIT 5000
            """
            ),
            {"bid": bid},
        )
        .mappings()
        .all()
    )
    files["chart_of_accounts.csv"] = _csv_bytes(
        ["id", "code", "name", "kind", "control", "active", "version"],
        [
            [r["id"], r["code"], r["name"], r["kind"], r["control"], r["active"], r["version"]]
            for r in coa_rows
        ],
    )

    # 2. General ledger & Journals JSON
    gl_rows = (
        db.execute(
            text(
                """
            SELECT j.id AS journal_id, j.accounting_date, j.memo, j.status, j.source_kind,
                   a.code AS account_code, a.name AS account_name, l.position, l.debit, l.credit
            FROM app.journal_lines l
            JOIN app.journals j ON j.business_id = l.business_id AND j.id = l.journal_id
            JOIN app.accounts a ON a.business_id = l.business_id AND a.id = l.account_id
            WHERE l.business_id = :bid
            ORDER BY j.accounting_date ASC, j.id ASC, l.position ASC
            LIMIT 50000
            """
            ),
            {"bid": bid},
        )
        .mappings()
        .all()
    )
    files["general_ledger.csv"] = _csv_bytes(
        [
            "journal_id",
            "accounting_date",
            "memo",
            "status",
            "source_kind",
            "account_code",
            "account_name",
            "position",
            "debit",
            "credit",
        ],
        [
            [
                r["journal_id"],
                r["accounting_date"],
                r["memo"],
                r["status"],
                r["source_kind"],
                r["account_code"],
                r["account_name"],
                r["position"],
                r["debit"],
                r["credit"],
            ]
            for r in gl_rows
        ],
    )
    journal_rows = (
        db.execute(
            text(
                """
            SELECT id, accounting_date, memo, status, source_kind, source_id, posted_at
            FROM app.journals
            WHERE business_id = :bid
            ORDER BY accounting_date ASC, id ASC
            LIMIT 20000
            """
            ),
            {"bid": bid},
        )
        .mappings()
        .all()
    )
    files["journals.json"] = json.dumps(
        jsonable_encoder([dict(r) for r in journal_rows]), sort_keys=True, indent=2
    ).encode("utf-8")

    # 3. Parties
    party_rows = (
        db.execute(
            text(
                """
            SELECT id, name, email, roles, active
            FROM app.parties
            WHERE business_id = :bid
            ORDER BY name ASC
            LIMIT 5000
            """
            ),
            {"bid": bid},
        )
        .mappings()
        .all()
    )
    files["parties.csv"] = _csv_bytes(
        ["id", "name", "email", "roles", "active"],
        [[r["id"], r["name"], r["email"], json.dumps(r["roles"]), r["active"]] for r in party_rows],
    )

    # 4. Trade documents
    doc_rows = (
        db.execute(
            text(
                """
            SELECT id, kind, number, party_id, accounting_date, due_date, total, tax, disputed
            FROM app.trade_documents
            WHERE business_id = :bid
            ORDER BY accounting_date ASC, id ASC
            LIMIT 20000
            """
            ),
            {"bid": bid},
        )
        .mappings()
        .all()
    )
    files["trade_documents.csv"] = _csv_bytes(
        [
            "id",
            "kind",
            "number",
            "party_id",
            "accounting_date",
            "due_date",
            "total",
            "tax",
            "disputed",
        ],
        [
            [
                r["id"],
                r["kind"],
                r["number"],
                r["party_id"],
                r["accounting_date"],
                r["due_date"],
                r["total"],
                r["tax"],
                r["disputed"],
            ]
            for r in doc_rows
        ],
    )

    # 5. Payments
    pay_rows = (
        db.execute(
            text(
                """
            SELECT id, kind, party_id, accounting_date, bank_account_id,
                   control_account_id, total, fee_amount
            FROM app.payments
            WHERE business_id = :bid
            ORDER BY accounting_date ASC, id ASC
            LIMIT 20000
            """
            ),
            {"bid": bid},
        )
        .mappings()
        .all()
    )
    files["payments.csv"] = _csv_bytes(
        [
            "id",
            "kind",
            "party_id",
            "accounting_date",
            "bank_account_id",
            "control_account_id",
            "total",
            "fee_amount",
        ],
        [
            [
                r["id"],
                r["kind"],
                r["party_id"],
                r["accounting_date"],
                r["bank_account_id"],
                r["control_account_id"],
                r["total"],
                r["fee_amount"],
            ]
            for r in pay_rows
        ],
    )

    # 6. Bank transactions
    bank_rows = (
        db.execute(
            text(
                """
            SELECT id, accounting_date, description, amount, state, external_id
            FROM app.bank_rows
            WHERE business_id = :bid
            ORDER BY accounting_date ASC, id ASC
            LIMIT 30000
            """
            ),
            {"bid": bid},
        )
        .mappings()
        .all()
    )
    files["bank_transactions.csv"] = _csv_bytes(
        ["id", "accounting_date", "description", "amount", "state", "external_id"],
        [
            [
                r["id"],
                r["accounting_date"],
                r["description"],
                r["amount"],
                r["state"],
                r["external_id"],
            ]
            for r in bank_rows
        ],
    )

    # 7. Estimates (if table present)
    try:
        with db.begin_nested():
            est_rows = (
                db.execute(
                    text(
                        """
                    SELECT id, number, customer_id, issue_date, expiry_date,
                           status, currency, subtotal, tax, total
                    FROM app.estimates
                    WHERE business_id = :bid
                    ORDER BY issue_date ASC
                    LIMIT 10000
                    """
                    ),
                    {"bid": bid},
                )
                .mappings()
                .all()
            )
    except Exception:
        est_rows = []
    files["estimates.csv"] = _csv_bytes(
        [
            "id",
            "number",
            "customer_id",
            "issue_date",
            "expiry_date",
            "status",
            "currency",
            "subtotal",
            "tax",
            "total",
        ],
        [
            [
                r["id"],
                r["number"],
                r["customer_id"],
                r["issue_date"],
                r["expiry_date"],
                r["status"],
                r["currency"],
                r["subtotal"],
                r["tax"],
                r["total"],
            ]
            for r in est_rows
        ],
    )

    # 8. Financial reports (Trial Balance, P&L, Balance Sheet)
    bal_map = reports.balances(db, bid, today_dt)
    tb_csv_rows: list[list[Any]] = []
    for r in coa_rows:
        bal = bal_map.get(UUID(str(r["id"])), Decimal("0.00"))
        dr = bal if bal > Decimal("0.00") else Decimal("0.00")
        cr = abs(bal) if bal < Decimal("0.00") else Decimal("0.00")
        tb_csv_rows.append([r["code"], r["name"], r["kind"], str(dr), str(cr)])
    files["reports/trial_balance.csv"] = _csv_bytes(
        ["account_code", "account_name", "kind", "debit", "credit"],
        tb_csv_rows,
    )
    pnl = reports.financial(db, bid, start_dt, today_dt, "accrual", "profit-loss")
    pnl_rows = pnl.get("items") or pnl.get("rows") or pnl.get("lines") or []
    files["reports/profit_loss.csv"] = _csv_bytes(
        ["section", "account_code", "account_name", "amount"],
        [
            [
                r.get("section") or r.get("kind", ""),
                r.get("code", ""),
                r.get("name", ""),
                r.get("amount") or r.get("balance", "0"),
            ]
            for r in pnl_rows
        ],
    )
    bs = reports.financial(db, bid, start_dt, today_dt, "accrual", "balance-sheet")
    bs_rows = bs.get("items") or bs.get("rows") or bs.get("lines") or []
    files["reports/balance_sheet.csv"] = _csv_bytes(
        ["section", "account_code", "account_name", "amount"],
        [
            [
                r.get("section") or r.get("kind", ""),
                r.get("code", ""),
                r.get("name", ""),
                r.get("amount") or r.get("balance", "0"),
            ]
            for r in bs_rows
        ],
    )

    # 9. Audit events
    audit_rows = (
        db.execute(
            text(
                """
            SELECT id, user_id AS actor_id, action, resource_id, details,
                   occurred_at AS created_at
            FROM app.audit_events
            WHERE business_id = :bid
            ORDER BY occurred_at DESC
            LIMIT 25000
            """
            ),
            {"bid": bid},
        )
        .mappings()
        .all()
    )
    files["audit_events.json"] = json.dumps(
        jsonable_encoder([dict(r) for r in audit_rows]), sort_keys=True, indent=2
    ).encode("utf-8")

    # 10. Optional clean/extracted evidence attachments (bounded to 150 MiB total)
    evidence_included = 0
    if include_evidence:
        ev_items = list(
            db.scalars(
                select(Evidence)
                .where(
                    Evidence.business_id == bid,
                    Evidence.status.in_(["clean", "unsupported", "extracted"]),
                )
                .order_by(Evidence.id.desc())
                .limit(500)
            )
        )
        ev_budget = 150 * 1024 * 1024
        used = 0
        for ev in ev_items:
            if used + ev.size > ev_budget:
                break
            try:
                blob = storage.get(settings, ev.object_key, ev.content_hash)
            except Exception:
                continue
            ext = Path(ev.filename).suffix.lower() or ".bin"
            files[f"evidence/{ev.id}{ext}"] = blob
            used += len(blob)
            evidence_included += 1

    verification_key: dict[str, str] | None = None
    if settings.export_signing_private_key is not None:
        verification_key = public_key(settings)

    manifest_doc: dict[str, Any] = {
        "schema": "ledgerpilot.full_workspace_archive.v1",
        "business_id": str(bid),
        "business_name": business.name,
        "currency": business.currency,
        "exported_by": str(actor_id),
        "exported_at": datetime.now(UTC).isoformat(),
        "evidence_files_included": evidence_included,
        "files": {
            name: {"sha256": hashlib.sha256(body).hexdigest(), "size": len(body)}
            for name, body in sorted(files.items())
        },
        "verification_key": verification_key,
    }
    manifest_bytes = json.dumps(manifest_doc, sort_keys=True, indent=2).encode("utf-8")
    files["manifest.json"] = manifest_bytes
    if settings.export_signing_private_key is not None:
        files["manifest.sig"] = signing_key(settings).sign(manifest_bytes)

    output = io.BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for name in sorted(files.keys()):
            archive.writestr(name, files[name])
    raw_zip = output.getvalue()
    summary = {
        "business_id": str(bid),
        "file_count": len(files),
        "evidence_files_included": evidence_included,
        "archive_bytes": len(raw_zip),
        "archive_sha256": hashlib.sha256(raw_zip).hexdigest(),
        "signed": "manifest.sig" in files,
        "verification_key": verification_key,
    }
    return raw_zip, summary
