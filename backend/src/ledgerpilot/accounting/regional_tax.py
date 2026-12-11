"""Pakistan Tax (FBR / SRB / PRA / KPRA / BRA / WHT Sec 153) & Gulf VAT (UAE FTA / KSA ZATCA).

100% free pure SQL aggregation, statutory box mappings, filing calendar reminders,
and CSV/HTML statutory return pack generation.
"""

from __future__ import annotations

import calendar
import contextlib
import csv
import html
import io
import json
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from ledgerpilot.accounting.zatca import ZATCA_GENESIS_PIH, generate_zatca_invoice_bundle
from ledgerpilot.audit.service import record
from ledgerpilot.config import Settings
from ledgerpilot.identity.dependencies import Principal
from ledgerpilot.identity.mail import enqueue_workspace_email
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.schemas import Schema
from ledgerpilot.tenancy.service import authorize, get_business

TaxRegimePreset = Literal["pakistan", "uae", "ksa"]
TaxJurisdiction = Literal[
    "PK_FBR",
    "PK_SRB",
    "PK_PRA",
    "PK_KPRA",
    "PK_BRA",
    "PK_WHT_153",
    "AE_FTA",
    "SA_ZATCA",
    "GENERIC",
]

# Official statutory preset catalog
REGIONAL_TAX_PRESETS: dict[TaxRegimePreset, list[dict[str, Any]]] = {
    "pakistan": [
        {
            "code": "PK-FBR-GST-18",
            "jurisdiction": "PK_FBR",
            "name": "FBR Federal Sales Tax on Goods (18%)",
            "rate": Decimal("0.180000"),
            "direction": "output",
            "return_box": "FBR_ANNEX_C_STD_18",
        },
        {
            "code": "PK-FBR-INPUT-18",
            "jurisdiction": "PK_FBR",
            "name": "FBR Input Sales Tax Claimable (18%)",
            "rate": Decimal("0.180000"),
            "direction": "input",
            "return_box": "FBR_ANNEX_A_INPUT_18",
        },
        {
            "code": "PK-SRB-15",
            "jurisdiction": "PK_SRB",
            "name": "Sindh Revenue Board (SRB) Services Tax (15%)",
            "rate": Decimal("0.150000"),
            "direction": "output",
            "return_box": "SRB_BOX_STD_15",
        },
        {
            "code": "PK-PRA-16",
            "jurisdiction": "PK_PRA",
            "name": "Punjab Revenue Authority (PRA) Services Tax (16%)",
            "rate": Decimal("0.160000"),
            "direction": "output",
            "return_box": "PRA_BOX_STD_16",
        },
        {
            "code": "PK-KPRA-15",
            "jurisdiction": "PK_KPRA",
            "name": "Khyber Pakhtunkhwa (KPRA) Services Tax (15%)",
            "rate": Decimal("0.150000"),
            "direction": "output",
            "return_box": "KPRA_BOX_STD_15",
        },
        {
            "code": "PK-BRA-15",
            "jurisdiction": "PK_BRA",
            "name": "Balochistan Revenue Authority (BRA) Services Tax (15%)",
            "rate": Decimal("0.150000"),
            "direction": "output",
            "return_box": "BRA_BOX_STD_15",
        },
        {
            "code": "PK-WHT-153-GOODS",
            "jurisdiction": "PK_WHT_153",
            "name": "WHT Sec 153(1)(a) Sale of Goods (ATL 5% / Non-Filer 10%)",
            "rate": Decimal("0.050000"),
            "direction": "withholding",
            "return_box": "WHT_153_1A_GOODS",
            "filer_rate": Decimal("0.050000"),
            "non_filer_rate": Decimal("0.100000"),
        },
        {
            "code": "PK-WHT-153-SERVICES",
            "jurisdiction": "PK_WHT_153",
            "name": "WHT Sec 153(1)(b) Services (ATL 9% / Non-Filer 18%)",
            "rate": Decimal("0.090000"),
            "direction": "withholding",
            "return_box": "WHT_153_1B_SERVICES",
            "filer_rate": Decimal("0.090000"),
            "non_filer_rate": Decimal("0.180000"),
        },
        {
            "code": "PK-WHT-153-CONTRACTS",
            "jurisdiction": "PK_WHT_153",
            "name": "WHT Sec 153(1)(c) Contracts (ATL 7.5% / Non-Filer 15%)",
            "rate": Decimal("0.075000"),
            "direction": "withholding",
            "return_box": "WHT_153_1C_CONTRACTS",
            "filer_rate": Decimal("0.075000"),
            "non_filer_rate": Decimal("0.150000"),
        },
    ],
    "uae": [
        {
            "code": "AE-VAT-5-DXB",
            "jurisdiction": "AE_FTA",
            "name": "UAE Standard VAT 5% — Dubai",
            "rate": Decimal("0.050000"),
            "direction": "output",
            "return_box": "VAT201_BOX_1B_DUBAI",
        },
        {
            "code": "AE-VAT-5-AUH",
            "jurisdiction": "AE_FTA",
            "name": "UAE Standard VAT 5% — Abu Dhabi",
            "rate": Decimal("0.050000"),
            "direction": "output",
            "return_box": "VAT201_BOX_1A_ABU_DHABI",
        },
        {
            "code": "AE-VAT-5-SHJ",
            "jurisdiction": "AE_FTA",
            "name": "UAE Standard VAT 5% — Sharjah",
            "rate": Decimal("0.050000"),
            "direction": "output",
            "return_box": "VAT201_BOX_1C_SHARJAH",
        },
        {
            "code": "AE-VAT-5-OTHER",
            "jurisdiction": "AE_FTA",
            "name": "UAE Standard VAT 5% — Northern Emirates (AJM/UAQ/RAK/FUJ)",
            "rate": Decimal("0.050000"),
            "direction": "output",
            "return_box": "VAT201_BOX_1D_NORTHERN",
        },
        {
            "code": "AE-VAT-0-ZERO",
            "jurisdiction": "AE_FTA",
            "name": "UAE Zero-Rated Supplies / Exports (0%)",
            "rate": Decimal("0.000000"),
            "direction": "output",
            "return_box": "VAT201_BOX_4_ZERO_RATED",
        },
        {
            "code": "AE-VAT-EXEMPT",
            "jurisdiction": "AE_FTA",
            "name": "UAE Exempt Supplies",
            "rate": Decimal("0.000000"),
            "direction": "output",
            "return_box": "VAT201_BOX_5_EXEMPT",
        },
        {
            "code": "AE-VAT-INPUT-5",
            "jurisdiction": "AE_FTA",
            "name": "UAE Recoverable Input VAT (5%)",
            "rate": Decimal("0.050000"),
            "direction": "input",
            "return_box": "VAT201_BOX_9_STD_EXPENSES",
        },
    ],
    "ksa": [
        {
            "code": "SA-VAT-15-STD",
            "jurisdiction": "SA_ZATCA",
            "name": "KSA ZATCA Standard Rated Sales (15%)",
            "rate": Decimal("0.150000"),
            "direction": "output",
            "return_box": "ZATCA_BOX_1_STD_SALES_15",
        },
        {
            "code": "SA-VAT-0-DOM",
            "jurisdiction": "SA_ZATCA",
            "name": "KSA Domestic Zero-Rated Sales (0%)",
            "rate": Decimal("0.000000"),
            "direction": "output",
            "return_box": "ZATCA_BOX_3_ZERO_DOMESTIC",
        },
        {
            "code": "SA-VAT-0-EXP",
            "jurisdiction": "SA_ZATCA",
            "name": "KSA Export Zero-Rated Sales (0%)",
            "rate": Decimal("0.000000"),
            "direction": "output",
            "return_box": "ZATCA_BOX_4_EXPORTS",
        },
        {
            "code": "SA-VAT-EXEMPT",
            "jurisdiction": "SA_ZATCA",
            "name": "KSA Exempt Sales",
            "rate": Decimal("0.000000"),
            "direction": "output",
            "return_box": "ZATCA_BOX_5_EXEMPT",
        },
        {
            "code": "SA-VAT-INPUT-15",
            "jurisdiction": "SA_ZATCA",
            "name": "KSA Standard Rated Purchases Input VAT (15%)",
            "rate": Decimal("0.150000"),
            "direction": "input",
            "return_box": "ZATCA_BOX_7_STD_PURCHASES_15",
        },
    ],
}

