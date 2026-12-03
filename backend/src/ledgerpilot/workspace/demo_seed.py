"""Tier 2 Sprint 9: Idempotent Realistic Regional Demo Seed (Pakistan PKR & Gulf AED).

Populates an empty or sandbox workspace with realistic balanced double-entry journals,
regional accounts, customers/suppliers, issued invoices & bills, an estimate,
low-stock trader inventory, cash-flow early warning thresholds, and spot FX rates.
"""

from __future__ import annotations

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
from ledgerpilot.tenancy.service import authorize, get_business
from ledgerpilot.trade import estimates as estimates_service
from ledgerpilot.trade import service as trade_service
from ledgerpilot.trade.schemas import DocumentCreate, SourceLine

DemoPreset = Literal["pakistan_pkr", "gulf_aed"]


class DemoSeedInput(Schema):
    preset: DemoPreset = "pakistan_pkr"
    allow_append: bool = Field(default=False)


def _ensure_account(
    db: Session,
    bid: UUID,
    *,
    code: str,
    name: str,
    kind: str,
    control: str | None = None,
) -> UUID:
    existing = db.scalar(
        text("SELECT id FROM app.accounts WHERE business_id = :bid AND code = :c LIMIT 1"),
        {"bid": bid, "c": code},
    )
    if existing is not None:
        return UUID(str(existing))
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
    existing = db.scalar(
        text(
            "SELECT id FROM app.parties "
            "WHERE business_id = :bid AND lower(name) = lower(:n) LIMIT 1"
        ),
        {"bid": bid, "n": name},
    )
    if existing is not None:
        return UUID(str(existing))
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
    authorize(db, who, bid, {"owner", "accountant"}, posting=True)
    business = get_business(db, bid)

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
    two_weeks_ago = today - timedelta(days=14)
    next_week = today + timedelta(days=7)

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

    # 3. Opening capital injection journal (balanced double-entry)
    opening_amt = "450000.00" if is_pk else "85000.00"
    business = get_business(db, bid)
    opening_j = accounting_service.post(
        db,
        who,
        bid,
        JournalCreate(
            accounting_date=two_weeks_ago,
            memo=f"Demo opening capital deposit ({data.preset})",
            currency=business.currency,
            idempotency_key=f"demo-seed-{prefix}-opening-capital-v1",
            expected_version=business.version,
            lines=[
                LineCreate(account_id=cash_acc, debit=opening_amt, credit="0"),
                LineCreate(account_id=equity_acc, debit="0", credit=opening_amt),
            ],
        ),
    )

    # 4. Issued overdue invoice + current invoice + open supplier bill
    inv1_amt = "185000.00" if is_pk else "24500.00"
    inv2_amt = "92000.00" if is_pk else "14200.00"
    bill1_amt = "64000.00" if is_pk else "11800.00"

    business = get_business(db, bid)
    inv1 = trade_service.create_document(
        db,
        who,
        bid,
        DocumentCreate(
            idempotency_key=f"demo-seed-{prefix}-invoice-001",
            expected_version=business.version,
            kind="invoice",
            number=f"DEMO-{prefix}-INV-101",
            party_id=cust_1,
            accounting_date=two_weeks_ago,
            due_date=today - timedelta(days=2),
            control_account_id=ar_acc,
            lines=[
                SourceLine(
                    account_id=rev_acc,
                    description="Monthly retainer & supply delivery",
                    amount=inv1_amt,
                )
            ],
        ),
    )
    business = get_business(db, bid)
    inv2 = trade_service.create_document(
        db,
        who,
        bid,
        DocumentCreate(
            idempotency_key=f"demo-seed-{prefix}-invoice-002",
            expected_version=business.version,
            kind="invoice",
            number=f"DEMO-{prefix}-INV-102",
            party_id=cust_2,
            accounting_date=today - timedelta(days=3),
            due_date=next_week,
            control_account_id=ar_acc,
            lines=[
                SourceLine(
                    account_id=rev_acc,
                    description="Quarterly implementation milestone",
                    amount=inv2_amt,
                )
            ],
        ),
    )
    business = get_business(db, bid)
    bill1 = trade_service.create_document(
        db,
        who,
        bid,
        DocumentCreate(
            idempotency_key=f"demo-seed-{prefix}-bill-001",
            expected_version=business.version,
            kind="bill",
            number=f"DEMO-{prefix}-BILL-201",
            party_id=supp_1,
            accounting_date=today - timedelta(days=4),
            due_date=today + timedelta(days=5),
            control_account_id=ap_acc,
            lines=[
                SourceLine(
                    account_id=exp_acc,
                    description="Fiber internet, hosting & telecoms",
                    amount=bill1_amt,
                )
            ],
        ),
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
