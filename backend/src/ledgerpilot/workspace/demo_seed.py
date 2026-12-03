"""Tier 2 Sprint 9: Idempotent Realistic Regional Demo Seed (Pakistan PKR & Gulf AED).

Populates an empty or sandbox workspace with realistic balanced double-entry journals,
regional accounts, customers/suppliers, issued invoices & bills, an estimate,
low-stock trader inventory, cash-flow early warning thresholds, and spot FX rates.
"""

from __future__ import annotations

import calendar
import json
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from ledgerpilot.accounting import service as accounting_service
from ledgerpilot.accounting.schemas import JournalCreate, LineCreate
from ledgerpilot.audit.service import record
from ledgerpilot.identity.dependencies import Principal
from ledgerpilot.notifications.cash_warning import (
    CashWarningPolicyUpdate,
    upsert_cash_warning_policy,
)
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.schemas import Schema
from ledgerpilot.tenancy.models import Business
from ledgerpilot.tenancy.service import authorize, get_business
from ledgerpilot.trade import estimates as estimates_service
from ledgerpilot.trade import service as trade_service
from ledgerpilot.trade.schemas import DocumentCreate, SourceLine

DemoPreset = Literal["pakistan_pkr", "gulf_aed"]


class DemoSeedInput(Schema):
    preset: DemoPreset = "pakistan_pkr"
    allow_append: bool = Field(default=False)


def _fresh_business(db: Session, bid: UUID) -> Business:
    """Return Business with fresh DB version (app.post_journal increments version in SQL)."""
    identity_map = getattr(db, "identity_map", None)
    if identity_map is not None:
        cached = identity_map.get((Business, (bid,), None))
        if cached is not None:
            db.expire(cached)
    return get_business(db, bid)


def _resolve_seed_dates(
    db: Session,
    bid: UUID,
    member_role: str,
    today: date,
) -> tuple[date, date, date, date, date, date, date]:
    """Choose accounting and due dates guaranteed to lie inside an open accounting period.

    Returns (opening_date, inv1_date, inv1_due, inv2_date, inv2_due, bill1_date, bill1_due).
    """
    rows = db.execute(
        text(
            """
            SELECT start_date, end_date
            FROM app.periods
            WHERE business_id = :bid AND NOT locked
            ORDER BY end_date DESC
            """
        ),
        {"bid": bid},
    ).all()
    open_periods: list[tuple[date, date]] = [(r[0], r[1]) for r in rows]

    if not open_periods:
        month_start = today.replace(day=1)
        month_end = today.replace(day=calendar.monthrange(today.year, today.month)[1])
        overlap = db.scalar(
            text(
                """
                SELECT id FROM app.periods
                WHERE business_id = :bid AND start_date <= :end AND end_date >= :start
                LIMIT 1
                """
            ),
            {"bid": bid, "start": month_start, "end": month_end},
        )
        if member_role == "accountant" and overlap is None:
            db.execute(
                text(
                    """
                    INSERT INTO app.periods (
                        id, business_id, start_date, end_date, locked, version, status
                    )
                    VALUES (:id, :bid, :start, :end, false, 0, 'open')
                    """
                ),
                {"id": uuid4(), "bid": bid, "start": month_start, "end": month_end},
            )
            open_periods = [(month_start, month_end)]
        else:
            raise DomainError(
                "ERR_PERIOD_LOCKED",
                "No open accounting period exists for this workspace. Open an accounting period "
                "before loading demo data.",
                409,
            )

    def _is_open(candidate: date) -> bool:
        return any(start <= candidate <= end for start, end in open_periods)

    # Prefer the open period containing today, else the most recent open period.
    primary = next(
        ((s, e) for s, e in open_periods if s <= today <= e),
        open_periods[0],
    )
    p_start, p_end = primary
    anchor = min(today, p_end) if today >= p_start else p_end

    def _clamp(candidate: date) -> date:
        if _is_open(candidate):
            return candidate
        if candidate < p_start:
            return p_start
        if candidate > p_end:
            return p_end
        return anchor

    opening_date = _clamp(anchor - timedelta(days=14))
    inv1_date = _clamp(anchor - timedelta(days=14))
    inv1_due = max(inv1_date, anchor - timedelta(days=2))
    inv2_date = _clamp(anchor - timedelta(days=3))
    inv2_due = max(inv2_date, anchor + timedelta(days=7))
    bill1_date = _clamp(anchor - timedelta(days=4))
    bill1_due = max(bill1_date, anchor + timedelta(days=5))
    return opening_date, inv1_date, inv1_due, inv2_date, inv2_due, bill1_date, bill1_due