_REGIME_JURISDICTIONS: dict[TaxRegimePreset, tuple[str, ...]] = {
    "pakistan": ("PK_FBR", "PK_SRB", "PK_PRA", "PK_KPRA", "PK_BRA", "PK_WHT_153"),
    "uae": ("AE_FTA",),
    "ksa": ("SA_ZATCA",),
}


class SeedTaxPresetInput(Schema):
    regime: TaxRegimePreset
    seller_tax_number: str | None = Field(default=None, max_length=64)
    fiscal_year: int | None = Field(default=None, ge=2020, le=2040)


class FilingCalendarUpdate(Schema):
    status: Literal["upcoming", "prepared", "filed", "remitted"]
    notes: str | None = Field(default=None, max_length=1000)


def _month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def _next_month_day(year: int, month: int, day: int) -> date:
    ny = year + (1 if month == 12 else 0)
    nm = 1 if month == 12 else month + 1
    return date(ny, nm, min(day, calendar.monthrange(ny, nm)[1]))


def seed_regional_tax_preset(
    db: Session,
    who: Principal,
    bid: UUID,
    data: SeedTaxPresetInput,
) -> dict[str, Any]:
    """One-click seed statutory tax codes and periodic filing calendar for PK / UAE / KSA."""
    authorize(db, who, bid, {"owner", "accountant"})
    business = get_business(db, bid, lock=True)

    if data.seller_tax_number is not None and data.seller_tax_number.strip():
        db.execute(
            text("UPDATE app.businesses SET seller_tax_number = :num WHERE id = :bid"),
            {"num": data.seller_tax_number.strip()[:64], "bid": bid},
        )

    presets = REGIONAL_TAX_PRESETS[data.regime]
    seeded_codes = 0
    for item in presets:
        db.execute(
            text(
                """
                INSERT INTO app.tax_codes (
                    id, business_id, code, jurisdiction, name, rate, direction,
                    return_box, filer_rate, non_filer_rate, active
                ) VALUES (
                    :id, :bid, :code, :jur, :name, :rate, :dir,
                    :box, :fr, :nfr, true
                )
                ON CONFLICT (business_id, code) DO UPDATE SET
                    name = EXCLUDED.name,
                    rate = EXCLUDED.rate,
                    direction = EXCLUDED.direction,
                    return_box = EXCLUDED.return_box,
                    filer_rate = EXCLUDED.filer_rate,
                    non_filer_rate = EXCLUDED.non_filer_rate,
                    active = true
                """
            ),
            {
                "id": uuid4(),
                "bid": bid,
                "code": item["code"],
                "jur": item["jurisdiction"],
                "name": item["name"],
                "rate": item["rate"],
                "dir": item["direction"],
                "box": item["return_box"],
                "fr": item.get("filer_rate"),
                "nfr": item.get("non_filer_rate"),
            },
        )
        seeded_codes += 1

    # Seed statutory filing calendar entries for the chosen year
    yr = data.fiscal_year or date.today().year
    seeded_calendar = 0
    if data.regime == "pakistan":
        # Monthly FBR (18th of next month) & Provincial/WHT (15th of next month)
        for m in range(1, 13):
            p_start = date(yr, m, 1)
            p_end = _month_end(yr, m)
            label = f"{yr}-{m:02d}"
            for jur, due_day in (("PK_FBR", 18), ("PK_WHT_153", 15)):
                due_dt = _next_month_day(yr, m, due_day)
                db.execute(
                    text(
                        """
                        INSERT INTO app.tax_filing_calendar (
                            id, business_id, jurisdiction, period_label,
                            period_start, period_end, due_date, status
                        ) VALUES (
                            :id, :bid, :jur, :lbl, :ps, :pe, :dd, 'upcoming'
                        )
                        ON CONFLICT (business_id, jurisdiction, period_label) DO NOTHING
                        """
                    ),
                    {
                        "id": uuid4(),
                        "bid": bid,
                        "jur": jur,
                        "lbl": label,
                        "ps": p_start,
                        "pe": p_end,
                        "dd": due_dt,
                    },
                )
                seeded_calendar += 1
    else:
        jur = "AE_FTA" if data.regime == "uae" else "SA_ZATCA"
        for q in range(1, 5):
            sm = (q - 1) * 3 + 1
            em = sm + 2
            p_start = date(yr, sm, 1)
            p_end = _month_end(yr, em)
            due_dt = _next_month_day(yr, em, 28)
            db.execute(
                text(
                    """
                    INSERT INTO app.tax_filing_calendar (
                        id, business_id, jurisdiction, period_label,
                        period_start, period_end, due_date, status
                    ) VALUES (
                        :id, :bid, :jur, :lbl, :ps, :pe, :dd, 'upcoming'
                    )
                    ON CONFLICT (business_id, jurisdiction, period_label) DO NOTHING
                    """
                ),
                {
                    "id": uuid4(),
                    "bid": bid,
                    "jur": jur,
                    "lbl": f"{yr}-Q{q}",
                    "ps": p_start,
                    "pe": p_end,
                    "dd": due_dt,
                },
            )
            seeded_calendar += 1

    # Ensure daily tax_filing_reminders job exists
    from ledgerpilot.jobs.scheduler import upsert_scheduled_job

    with contextlib.suppress(Exception), db.begin_nested():
        upsert_scheduled_job(
            db,
            business_id=bid,
            actor_id=who.user.id,
            job_kind="tax_filing_reminders",
            timezone=business.timezone,
            enabled=True,
        )

    record(db, who.user.id, "tax.preset_seeded", bid)
    return {
        "regime": data.regime,
        "seeded_tax_codes": seeded_codes,
        "seeded_calendar_periods": seeded_calendar,
        "fiscal_year": yr,
    }


