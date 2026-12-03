"""Dedicated Trader Inventory API: valuation summary, low-stock alerts, quick adjustment,
and 1-click Draft Reorder Purchase Order over app.p4_inventory_items.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter
from pydantic import Field
from sqlalchemy import text

from ledgerpilot.audit.service import record
from ledgerpilot.identity.dependencies import DB, Identity
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.schemas import Schema
from ledgerpilot.tenancy.service import authorize, get_business

router = APIRouter(prefix="/businesses/{business_id}/inventory", tags=["trader-inventory"])


class TraderItemCreate(Schema):
    sku: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=160)
    warehouse_location: str = Field(default="MAIN", min_length=1, max_length=64)
    costing_method: Literal["FIFO", "WEIGHTED_AVERAGE"] = "FIFO"
    initial_quantity: Decimal = Field(default=Decimal("0"), ge=0)
    initial_unit_cost: Decimal = Field(default=Decimal("0"), ge=0)
    reorder_point: Decimal = Field(default=Decimal("0"), ge=0)
    reorder_quantity: Decimal = Field(default=Decimal("0"), ge=0)
    preferred_supplier_id: UUID | None = None
    sku_barcode: str | None = Field(default=None, max_length=80)


class TraderItemUpdate(Schema):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    reorder_point: Decimal | None = Field(default=None, ge=0)
    reorder_quantity: Decimal | None = Field(default=None, ge=0)
    preferred_supplier_id: UUID | None = None
    sku_barcode: str | None = Field(default=None, max_length=80)


class StockAdjustInput(Schema):
    direction: Literal["IN", "OUT"]
    quantity: Decimal = Field(gt=0)
    unit_cost: Decimal | None = Field(default=None, ge=0)
    note: str = Field(default="Trader stock adjustment", max_length=300)


class ReorderPOInput(Schema):
    quantity: Decimal | None = Field(default=None, gt=0)
    supplier_id: UUID | None = None
    notes: str = Field(default="Auto-created from low-stock alert", max_length=500)


def _serialize_item(r: Any) -> dict[str, Any]:
    qty = Decimal(str(r["quantity_on_hand"])).quantize(Decimal("0.01"))
    rop = Decimal(str(r["reorder_point"] or 0)).quantize(Decimal("0.01"))
    roq = Decimal(str(r.get("reorder_quantity") or 0)).quantize(Decimal("0.01"))
    ucost = Decimal(str(r["unit_cost"])).quantize(Decimal("0.01"))
    val = Decimal(str(r["total_valuation"])).quantize(Decimal("0.01"))
    stock_state = (
        "out_of_stock"
        if qty <= Decimal("0.00")
        else ("low_stock" if rop > Decimal("0.00") and qty <= rop else "healthy")
    )
    return {
        "id": str(r["id"]),
        "sku": str(r["sku"]),
        "name": str(r["name"]),
        "warehouse_location": str(r["warehouse_location"]),
        "costing_method": str(r["costing_method"]),
        "currency": str(r["currency"]),
        "quantity_on_hand": str(qty),
        "unit_cost": str(ucost),
        "total_valuation": str(val),
        "reorder_point": str(rop),
        "reorder_quantity": str(roq),
        "preferred_supplier_id": str(r["preferred_supplier_id"])
        if r.get("preferred_supplier_id")
        else None,
        "preferred_supplier_name": str(r.get("supplier_name") or "") or None,
        "sku_barcode": str(r.get("sku_barcode") or "") or None,
        "low_stock": stock_state in {"low_stock", "out_of_stock"},
        "stock_state": stock_state,
    }


@router.get("/summary")
def get_inventory_summary(
    business_id: UUID,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    """Return on-hand quantities, FIFO valuation, and low-stock alert list for traders."""
    authorize(db, identity, business_id)
    business = get_business(db, business_id)
    rows = (
        db.execute(
            text(
                """
                SELECT i.id, i.sku, i.name, i.warehouse_location, i.costing_method,
                       i.currency, i.quantity_on_hand, i.unit_cost, i.total_valuation,
                       i.reorder_point, i.reorder_quantity, i.preferred_supplier_id,
                       i.sku_barcode, p.name AS supplier_name
                FROM app.p4_inventory_items i
                LEFT JOIN app.parties p
                  ON p.business_id = i.business_id AND p.id = i.preferred_supplier_id
                WHERE i.business_id = :bid
                ORDER BY i.sku ASC, i.warehouse_location ASC
                LIMIT 500
                """
            ),
            {"bid": business_id},
        )
        .mappings()
        .all()
    )
    items = [_serialize_item(r) for r in rows]
    low_stock_items = [i for i in items if i["low_stock"]]
    total_val = sum((Decimal(i["total_valuation"]) for i in items), Decimal("0.00")).quantize(
        Decimal("0.01")
    )
    total_units = sum((Decimal(i["quantity_on_hand"]) for i in items), Decimal("0.00")).quantize(
        Decimal("0.01")
    )
    return {
        "currency": business.currency,
        "sku_count": len(items),
        "total_units": str(total_units),
        "total_valuation": str(total_val),
        "low_stock_count": len(low_stock_items),
        "out_of_stock_count": sum(1 for i in items if i["stock_state"] == "out_of_stock"),
        "low_stock_skus": [i["sku"] for i in low_stock_items],
        "items": items,
    }


@router.post("/items", status_code=201)
def create_trader_item(
    business_id: UUID,
    data: TraderItemCreate,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, {"owner", "accountant", "bookkeeper"})
    business = get_business(db, business_id)
    qty = data.initial_quantity.quantize(Decimal("0.0001"))
    ucost = data.initial_unit_cost.quantize(Decimal("0.000001"))
    val = (qty * ucost).quantize(Decimal("0.01"))
    layers = [{"qty": f"{qty:.4f}", "unit_cost": f"{ucost:.6f}"}] if qty > 0 else []
    iid = uuid4()
    row = (
        db.execute(
            text(
                """
                INSERT INTO app.p4_inventory_items (
                    id, business_id, sku, name, warehouse_location, costing_method,
                    currency, quantity_on_hand, unit_cost, total_valuation,
                    fifo_layers, reorder_point, reorder_quantity,
                    preferred_supplier_id, sku_barcode, actor
                ) VALUES (
                    :id, :bid, :sku, :name, :loc, :method,
                    :cur, :qty, :ucost, :val,
                    CAST(:layers AS jsonb), :rop, :roq,
                    :sup, :bar, :actor
                )
                ON CONFLICT (business_id, sku, warehouse_location) DO UPDATE SET
                    name = EXCLUDED.name,
                    reorder_point = EXCLUDED.reorder_point,
                    reorder_quantity = EXCLUDED.reorder_quantity,
                    preferred_supplier_id = EXCLUDED.preferred_supplier_id,
                    sku_barcode = EXCLUDED.sku_barcode,
                    updated_at = clock_timestamp()
                RETURNING id, sku, name, warehouse_location, costing_method,
                          currency, quantity_on_hand, unit_cost, total_valuation,
                          reorder_point, reorder_quantity, preferred_supplier_id, sku_barcode
                """
            ),
            {
                "id": iid,
                "bid": business_id,
                "sku": data.sku.strip().upper(),
                "name": data.name.strip(),
                "loc": data.warehouse_location.strip().upper(),
                "method": data.costing_method,
                "cur": business.currency,
                "qty": qty,
                "ucost": ucost,
                "val": val,
                "layers": json.dumps(layers),
                "rop": data.reorder_point,
                "roq": data.reorder_quantity,
                "sup": data.preferred_supplier_id,
                "bar": data.sku_barcode.strip() if data.sku_barcode else None,
                "actor": identity.user.email,
            },
        )
        .mappings()
        .one()
    )
    record(db, identity.user.id, "inventory.item_created", business_id, row["id"])
    return _serialize_item(row)


@router.patch("/items/{item_id}")
def update_trader_item(
    business_id: UUID,
    item_id: UUID,
    data: TraderItemUpdate,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, {"owner", "accountant", "bookkeeper"})
    row = (
        db.execute(
            text(
                """
                UPDATE app.p4_inventory_items
                SET name = COALESCE(:name, name),
                    reorder_point = COALESCE(:rop, reorder_point),
                    reorder_quantity = COALESCE(:roq, reorder_quantity),
                    preferred_supplier_id = COALESCE(:sup, preferred_supplier_id),
                    sku_barcode = COALESCE(:bar, sku_barcode),
                    updated_at = clock_timestamp()
                WHERE business_id = :bid AND id = :iid
                RETURNING id, sku, name, warehouse_location, costing_method,
                          currency, quantity_on_hand, unit_cost, total_valuation,
                          reorder_point, reorder_quantity, preferred_supplier_id, sku_barcode
                """
            ),
            {
                "bid": business_id,
                "iid": item_id,
                "name": data.name.strip() if data.name else None,
                "rop": data.reorder_point,
                "roq": data.reorder_quantity,
                "sup": data.preferred_supplier_id,
                "bar": data.sku_barcode.strip() if data.sku_barcode else None,
            },
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise DomainError("ERR_NOT_FOUND", "Inventory item not found.", 404)
    record(db, identity.user.id, "inventory.item_updated", business_id, item_id)
    return _serialize_item(row)


@router.post("/items/{item_id}/adjust")
def adjust_trader_stock(
    business_id: UUID,
    item_id: UUID,
    data: StockAdjustInput,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    authorize(db, identity, business_id, {"owner", "accountant", "bookkeeper"})
    item = (
        db.execute(
            text(
                """
                SELECT * FROM app.p4_inventory_items
                WHERE business_id = :bid AND id = :iid
                FOR UPDATE
                """
            ),
            {"bid": business_id, "iid": item_id},
        )
        .mappings()
        .one_or_none()
    )
    if item is None:
        raise DomainError("ERR_NOT_FOUND", "Inventory item not found.", 404)

    curr_qty = Decimal(str(item["quantity_on_hand"]))
    curr_cost = Decimal(str(item["unit_cost"]))
    delta = data.quantity.quantize(Decimal("0.0001"))
    if data.direction == "OUT" and delta > curr_qty:
        raise DomainError("ERR_INSUFFICIENT_STOCK", "Cannot reduce stock below zero.", 409)

    eff_cost = (data.unit_cost if data.unit_cost is not None else curr_cost).quantize(
        Decimal("0.000001")
    )
    new_qty = (curr_qty + delta) if data.direction == "IN" else (curr_qty - delta)
    new_val = (new_qty * eff_cost).quantize(Decimal("0.01"))
    layers = (
        item["fifo_layers"]
        if isinstance(item["fifo_layers"], list)
        else json.loads(item["fifo_layers"] or "[]")
    )
    if data.direction == "IN":
        layers.append({"qty": f"{delta:.4f}", "unit_cost": f"{eff_cost:.6f}"})
    else:
        remaining = delta
        updated_layers: list[dict[str, str]] = []
        for lyr in layers:
            lq = Decimal(str(lyr.get("qty", "0")))
            if remaining <= 0:
                updated_layers.append(lyr)
            elif lq <= remaining:
                remaining -= lq
            else:
                updated_layers.append(
                    {
                        "qty": f"{(lq - remaining):.4f}",
                        "unit_cost": str(lyr.get("unit_cost", eff_cost)),
                    }
                )
                remaining = Decimal("0")
        layers = updated_layers

    updated = (
        db.execute(
            text(
                """
                UPDATE app.p4_inventory_items
                SET quantity_on_hand = :qty,
                    unit_cost = :ucost,
                    total_valuation = :val,
                    fifo_layers = CAST(:layers AS jsonb),
                    updated_at = clock_timestamp()
                WHERE business_id = :bid AND id = :iid
                RETURNING id, sku, name, warehouse_location, costing_method,
                          currency, quantity_on_hand, unit_cost, total_valuation,
                          reorder_point, reorder_quantity, preferred_supplier_id, sku_barcode
                """
            ),
            {
                "bid": business_id,
                "iid": item_id,
                "qty": new_qty,
                "ucost": eff_cost,
                "val": new_val,
                "layers": json.dumps(layers),
            },
        )
        .mappings()
        .one()
    )
    record(db, identity.user.id, "inventory.adjusted", business_id, item_id)
    return _serialize_item(updated)


@router.post("/items/{item_id}/draft-reorder-po", status_code=201)
def create_draft_reorder_po(
    business_id: UUID,
    item_id: UUID,
    data: ReorderPOInput,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    """1-click draft Purchase Order for a low-stock SKU."""
    authorize(db, identity, business_id, {"owner", "accountant", "bookkeeper"})
    business = get_business(db, business_id)
    item = (
        db.execute(
            text(
                """
                SELECT i.*, p.name AS supplier_name
                FROM app.p4_inventory_items i
                LEFT JOIN app.parties p
                  ON p.business_id = i.business_id AND p.id = i.preferred_supplier_id
                WHERE i.business_id = :bid AND i.id = :iid
                """
            ),
            {"bid": business_id, "iid": item_id},
        )
        .mappings()
        .one_or_none()
    )
    if item is None:
        raise DomainError("ERR_NOT_FOUND", "Inventory item not found.", 404)

    supplier_id = data.supplier_id or (
        UUID(str(item["preferred_supplier_id"])) if item["preferred_supplier_id"] else None
    )
    supplier_name = str(item.get("supplier_name") or "Preferred Supplier")
    if supplier_id is not None and data.supplier_id is not None:
        sname = db.scalar(
            text("SELECT name FROM app.parties WHERE business_id = :bid AND id = :pid"),
            {"bid": business_id, "pid": supplier_id},
        )
        if sname:
            supplier_name = str(sname)

    roq = Decimal(str(item.get("reorder_quantity") or 0))
    rop = Decimal(str(item.get("reorder_point") or 0))
    qty = (
        data.quantity
        if data.quantity is not None
        else (roq if roq > 0 else (rop if rop > 0 else Decimal("10")))
    ).quantize(Decimal("0.01"))
    unit_price = max(
        Decimal("0.01"), Decimal(str(item["unit_cost"] or 1)).quantize(Decimal("0.01"))
    )
    total = (qty * unit_price).quantize(Decimal("0.01"))

    po_id = uuid4()
    sku_slug = str(item["sku"])[:16]
    po_number = f"PO-REORDER-{sku_slug}-{date.today().strftime('%Y%m%d')}-{str(po_id)[:4].upper()}"
    lines = [
        {
            "description": f"Reorder {item['sku']} - {item['name']}",
            "quantity": str(qty),
            "unit_price": f"{unit_price:.2f}",
            "line_total": f"{total:.2f}",
        }
    ]
    db.execute(
        text(
            """
            INSERT INTO app.purchase_orders (
                id, business_id, number, party_id, supplier_name, issue_date,
                expected_date, currency, subtotal, tax_total, total,
                variance_tolerance_pct, status, lines, notes, created_by
            ) VALUES (
                :id, :bid, :num, :pid, :sname, :idt,
                :edt, :ccy, :sub, 0, :tot,
                5, 'draft', CAST(:lines AS jsonb), :notes, :uid
            )
            """
        ),
        {
            "id": po_id,
            "bid": business_id,
            "num": po_number[:80],
            "pid": supplier_id,
            "sname": supplier_name[:160],
            "idt": date.today(),
            "edt": date.today() + timedelta(days=7),
            "ccy": business.currency,
            "sub": total,
            "tot": total,
            "lines": json.dumps(lines),
            "notes": data.notes.strip(),
            "uid": identity.user.id,
        },
    )
    record(db, identity.user.id, "inventory.reorder_po_drafted", business_id, po_id)
    return {
        "purchase_order_id": str(po_id),
        "number": po_number[:80],
        "sku": str(item["sku"]),
        "supplier_name": supplier_name,
        "quantity": str(qty),
        "unit_price": f"{unit_price:.2f}",
        "total": f"{total:.2f}",
        "currency": business.currency,
        "status": "draft",
        "action_path": "/purchase-orders",
    }