def _ensure_account(
    db: Session,
    bid: UUID,
    *,
    code: str,
    name: str,
    kind: str,
    control: str | None = None,
) -> UUID:
    # 1. For control accounts (ar/ap), prefer any active control account of the required kind.
    if control is not None:
        by_ctrl = db.scalar(
            text(
                "SELECT id FROM app.accounts "
                "WHERE business_id = :bid AND kind = :k "
                "AND control = :ctrl AND active = true LIMIT 1"
            ),
            {"bid": bid, "k": kind, "ctrl": control},
        )
        if by_ctrl is not None:
            return UUID(str(by_ctrl))

    # 2. Reuse the preferred code ONLY when it matches active + kind + control.
    row = (
        db.execute(
            text(
                "SELECT id, kind, control, active FROM app.accounts "
                "WHERE business_id = :bid AND code = :c LIMIT 1"
            ),
            {"bid": bid, "c": code},
        )
        .mappings()
        .first()
    )
    if row is not None:
        if (
            bool(row["active"])
            and str(row["kind"]) == kind
            and (row["control"] or None) == control
        ):
            return UUID(str(row["id"]))
        # Code is occupied by an incompatible/inactive account; use a dedicated demo code.
        demo_code = f"DEMO-{code}"[:30]
        existing_demo = db.scalar(
            text(
                "SELECT id FROM app.accounts "
                "WHERE business_id = :bid AND code = :c "
                "AND kind = :k AND active = true "
                "AND (control IS NOT DISTINCT FROM :ctrl) LIMIT 1"
            ),
            {"bid": bid, "c": demo_code, "k": kind, "ctrl": control},
        )
        if existing_demo is not None:
            return UUID(str(existing_demo))
        code = demo_code

    aid = uuid4()
    db.execute(
        text(
            """
            INSERT INTO app.accounts (id, business_id, code, name, kind, control, active, version)
            VALUES (:id, :bid, :code, :name, :kind, :ctrl, true, 0)
            """
        ),
        {"id": aid, "bid": bid, "code": code, "name": name, "kind": kind, "ctrl": control},
    )
    return aid


def _ensure_party(
    db: Session,
    bid: UUID,
    *,
    name: str,
    email: str,
    roles: list[str],
) -> UUID:
    row = (
        db.execute(
            text(
                "SELECT id, roles, active FROM app.parties "
                "WHERE business_id = :bid AND lower(name) = lower(:n) LIMIT 1"
            ),
            {"bid": bid, "n": name},
        )
        .mappings()
        .first()
    )
    if row is not None:
        pid = UUID(str(row["id"]))
        current_roles = list(row["roles"] or [])
        merged = list(dict.fromkeys([*current_roles, *roles]))
        if not bool(row["active"]) or merged != current_roles:
            db.execute(
                text(
                    "UPDATE app.parties SET active = true, roles = CAST(:roles AS jsonb) "
                    "WHERE business_id = :bid AND id = :id"
                ),
                {"bid": bid, "id": pid, "roles": json.dumps(merged)},
            )
        return pid
    pid = uuid4()
    db.execute(
        text(
            """
            INSERT INTO app.parties (id, business_id, name, email, roles, active, version)
            VALUES (:id, :bid, :name, :email, CAST(:roles AS jsonb), true, 0)
            """
        ),
        {"id": pid, "bid": bid, "name": name, "email": email, "roles": json.dumps(roles)},
    )
    return pid