def list_tax_codes(
    db: Session, bid: UUID, regime: TaxRegimePreset | None = None
) -> list[dict[str, Any]]:
    params: dict[str, Any] = {"bid": bid}
    jur_filter = ""
    if regime is not None:
        jur_filter = "AND jurisdiction = ANY(CAST(:jurs AS text[]))"
        params["jurs"] = list(_REGIME_JURISDICTIONS[regime])
    rows = (
        db.execute(
            text(
                f"""
                SELECT id, code, jurisdiction, name, rate, direction, return_box,
                       filer_rate, non_filer_rate, tax_account_id, active
                FROM app.tax_codes
                WHERE business_id = :bid {jur_filter}
                ORDER BY jurisdiction ASC, code ASC
                LIMIT 200
                """
            ),
            params,
        )
        .mappings()
        .all()
    )
    return [
        {
            "id": str(r["id"]),
            "code": str(r["code"]),
            "jurisdiction": str(r["jurisdiction"]),
            "name": str(r["name"]),
            "rate": str(Decimal(str(r["rate"])).quantize(Decimal("0.0001"))),
            "direction": str(r["direction"]),
            "return_box": str(r["return_box"]),
            "filer_rate": str(Decimal(str(r["filer_rate"])).quantize(Decimal("0.0001")))
            if r["filer_rate"] is not None
            else None,
            "non_filer_rate": str(Decimal(str(r["non_filer_rate"])).quantize(Decimal("0.0001")))
            if r["non_filer_rate"] is not None
            else None,
            "tax_account_id": str(r["tax_account_id"]) if r["tax_account_id"] else None,
            "active": bool(r["active"]),
        }
        for r in rows
    ]


