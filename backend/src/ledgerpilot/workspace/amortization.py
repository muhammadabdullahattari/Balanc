"""Prepaid expense & deferred revenue auto-amortization engine with real GL posting (Phase K2)."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from ledgerpilot.accounting.models import Account
from ledgerpilot.accounting.service import round_money
from ledgerpilot.identity.dependencies import Principal
from ledgerpilot.shared import operations as ops
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.tenancy.service import get_business


def _add_months(start: date, months: int) -> date:
    month_idx = (start.month - 1) + months
    year = start.year + month_idx // 12
    month = (month_idx % 12) + 1
    day = min(
        start.day,
        [
            31,
            29 if year % 4 == 0 and (year % 100 != 0 or year % 400 == 0) else 28,
            31,
            30,
            31,
            30,
            31,
            31,
            30,
            31,
            30,
            31,
        ][month - 1],
    )
    return date(year, month, day)


def count_service_months(start_date: date, end_date: date) -> int:
    """Count inclusive calendar months spanned by a service period (minimum 1)."""
    if end_date < start_date:
        raise DomainError("ERR_VALIDATION", "Service end_date must be on or after start_date.", 422)
    months = (end_date.year - start_date.year) * 12 + (end_date.month - start_date.month)
    if end_date.day >= start_date.day - 1:
        months += 1
    return max(1, months)


def compute_amortization_installments(
    total_amount: Decimal,
    start_date: date,
    end_date: date,
) -> list[dict[str, Any]]:
    """Split total_amount across monthly periods (ROUND_HALF_EVEN, remainder on last period)."""
    total = Decimal(str(total_amount)).quantize(Decimal("0.01"))
    if total <= Decimal("0.00"):
        raise DomainError("ERR_VALIDATION", "Amortization total_amount must be positive.", 422)
    n_months = count_service_months(start_date, end_date)
    base = (total / Decimal(n_months)).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    installments: list[dict[str, Any]] = []
    running = Decimal("0.00")
    for idx in range(n_months):
        period_date = _add_months(start_date, idx)
        if idx == n_months - 1:
            amt = (total - running).quantize(Decimal("0.01"))
        else:
            amt = base
            running += amt
        installments.append(
            {
                "period_number": idx + 1,
                "recognition_date": period_date.isoformat(),
                "amount": str(amt),
            }
        )
    return installments


def _pick_account(
    db: Session,
    business_id: UUID,
    kind: str,
    keywords: tuple[str, ...],
) -> Account | None:
    accounts = list(
        db.scalars(
            select(Account)
            .where(
                Account.business_id == business_id,
                Account.active.is_(True),
                Account.kind == kind,
                Account.control.is_(None),
            )
            .order_by(Account.code.asc(), Account.id.asc())
        )
    )
    if not accounts:
        return None
    for kw in keywords:
        for acc in accounts:
            if kw in acc.name.lower():
                return acc
    return accounts[0]


def _resolve_schedule_accounts(
    db: Session,
    business_id: UUID,
    schedule_type: str,
    debit_account_id: UUID | None,
    credit_account_id: UUID | None,
    *,
    required: bool,
) -> tuple[UUID | None, UUID | None]:
    debit_kw: tuple[str, ...]
    credit_kw: tuple[str, ...]
    if schedule_type == "prepaid_expense":
        debit_kind, debit_kw = "expense", ("amort", "prepaid", "operating", "general")
        credit_kind, credit_kw = "asset", ("prepaid", "deferred", "other current")
    else:
        debit_kind, debit_kw = "liability", ("deferred", "unearned", "customer deposit")
        credit_kind, credit_kw = "income", ("revenue", "sales", "service", "income")

    dr_id: UUID | None
    if debit_account_id is not None:
        dr_id = ops.account(db, business_id, debit_account_id, {debit_kind}, plain=True).id
    else:
        found = _pick_account(db, business_id, debit_kind, debit_kw)
        if found is None and required:
            label = schedule_type.replace("_", " ")
            raise DomainError(
                "ERR_ACCOUNT",
                f"Create an active {debit_kind} account before posting {label}.",
                422,
            )
        dr_id = found.id if found else None

    cr_id: UUID | None
    if credit_account_id is not None:
        cr_id = ops.account(db, business_id, credit_account_id, {credit_kind}, plain=True).id
    else:
        found = _pick_account(db, business_id, credit_kind, credit_kw)
        if found is None and required:
            label = schedule_type.replace("_", " ")
            raise DomainError(
                "ERR_ACCOUNT",
                f"Create an active {credit_kind} account before posting {label}.",
                422,
            )
        cr_id = found.id if found else None

    return dr_id, cr_id


def create_amortization_schedule(
    db: Session,
    business_id: UUID,
    *,
    schedule_type: str,
    total_amount: Decimal,
    start_date: date,
    end_date: date,
    created_by: UUID,
    source_document_id: UUID | None = None,
    debit_account_id: UUID | None = None,
    credit_account_id: UUID | None = None,
    currency: str = "USD",
) -> dict[str, Any]:
    if schedule_type not in {"prepaid_expense", "deferred_revenue"}:
        raise DomainError(
            "ERR_VALIDATION",
            "schedule_type must be 'prepaid_expense' or 'deferred_revenue'.",
            422,
        )
    installments = compute_amortization_installments(total_amount, start_date, end_date)
    if not 1 <= len(installments) <= 120:
        raise DomainError(
            "ERR_VALIDATION", "A schedule must cover between one and 120 months.", 422
        )
    dr_id, cr_id = _resolve_schedule_accounts(
        db,
        business_id,
        schedule_type,
        debit_account_id,
        credit_account_id,
        required=False,
    )
    total = Decimal(str(total_amount)).quantize(Decimal("0.01"))
    sid = uuid4()
    db.execute(
        text(
            """
            INSERT INTO app.amortization_schedules
                (id, business_id, source_document_id, schedule_kind, description,
                 total_amount, currency, start_date, end_date, periods_total,
                 periods_posted, debit_account_id, credit_account_id, status, created_by)
            VALUES
                (:id, :bid, :doc_id, :kind, :descr, :total, :ccy, :sdate, :edate,
                 :periods, 0, :debit, :credit, 'ACTIVE', :uid)
            """
        ),
        {
            "id": sid,
            "bid": business_id,
            "doc_id": source_document_id,
            "kind": schedule_type,
            "descr": f"{schedule_type.replace('_', ' ').title()} over {len(installments)} months",
            "total": total,
            "ccy": currency.upper()[:3],
            "sdate": start_date,
            "edate": end_date,
            "periods": len(installments),
            "debit": dr_id,
            "credit": cr_id,
            "uid": created_by,
        },
    )
    for inst in installments:
        db.execute(
            text(
                """
                INSERT INTO app.amortization_installments
                    (id, business_id, schedule_id, period_number, recognition_date, amount)
                VALUES
                    (:id, :bid, :sid, :pnum, :rdate, :amt)
                ON CONFLICT (business_id, schedule_id, period_number) DO NOTHING
                """
            ),
            {
                "id": uuid4(),
                "bid": business_id,
                "sid": sid,
                "pnum": int(inst["period_number"]),
                "rdate": date.fromisoformat(str(inst["recognition_date"])),
                "amt": Decimal(str(inst["amount"])),
            },
        )
    return {
        "id": str(sid),
        "schedule_type": schedule_type,
        "total_amount": str(total),
        "recognized_amount": "0.00",
        "remaining_amount": str(total),
        "currency": currency.upper()[:3],
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "debit_account_id": str(dr_id) if dr_id else None,
        "credit_account_id": str(cr_id) if cr_id else None,
        "status": "ACTIVE",
        "periods_total": len(installments),
        "periods_posted": 0,
        "installment_count": len(installments),
        "installments": installments,
    }


def _ensure_installment_rows(db: Session, business_id: UUID, schedule_row: Any) -> None:
    """Backfill installment rows for schedules created before migration 0053."""
    existing = int(
        db.scalar(
            text(
                "SELECT count(*) FROM app.amortization_installments "
                "WHERE business_id = :bid AND schedule_id = :sid"
            ),
            {"bid": business_id, "sid": schedule_row["id"]},
        )
        or 0
    )
    if existing > 0:
        return
    computed = compute_amortization_installments(
        Decimal(str(schedule_row["total_amount"])),
        schedule_row["start_date"],
        schedule_row["end_date"],
    )
    for inst in computed:
        db.execute(
            text(
                """
                INSERT INTO app.amortization_installments
                    (id, business_id, schedule_id, period_number, recognition_date, amount)
                VALUES
                    (:id, :bid, :sid, :pnum, :rdate, :amt)
                ON CONFLICT (business_id, schedule_id, period_number) DO NOTHING
                """
            ),
            {
                "id": uuid4(),
                "bid": business_id,
                "sid": schedule_row["id"],
                "pnum": int(inst["period_number"]),
                "rdate": date.fromisoformat(str(inst["recognition_date"])),
                "amt": Decimal(str(inst["amount"])),
            },
        )


def list_amortization_schedules(db: Session, business_id: UUID) -> list[dict[str, Any]]:
    rows = (
        db.execute(
            text(
                """
                SELECT id, source_document_id, schedule_kind, total_amount, currency,
                       start_date, end_date, periods_total, periods_posted,
                       debit_account_id, credit_account_id, status
                FROM app.amortization_schedules
                WHERE business_id = :bid
                ORDER BY start_date DESC, created_at DESC
                LIMIT 200
                """
            ),
            {"bid": business_id},
        )
        .mappings()
        .all()
    )
    if not rows:
        return []

    inst_rows = (
        db.execute(
            text(
                """
                SELECT schedule_id, period_number, recognition_date, amount, journal_id, posted_at
                FROM app.amortization_installments
                WHERE business_id = :bid
                ORDER BY schedule_id, period_number ASC
                """
            ),
            {"bid": business_id},
        )
        .mappings()
        .all()
    )
    by_schedule: dict[str, list[dict[str, Any]]] = {}
    for ir in inst_rows:
        by_schedule.setdefault(str(ir["schedule_id"]), []).append(
            {
                "period_number": int(ir["period_number"]),
                "recognition_date": ir["recognition_date"].isoformat(),
                "amount": str(Decimal(str(ir["amount"])).quantize(Decimal("0.01"))),
                "journal_id": str(ir["journal_id"]) if ir["journal_id"] else None,
                "posted_at": ir["posted_at"].isoformat() if ir["posted_at"] else None,
            }
        )

    results: list[dict[str, Any]] = []
    for r in rows:
        sid = str(r["id"])
        total = Decimal(str(r["total_amount"])).quantize(Decimal("0.01"))
        persisted = by_schedule.get(sid)
        if persisted:
            installments = persisted
            posted_items = [i for i in installments if i.get("journal_id")]
            posted = len(posted_items)
            recognized = sum(
                (Decimal(i["amount"]) for i in posted_items), Decimal("0.00")
            ).quantize(Decimal("0.01"))
        else:
            installments = compute_amortization_installments(total, r["start_date"], r["end_date"])
            posted = int(r["periods_posted"])
            recognized = sum(
                (Decimal(i["amount"]) for i in installments[:posted]), Decimal("0.00")
            ).quantize(Decimal("0.01"))
        results.append(
            {
                "id": sid,
                "source_document_id": (
                    str(r["source_document_id"]) if r["source_document_id"] else None
                ),
                "schedule_type": r["schedule_kind"],
                "total_amount": str(total),
                "recognized_amount": str(recognized),
                "remaining_amount": str((total - recognized).quantize(Decimal("0.01"))),
                "currency": r["currency"],
                "start_date": r["start_date"].isoformat(),
                "end_date": r["end_date"].isoformat(),
                "debit_account_id": str(r["debit_account_id"]) if r["debit_account_id"] else None,
                "credit_account_id": (
                    str(r["credit_account_id"]) if r["credit_account_id"] else None
                ),
                "periods_total": int(r["periods_total"]),
                "periods_posted": posted,
                "status": r["status"],
                "installments": installments,
            }
        )
    return results


def run_monthly_amortization(
    db: Session,
    identity: Principal,
    business_id: UUID,
    as_of: date,
    *,
    respect_auto_post_policy: bool = False,
) -> dict[str, Any]:
    """Recognize all due amortization installments through real double-entry GL journals."""
    from ledgerpilot.workspace.auto_post import should_auto_post

    schedules = (
        db.execute(
            text(
                """
                SELECT id, schedule_kind, description, total_amount, currency,
                       start_date, end_date, periods_total, periods_posted,
                       debit_account_id, credit_account_id, status
                FROM app.amortization_schedules
                WHERE business_id = :bid AND status = 'ACTIVE'
                ORDER BY start_date ASC, id ASC
                FOR UPDATE
                """
            ),
            {"bid": business_id},
        )
        .mappings()
        .all()
    )

    posted_entries: list[dict[str, Any]] = []
    skipped_locked: list[dict[str, Any]] = []
    skipped_policy: list[dict[str, Any]] = []

    for sched in schedules:
        sid = UUID(str(sched["id"]))
        _ensure_installment_rows(db, business_id, sched)

        due_installments = (
            db.execute(
                text(
                    """
                    SELECT id, period_number, recognition_date, amount
                    FROM app.amortization_installments
                    WHERE business_id = :bid
                      AND schedule_id = :sid
                      AND journal_id IS NULL
                      AND recognition_date <= :as_of
                    ORDER BY recognition_date ASC, period_number ASC
                    FOR UPDATE
                    """
                ),
                {"bid": business_id, "sid": sid, "as_of": as_of},
            )
            .mappings()
            .all()
        )
        if not due_installments:
            continue

        dr_id, cr_id = _resolve_schedule_accounts(
            db,
            business_id,
            str(sched["schedule_kind"]),
            sched["debit_account_id"],
            sched["credit_account_id"],
            required=True,
        )
        assert dr_id is not None and cr_id is not None
        if sched["debit_account_id"] != dr_id or sched["credit_account_id"] != cr_id:
            db.execute(
                text(
                    """
                    UPDATE app.amortization_schedules
                    SET debit_account_id = :dr, credit_account_id = :cr
                    WHERE business_id = :bid AND id = :sid
                    """
                ),
                {"dr": dr_id, "cr": cr_id, "bid": business_id, "sid": sid},
            )

        for inst in due_installments:
            pnum = int(inst["period_number"])
            amt_raw = Decimal(str(inst["amount"]))
            if respect_auto_post_policy:
                allowed, _ = should_auto_post(db, business_id, "amortization_monthly", amt_raw)
                if not allowed:
                    skipped_policy.append({"schedule_id": str(sid), "period_number": pnum})
                    continue

            try:
                with db.begin_nested():
                    business_snap = get_business(db, business_id, lock=True)
                    amount = round_money(amt_raw, business_snap.currency_precision)
                    cmd = ops.Command(
                        idempotency_key=f"amort-{sid.hex[:20]}-p{pnum}",
                        expected_version=business_snap.version,
                    )
                    business, previous = ops.begin(
                        db, identity, business_id, cmd, "amortization.recognized"
                    )
                    if previous is not None:
                        jid = UUID(str(previous["id"]))
                    else:
                        memo = (
                            f"Amortization recognition ({pnum}/{sched['periods_total']}): "
                            f"{sched['description']}"
                        )[:200]
                        jid = ops.publish(
                            db,
                            identity,
                            business,
                            cmd,
                            inst["recognition_date"],
                            memo,
                            [
                                ops.line(dr_id, amount, debit=True),
                                ops.line(cr_id, amount, debit=False),
                            ],
                        )
                        ops.finish(
                            db,
                            identity,
                            business_id,
                            cmd,
                            "amortization.recognized",
                            {"id": str(jid), "schedule_id": str(sid), "period_number": pnum},
                            jid,
                        )
                    db.execute(
                        text(
                            """
                            UPDATE app.amortization_installments
                            SET journal_id = :jid, posted_at = now()
                            WHERE business_id = :bid AND id = :iid
                            """
                        ),
                        {"jid": jid, "bid": business_id, "iid": inst["id"]},
                    )
                posted_entries.append(
                    {
                        "schedule_id": str(sid),
                        "period_number": pnum,
                        "recognition_date": inst["recognition_date"].isoformat(),
                        "amount": str(amt_raw.quantize(Decimal("0.01"))),
                        "journal_id": str(jid),
                    }
                )
            except DomainError as exc:
                if exc.code == "ERR_PERIOD_LOCKED":
                    skipped_locked.append(
                        {
                            "schedule_id": str(sid),
                            "period_number": pnum,
                            "recognition_date": inst["recognition_date"].isoformat(),
                        }
                    )
                    continue
                raise

        posted_count_for_sched = int(
            db.scalar(
                text(
                    "SELECT count(*) FROM app.amortization_installments "
                    "WHERE business_id = :bid AND schedule_id = :sid AND journal_id IS NOT NULL"
                ),
                {"bid": business_id, "sid": sid},
            )
            or 0
        )
        new_status = (
            "COMPLETED" if posted_count_for_sched >= int(sched["periods_total"]) else "ACTIVE"
        )
        db.execute(
            text(
                """
                UPDATE app.amortization_schedules
                SET periods_posted = :posted,
                    status = :st
                WHERE business_id = :bid AND id = :sid
                """
            ),
            {"posted": posted_count_for_sched, "st": new_status, "bid": business_id, "sid": sid},
        )

    return {
        "as_of": as_of.isoformat(),
        "posted_count": len(posted_entries),
        "posted_journals": posted_entries,
        "skipped_locked_period": skipped_locked,
        "skipped_policy": skipped_policy,
    }