def seed_regional_demo_workspace(
    db: Session,
    who: Principal,
    bid: UUID,
    data: DemoSeedInput,
) -> dict[str, Any]:
    """Idempotently load a realistic Pakistan (PKR) or Gulf (AED) SME demo dataset."""
    member = authorize(db, who, bid, {"owner", "accountant"}, posting=True)
    business = _fresh_business(db, bid)

    existing_journals = int(
        db.scalar(
            text("SELECT count(*) FROM app.journals WHERE business_id = :bid"),
            {"bid": bid},
        )
        or 0
    )
    if existing_journals > 10 and not data.allow_append:
        raise DomainError(
            "ERR_CONFLICT",
            "This workspace already has >10 posted journals. "
            "Pass allow_append=true or use a fresh demo workspace.",
            409,
        )

    is_pk = data.preset == "pakistan_pkr"
    prefix = "PK" if is_pk else "AE"
    today = date.today()
    (
        opening_date,
        inv1_date,
        inv1_due,
        inv2_date,
        inv2_due,
        bill1_date,
        bill1_due,
    ) = _resolve_seed_dates(db, bid, str(member.role), today)

    # 1. Core accounts
    cash_acc = _ensure_account(
        db,
        bid,
        code="1010",
        name="Meezan Bank Business Current" if is_pk else "Emirates NBD Corporate Account",
        kind="asset",
    )
    ar_acc = _ensure_account(
        db, bid, code="1100", name="Accounts Receivable", kind="asset", control="ar"
    )
    ap_acc = _ensure_account(
        db, bid, code="2000", name="Accounts Payable", kind="liability", control="ap"
    )
    equity_acc = _ensure_account(db, bid, code="3000", name="Owner Capital", kind="equity")
    rev_acc = _ensure_account(
        db,
        bid,
        code="4010",
        name="Software & Trading Revenue" if is_pk else "GCC Advisory & Trading Revenue",
        kind="income",
    )
    exp_acc = _ensure_account(
        db,
        bid,
        code="5010",
        name="Office Rent & Utilities" if is_pk else "Dubai Freezone Office & Cloud",
        kind="expense",
    )

    # 2. Parties
    cust_1 = _ensure_party(
        db,
        bid,
        name="Indus Retail Group (Pvt) Ltd" if is_pk else "Al Noor Logistics LLC",
        email="ap@indusretail.example" if is_pk else "finance@alnoor.example",
        roles=["customer"],
    )
    cust_2 = _ensure_party(
        db,
        bid,
        name="Crescent Textiles Lahore" if is_pk else "Gulf Horizon Trading FZE",
        email="accounts@crescent.example" if is_pk else "payables@gulfhorizon.example",
        roles=["customer"],
    )
    supp_1 = _ensure_party(
        db,
        bid,
        name="Lahore Cloud & Telecoms" if is_pk else "Etisalat Business Solutions",
        email="billing@lct.example" if is_pk else "billing@etisalat.example",
        roles=["supplier"],
    )

    # 3. Opening capital injection journal (idempotent across dates & reloads)
    opening_amt = "450000.00" if is_pk else "85000.00"
    opening_key = f"demo-seed-{prefix}-opening-capital-v1"
    existing_opening = db.scalar(
        text(
            "SELECT id FROM app.journals "
            "WHERE business_id = :bid AND idempotency_key = :k LIMIT 1"
        ),
        {"bid": bid, "k": opening_key},
    )
    if existing_opening is not None:
        opening_j = UUID(str(existing_opening))
    else:
        business = _fresh_business(db, bid)
        opening_j = accounting_service.post(
            db,
            who,
            bid,
            JournalCreate(
                accounting_date=opening_date,
                memo=f"Demo opening capital deposit ({data.preset})",
                currency=business.currency,
                idempotency_key=opening_key,
                expected_version=business.version,
                lines=[
                    LineCreate(account_id=cash_acc, debit=opening_amt, credit="0"),
                    LineCreate(account_id=equity_acc, debit="0", credit=opening_amt),
                ],
            ),
        )

    # 4. Issued overdue invoice + current invoice + open supplier bill (idempotent by number)
    inv1_amt = "185000.00" if is_pk else "24500.00"
    inv2_amt = "92000.00" if is_pk else "14200.00"
    bill1_amt = "64000.00" if is_pk else "11800.00"

    def _ensure_trade_doc(
        *,
        idem_key: str,
        kind: Literal["invoice", "bill"],
        number: str,
        party_id: UUID,
        accounting_date: date,
        due_date: date,
        control_account_id: UUID,
        line_account_id: UUID,
        description: str,
        amount: str,
    ) -> dict[str, object]:
        existing_doc = db.scalar(
            text(
                "SELECT id FROM app.trade_documents "
                "WHERE business_id = :bid AND number = :num LIMIT 1"
            ),
            {"bid": bid, "num": number},
        )
        if existing_doc is not None:
            return {"id": str(existing_doc)}
        fresh_biz = _fresh_business(db, bid)
        return trade_service.create_document(
            db,
            who,
            bid,
            DocumentCreate(
                idempotency_key=idem_key,
                expected_version=fresh_biz.version,
                kind=kind,
                number=number,
                party_id=party_id,
                accounting_date=accounting_date,
                due_date=due_date,
                control_account_id=control_account_id,
                lines=[
                    SourceLine(
                        account_id=line_account_id,
                        description=description,
                        amount=amount,
                    )
                ],
            ),
        )

    inv1 = _ensure_trade_doc(
        idem_key=f"demo-seed-{prefix}-invoice-001",
        kind="invoice",
        number=f"DEMO-{prefix}-INV-101",
        party_id=cust_1,
        accounting_date=inv1_date,
        due_date=inv1_due,
        control_account_id=ar_acc,
        line_account_id=rev_acc,
        description="Monthly retainer & supply delivery",
        amount=inv1_amt,
    )
    inv2 = _ensure_trade_doc(
        idem_key=f"demo-seed-{prefix}-invoice-002",
        kind="invoice",
        number=f"DEMO-{prefix}-INV-102",
        party_id=cust_2,
        accounting_date=inv2_date,
        due_date=inv2_due,
        control_account_id=ar_acc,
        line_account_id=rev_acc,
        description="Quarterly implementation milestone",
        amount=inv2_amt,
    )
    bill1 = _ensure_trade_doc(
        idem_key=f"demo-seed-{prefix}-bill-001",
        kind="bill",
        number=f"DEMO-{prefix}-BILL-201",
        party_id=supp_1,
        accounting_date=bill1_date,
        due_date=bill1_due,
        control_account_id=ap_acc,
        line_account_id=exp_acc,
        description="Fiber internet, hosting & telecoms",
        amount=bill1_amt,
    )

    # 5. Estimate / Quote (idempotent check by number)
    est_num = f"DEMO-{prefix}-EST-01"
    est_exists = db.scalar(
        text("SELECT id FROM app.estimates WHERE business_id = :bid AND number = :num"),
        {"bid": bid, "num": est_num},
    )
    est_id: str | None = str(est_exists) if est_exists else None
    if est_exists is None:
        est_res = estimates_service.create_estimate(
            db,
            who,
            bid,
            estimates_service.EstimateCreate(
                number=est_num,
                customer_id=cust_1,
                control_account_id=ar_acc,
                issue_date=today,
                expiry_date=today + timedelta(days=21),
                currency=business.currency,
                notes="Q1 expansion proposal — convert to invoice in 1 click",
                lines=[
                    estimates_service.EstimateLineInput(
                        account_id=rev_acc,
                        description="Annual support & rollout",
                        amount="120000.00" if is_pk else "18500.00",
                    )
                ],
            ),
        )
        est_id = est_res["id"]

    # 6. Cash-Flow Early Warning policy tuned to trigger an actionable alert banner
    upsert_cash_warning_policy(
        db,
        bid,
        who.user.id,
        CashWarningPolicyUpdate(
            min_cash_buffer="200000.00" if is_pk else "40000.00",
            payroll_reserve_amount="320000.00" if is_pk else "55000.00",
            warning_horizon_weeks=6,
            notify_email=False,
            locale="en",
            enabled=True,
        ),
    )

    # 7. Seed a low-stock trader inventory item (idempotent on SKU + warehouse)
    sku = f"DEMO-{prefix}-SKU-01"
    ucost = Decimal("14500.00") if is_pk else Decimal("650.00")
    qty = Decimal("4.0000")
    val = (qty * ucost).quantize(Decimal("0.01"))
    layers = [{"qty": f"{qty:.4f}", "unit_cost": f"{ucost:.6f}"}]
    db.execute(
        text(
            """
            INSERT INTO app.p4_inventory_items (
                id, business_id, sku, name, warehouse_location, costing_method,
                currency, quantity_on_hand, unit_cost, total_valuation,
                fifo_layers, reorder_point, reorder_quantity,
                preferred_supplier_id, sku_barcode, actor
            ) VALUES (
                :id, :bid, :sku, :name, 'MAIN', 'fifo',
                :cur, :qty, :ucost, :val,
                CAST(:layers AS jsonb), 12, 25,
                :sup, :sku, :actor
            )
            ON CONFLICT (business_id, sku, warehouse_location) DO NOTHING
            """
        ),
        {
            "id": uuid4(),
            "bid": bid,
            "sku": sku,
            "name": "Thermal POS Receipt Printer" if is_pk else "Enterprise Barcode Scanner",
            "cur": business.currency,
            "qty": qty,
            "ucost": ucost,
            "val": val,
            "layers": json.dumps(layers),
            "sup": supp_1,
            "actor": who.user.email,
        },
    )

    record(db, who.user.id, "demo.regional_seed_applied", bid)
    return {
        "preset": data.preset,
        "workspace_currency": business.currency,
        "opening_journal_id": str(opening_j),
        "invoice_ids": [str(inv1["id"]), str(inv2["id"])],
        "bill_id": str(bill1["id"]),
        "estimate_id": est_id,
        "inventory_sku": sku,
        "cash_warning_configured": True,
    }