def build_statutory_tax_return(
    db: Session,
    bid: UUID,
    *,
    regime: TaxRegimePreset,
    start: date,
    end: date,
) -> dict[str, Any]:
    """Pure SQL aggregation mapping posted trade documents into official return boxes."""
    if end < start:
        raise DomainError("ERR_DATE", "End date cannot precede start date.", 422)
    business = get_business(db, bid)

    seller_tax_num = db.scalar(
        text("SELECT seller_tax_number FROM app.businesses WHERE id = :bid"),
        {"bid": bid},
    )

    # Load configured tax codes for this workspace to map tax_code -> statutory return box
    code_map: dict[str, dict[str, Any]] = {}
    for tc in list_tax_codes(db, bid, regime=regime):
        code_map[tc["code"].upper()] = tc
    for preset in REGIONAL_TAX_PRESETS[regime]:
        code_map.setdefault(
            preset["code"].upper(),
            {
                "code": preset["code"],
                "jurisdiction": preset["jurisdiction"],
                "name": preset["name"],
                "direction": preset["direction"],
                "return_box": preset["return_box"],
            },
        )

    docs = (
        db.execute(
            text(
                """
                SELECT d.id, d.kind, d.number, d.accounting_date, d.journal_id, d.lines,
                       p.name AS party_name,
                       COALESCE(p.tax_number, '') AS party_tax_number,
                       COALESCE(p.filer_status, 'unknown') AS party_filer_status
                FROM app.trade_documents d
                JOIN app.parties p
                  ON p.business_id = d.business_id AND p.id = d.party_id
                WHERE d.business_id = :bid
                  AND d.accounting_date BETWEEN :s AND :e
                  AND NOT d.disputed
                ORDER BY d.accounting_date ASC, d.id ASC
                LIMIT 10000
                """
            ),
            {"bid": bid, "s": start, "e": end},
        )
        .mappings()
        .all()
    )

    boxes: dict[str, dict[str, Any]] = {}
    for tc in code_map.values():
        bkey = tc["return_box"]
        if bkey not in boxes:
            boxes[bkey] = {
                "box": bkey,
                "jurisdiction": tc["jurisdiction"],
                "label": tc["name"],
                "direction": tc["direction"],
                "taxable_base": Decimal("0.00"),
                "tax_amount": Decimal("0.00"),
                "document_count": 0,
                "journal_ids": [],
            }

    def _default_box(kind: str) -> tuple[str, str, str, str]:
        is_sale = kind in {"invoice", "sales_receipt", "customer_credit"}
        if regime == "pakistan":
            return (
                ("FBR_ANNEX_C_STD_18", "PK_FBR", "FBR Output Sales Tax (Unmapped)", "output")
                if is_sale
                else ("FBR_ANNEX_A_INPUT_18", "PK_FBR", "FBR Input Sales Tax (Unmapped)", "input")
            )
        if regime == "uae":
            return (
                ("VAT201_BOX_1B_DUBAI", "AE_FTA", "UAE Standard Rated Output VAT", "output")
                if is_sale
                else (
                    "VAT201_BOX_9_STD_EXPENSES",
                    "AE_FTA",
                    "UAE Standard Rated Input VAT",
                    "input",
                )
            )
        return (
            ("ZATCA_BOX_1_STD_SALES_15", "SA_ZATCA", "KSA Standard Rated Sales (15%)", "output")
            if is_sale
            else (
                "ZATCA_BOX_7_STD_PURCHASES_15",
                "SA_ZATCA",
                "KSA Standard Rated Purchases (15%)",
                "input",
            )
        )

    output_tax = Decimal("0.00")
    input_tax = Decimal("0.00")
    withholding_tax = Decimal("0.00")

    for doc in docs:
        sign = (
            Decimal("-1") if doc["kind"] in {"customer_credit", "vendor_credit"} else Decimal("1")
        )
        raw_lines = doc["lines"] if isinstance(doc["lines"], list) else json.loads(doc["lines"])
        jid = str(doc["journal_id"])
        for ln in raw_lines:
            amt = (Decimal(str(ln.get("amount", "0"))) * sign).quantize(Decimal("0.01"))
            tx = (Decimal(str(ln.get("tax_amount", "0"))) * sign).quantize(Decimal("0.01"))
            tcode = str(ln.get("tax_code") or "").strip().upper()
            meta = code_map.get(tcode)
            if meta is not None:
                bkey = meta["return_box"]
                jur = meta["jurisdiction"]
                label = meta["name"]
                direction = meta["direction"]
            else:
                bkey, jur, label, direction = _default_box(str(doc["kind"]))

            entry = boxes.setdefault(
                bkey,
                {
                    "box": bkey,
                    "jurisdiction": jur,
                    "label": label,
                    "direction": direction,
                    "taxable_base": Decimal("0.00"),
                    "tax_amount": Decimal("0.00"),
                    "document_count": 0,
                    "journal_ids": [],
                },
            )
            entry["taxable_base"] = (entry["taxable_base"] + amt).quantize(Decimal("0.01"))
            entry["tax_amount"] = (entry["tax_amount"] + tx).quantize(Decimal("0.01"))
            entry["document_count"] += 1
            if jid not in entry["journal_ids"] and len(entry["journal_ids"]) < 25:
                entry["journal_ids"].append(jid)

            if direction == "output":
                output_tax += tx
            elif direction == "input":
                input_tax += tx
            elif direction == "withholding":
                withholding_tax += tx

    net_payable = (output_tax - input_tax + withholding_tax).quantize(Decimal("0.01"))
    serialized_boxes = [
        {
            "box": v["box"],
            "jurisdiction": v["jurisdiction"],
            "label": v["label"],
            "direction": v["direction"],
            "taxable_base": str(v["taxable_base"].quantize(Decimal("0.01"))),
            "tax_amount": str(v["tax_amount"].quantize(Decimal("0.01"))),
            "document_count": v["document_count"],
            "journal_ids": v["journal_ids"],
            "drilldown_path": (
                f"/ledger?journal={v['journal_ids'][0]}" if v["journal_ids"] else "/ledger"
            ),
        }
        for _, v in sorted(boxes.items())
    ]

    return {
        "regime": regime,
        "business_name": business.name,
        "seller_tax_number": seller_tax_num or "",
        "currency": business.currency,
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "totals": {
            "output_tax": str(output_tax.quantize(Decimal("0.01"))),
            "input_tax": str(input_tax.quantize(Decimal("0.01"))),
            "withholding_tax": str(withholding_tax.quantize(Decimal("0.01"))),
            "net_payable": str(net_payable),
        },
        "boxes": serialized_boxes,
    }


def render_tax_return_pack(
    return_data: dict[str, Any], fmt: Literal["csv", "html"]
) -> tuple[str, str, bytes]:
    regime = return_data["regime"]
    ps = return_data["period_start"]
    pe = return_data["period_end"]
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(
            [
                "Box",
                "Jurisdiction",
                "Description",
                "Direction",
                "TaxableBase",
                "TaxAmount",
                "Documents",
            ]
        )
        for b in return_data["boxes"]:
            w.writerow(
                [
                    b["box"],
                    b["jurisdiction"],
                    b["label"],
                    b["direction"],
                    b["taxable_base"],
                    b["tax_amount"],
                    b["document_count"],
                ]
            )
        w.writerow([])
        w.writerow(["SUMMARY", "", "Output Tax", "", "", return_data["totals"]["output_tax"], ""])
        w.writerow(["SUMMARY", "", "Input Tax", "", "", return_data["totals"]["input_tax"], ""])
        w.writerow(
            ["SUMMARY", "", "Withholding Tax", "", "", return_data["totals"]["withholding_tax"], ""]
        )
        w.writerow(["SUMMARY", "", "Net Payable", "", "", return_data["totals"]["net_payable"], ""])
        return (
            f"tax-return-{regime}-{ps}-to-{pe}.csv",
            "text/csv; charset=utf-8",
            buf.getvalue().encode("utf-8"),
        )

    rows_html = "".join(
        f"<tr><td>{html.escape(b['box'])}</td><td>{html.escape(b['jurisdiction'])}</td>"
        f"<td>{html.escape(b['label'])}</td><td>{html.escape(b['direction'])}</td>"
        f"<td style='text-align:right'>{html.escape(b['taxable_base'])}</td>"
        f"<td style='text-align:right'>{html.escape(b['tax_amount'])}</td></tr>"
        for b in return_data["boxes"]
    )
    doc = (
        "<!doctype html><meta charset='utf-8'>"
        f"<title>Statutory Tax Return — {html.escape(regime.upper())}</title>"
        "<style>body{font-family:system-ui,sans-serif;padding:24px;max-width:960px;margin:auto}"
        "table{width:100%;border-collapse:collapse;margin-top:16px}"
        "th,td{border:1px solid #d1d5db;padding:8px 10px;font-size:13px}"
        "th{background:#f3f4f6;text-align:left}</style>"
        f"<h1>Statutory Tax Return ({html.escape(regime.upper())})</h1>"
        f"<p><strong>Entity:</strong> {html.escape(return_data['business_name'])} · "
        f"<strong>Tax ID:</strong> {html.escape(return_data['seller_tax_number'] or 'Not set')} · "
        f"<strong>Period:</strong> {html.escape(ps)} to {html.escape(pe)} · "
        f"<strong>Currency:</strong> {html.escape(return_data['currency'])}</p>"
        "<table><thead><tr><th>Return Box</th><th>Jurisdiction</th><th>Description</th>"
        "<th>Direction</th><th>Taxable Base</th><th>Tax Amount</th></tr></thead>"
        f"<tbody>{rows_html}</tbody></table>"
        "<p style='margin-top:18px'><strong>Output Tax:</strong> "
        f"{html.escape(return_data['totals']['output_tax'])} · "
        f"<strong>Input Tax:</strong> {html.escape(return_data['totals']['input_tax'])} · "
        f"<strong>Withholding:</strong> {html.escape(return_data['totals']['withholding_tax'])} · "
        f"<strong>Net Tax Payable:</strong> {html.escape(return_data['totals']['net_payable'])}</p>"
    )
    return (
        f"tax-return-{regime}-{ps}-to-{pe}.html",
        "text/html; charset=utf-8",
        doc.encode("utf-8"),
    )


def list_filing_calendar(db: Session, bid: UUID) -> list[dict[str, Any]]:
    rows = (
        db.execute(
            text(
                """
                SELECT id, jurisdiction, period_label, period_start, period_end,
                       due_date, status, reminded_7d_at, reminded_2d_at, filed_at, notes
                FROM app.tax_filing_calendar
                WHERE business_id = :bid
                ORDER BY due_date ASC
                LIMIT 100
                """
            ),
            {"bid": bid},
        )
        .mappings()
        .all()
    )
    return [
        {
            "id": str(r["id"]),
            "jurisdiction": str(r["jurisdiction"]),
            "period_label": str(r["period_label"]),
            "period_start": r["period_start"].isoformat(),
            "period_end": r["period_end"].isoformat(),
            "due_date": r["due_date"].isoformat(),
            "status": str(r["status"]),
            "filed_at": r["filed_at"].isoformat() if r["filed_at"] else None,
            "notes": str(r["notes"] or ""),
        }
        for r in rows
    ]


def update_filing_calendar_entry(
    db: Session,
    who: Principal,
    bid: UUID,
    entry_id: UUID,
    data: FilingCalendarUpdate,
) -> dict[str, Any]:
    authorize(db, who, bid, {"owner", "accountant"})
    row = (
        db.execute(
            text(
                """
                UPDATE app.tax_filing_calendar
                SET status = :st,
                    notes = COALESCE(:notes, notes),
                    filed_at = CASE
                        WHEN :st IN ('filed', 'remitted') THEN COALESCE(filed_at, now())
                        ELSE filed_at
                    END
                WHERE business_id = :bid AND id = :eid
                RETURNING id, jurisdiction, period_label, period_start, period_end,
                          due_date, status, filed_at, notes
                """
            ),
            {"bid": bid, "eid": entry_id, "st": data.status, "notes": data.notes},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise DomainError("ERR_NOT_FOUND", "Filing calendar entry not found.", 404)
    record(db, who.user.id, "tax.filing_updated", bid, entry_id)
    return {
        "id": str(row["id"]),
        "jurisdiction": str(row["jurisdiction"]),
        "period_label": str(row["period_label"]),
        "period_start": row["period_start"].isoformat(),
        "period_end": row["period_end"].isoformat(),
        "due_date": row["due_date"].isoformat(),
        "status": str(row["status"]),
        "filed_at": row["filed_at"].isoformat() if row["filed_at"] else None,
        "notes": str(row["notes"] or ""),
    }


def build_zatca_for_document(
    db: Session,
    settings: Settings,
    bid: UUID,
    document_id: UUID,
) -> dict[str, Any]:
    business = get_business(db, bid)
    seller_vat = (
        db.scalar(
            text("SELECT COALESCE(seller_tax_number, '') FROM app.businesses WHERE id = :bid"),
            {"bid": bid},
        )
        or "300000000000003"
    )
    doc = (
        db.execute(
            text(
                """
                SELECT d.id, d.kind, d.number, d.accounting_date, d.total, d.tax, d.lines,
                       p.name AS buyer_name, COALESCE(p.tax_number, '') AS buyer_vat
                FROM app.trade_documents d
                JOIN app.parties p
                  ON p.business_id = d.business_id AND p.id = d.party_id
                WHERE d.business_id = :bid AND d.id = :did
                """
            ),
            {"bid": bid, "did": document_id},
        )
        .mappings()
        .one_or_none()
    )
    if doc is None:
        raise DomainError("ERR_NOT_FOUND", "Trade document not found.", 404)
    raw_lines = doc["lines"] if isinstance(doc["lines"], list) else json.loads(doc["lines"])
    grand_total = Decimal(str(doc["total"])).quantize(Decimal("0.01"))
    vat_total = Decimal(str(doc["tax"])).quantize(Decimal("0.01"))
    subtotal = (grand_total - vat_total).quantize(Decimal("0.01"))

    # Compute sequential ICV & seed from server signing key (never exposed)
    icv = int(
        db.scalar(
            text(
                """
                SELECT count(*) FROM app.trade_documents
                WHERE business_id = :bid AND kind IN ('invoice', 'sales_receipt')
                  AND accounting_date <= :ad
                """
            ),
            {"bid": bid, "ad": doc["accounting_date"]},
        )
        or 1
    )
    seed = f"{settings.session_signing_key.get_secret_value()}:{bid}"
    return generate_zatca_invoice_bundle(
        invoice_uuid=str(doc["id"]),
        invoice_number=str(doc["number"]),
        issue_date=doc["accounting_date"].isoformat(),
        timestamp_iso=f"{doc['accounting_date'].isoformat()}T12:00:00Z",
        currency=business.currency,
        seller_name=business.name,
        seller_vat_number=str(seller_vat),
        buyer_name=str(doc["buyer_name"]),
        buyer_vat_number=str(doc["buyer_vat"] or ""),
        lines=raw_lines,
        subtotal=subtotal,
        vat_total=vat_total,
        grand_total=grand_total,
        signing_seed=seed,
        previous_invoice_hash=ZATCA_GENESIS_PIH,
        icv=icv,
    )


def run_tax_filing_reminders_scheduled(
    db: Session,
    settings: Settings,
    bid: UUID,
    actor_id: UUID,
    as_of: date,
) -> tuple[int, dict[str, Any]]:
    """Send statutory filing deadline reminders 7 days and 2 days before due date."""
    recipient = db.scalar(
        text(
            """
            SELECT u.email
            FROM app.memberships m
            JOIN app.users u ON u.id = m.user_id
            WHERE m.business_id = :bid AND m.active = true
              AND NOT u.suspended AND u.verified = true
            ORDER BY (m.user_id = :actor) DESC, (m.role = 'owner') DESC
            LIMIT 1
            """
        ),
        {"bid": bid, "actor": actor_id},
    )
    if not recipient:
        return 0, {"reminded": 0, "reason": "no_verified_recipient"}

    rows = (
        db.execute(
            text(
                """
                SELECT id, jurisdiction, period_label, due_date, reminded_7d_at, reminded_2d_at
                FROM app.tax_filing_calendar
                WHERE business_id = :bid
                  AND status IN ('upcoming', 'prepared')
                  AND due_date BETWEEN :today AND :horizon
                ORDER BY due_date ASC
                LIMIT 20
                """
            ),
            {"bid": bid, "today": as_of, "horizon": as_of + timedelta(days=7)},
        )
        .mappings()
        .all()
    )

    reminded = 0
    for r in rows:
        days_left = (r["due_date"] - as_of).days
        window: str | None = None
        if days_left <= 2 and r["reminded_2d_at"] is None:
            window = "2d"
        elif days_left <= 7 and r["reminded_7d_at"] is None:
            window = "7d"
        if window is None:
            continue
        ok, _prov, _errs, _jid = enqueue_workspace_email(
            db,
            settings,
            business_id=bid,
            actor_id=actor_id,
            recipient=str(recipient),
            subject=(
                f"Tax filing reminder: {r['jurisdiction']} {r['period_label']} "
                f"due {r['due_date'].isoformat()}"
            ),
            body_text=(
                f"Statutory tax return {r['jurisdiction']} ({r['period_label']}) "
                f"is due on {r['due_date'].isoformat()} ({days_left} day(s) remaining).\n"
                "Open Tax Returns to review statutory box totals and export your return pack."
            ),
            tag="tax_filing_reminder",
            idempotency_key=f"tax-rem:{r['id']}:{window}",
            prefer_sync=True,
        )
        if ok:
            col = "reminded_2d_at" if window == "2d" else "reminded_7d_at"
            db.execute(
                text(
                    f"UPDATE app.tax_filing_calendar SET {col} = now() "
                    "WHERE business_id = :bid AND id = :id"
                ),
                {"bid": bid, "id": r["id"]},
            )
            reminded += 1
    return reminded, {"as_of": as_of.isoformat(), "checked": len(rows), "reminded": reminded}
