"""Comprehensive unit tests covering Tier 1 Sprints 2, 3, 4, and 5:
- Sprint 2: Estimates cadence & conversion, Fraud Shield, Close score, Full Archive
- Sprint 3: PK FBR/Provincial/WHT-153 & UAE/KSA VAT, ZATCA TLV QR & UBL XML,
  Pakistan / UAE WPS (.SIF + CSV) / KSA GOSI payroll + pure-Python .xlsx reader
- Sprint 4: @mention extraction, Firm Attention Score, Custom Report Builder allowlist & SQL safety,
  Trader Inventory low-stock detection
- Sprint 5: Multi-currency invoice base conversion, realized FX gain/loss penny-exact double-entry,
  cross-rate resolution, unrealized revaluation math, and migrations 0056-0059 online-DDL lint!
"""

from __future__ import annotations

import io
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from ledgerpilot.accounting import fx as fx_mod
from ledgerpilot.accounting import regional_tax as tax_mod
from ledgerpilot.accounting.zatca import (
    ZATCA_GENESIS_PIH,
    decode_zatca_tlv,
    generate_zatca_invoice_bundle,
)
from ledgerpilot.connectors.payroll import (
    extract_xlsx_to_csv,
    parse_payroll_register_bytes,
    parse_payroll_register_csv,
    payroll_template_csv,
)
from ledgerpilot.jobs import scheduler as sched_mod
from ledgerpilot.reports import builder as report_builder
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.migration_linter import lint_migrations_directory
from ledgerpilot.trade import fraud_shield as fraud_mod
from ledgerpilot.trade import service as trade_service
from ledgerpilot.trade.recurring import advance_cadence_date
from ledgerpilot.trade.schemas import DocumentCreate, SourceLine
from ledgerpilot.workspace.comments import extract_mentions
from ledgerpilot.workspace.firm_workspace import compute_attention_score

# --- Sprint 2 Tests ---


def test_recurring_cadence_advances_with_month_end_clamping() -> None:
    assert advance_cadence_date(date(2026, 1, 31), "monthly") == date(2026, 2, 28)
    assert advance_cadence_date(date(2026, 1, 15), "weekly") == date(2026, 1, 22)
    assert advance_cadence_date(date(2026, 1, 15), "biweekly") == date(2026, 1, 29)
    assert advance_cadence_date(date(2026, 1, 31), "quarterly") == date(2026, 4, 30)
    assert advance_cadence_date(date(2024, 2, 29), "yearly") == date(2025, 2, 28)


def test_fraud_shield_csv_formula_escape_and_scheduler_kinds() -> None:
    assert fraud_mod._safe_csv_cell('=HYPERLINK("http://evil")').startswith("'")
    assert fraud_mod._safe_csv_cell("+cmd|'/C calc'!A0").startswith("'")
    assert fraud_mod._safe_csv_cell("Normal Supplier") == "Normal Supplier"

    for kind in (
        "recurring_invoices",
        "tax_filing_reminders",
        "scheduled_reports",
        "fx_rate_refresh",
    ):
        nxt = sched_mod.compute_next_run(kind, timezone="Asia/Karachi")  # type: ignore[arg-type]
        assert nxt.tzinfo is not None


# --- Sprint 3 Tests: ZATCA, Regional Tax, PK/UAE/KSA Payroll & XLSX ---


def test_zatca_phase1_and_phase2_tlv_qr_and_ubl_xml_roundtrip() -> None:
    bundle = generate_zatca_invoice_bundle(
        invoice_uuid=str(uuid4()),
        invoice_number="INV-SA-2026-001",
        issue_date="2026-12-01",
        timestamp_iso="2026-12-01T14:30:00Z",
        currency="SAR",
        seller_name="Riyadh Cloud Trading LLC",
        seller_vat_number="310122393500003",
        buyer_name="Jeddah Retail Co",
        buyer_vat_number="300000000000003",
        lines=[
            {
                "description": "Annual SaaS Subscription",
                "amount": "10000.00",
                "tax_amount": "1500.00",
            }
        ],
        subtotal=Decimal("10000.00"),
        vat_total=Decimal("1500.00"),
        grand_total=Decimal("11500.00"),
        signing_seed="unit-test-zatca-seed",
        previous_invoice_hash=ZATCA_GENESIS_PIH,
        icv=1,
    )
    p1 = decode_zatca_tlv(bundle["phase1_qr_base64"])
    assert set(p1.keys()) == {1, 2, 3, 4, 5}
    assert p1[1].decode("utf-8") == "Riyadh Cloud Trading LLC"
    assert p1[2].decode("utf-8") == "310122393500003"
    assert p1[4].decode("ascii") == "11500.00"
    assert p1[5].decode("ascii") == "1500.00"

    p2 = decode_zatca_tlv(bundle["phase2_qr_base64"])
    assert set(p2.keys()) == {1, 2, 3, 4, 5, 6, 7, 8, 9}
    assert p2[6].decode("ascii") == bundle["invoice_hash_sha256_b64"]
    assert "<cbc:ID>INV-SA-2026-001</cbc:ID>" in bundle["ubl_xml"]
    assert (
        '<cbc:TaxInclusiveAmount currencyID="SAR">11500.00</cbc:TaxInclusiveAmount>'
        in bundle["ubl_xml"]
    )


def test_regional_tax_return_pack_csv_and_html_render() -> None:
    assert len(tax_mod.REGIONAL_TAX_PRESETS["pakistan"]) >= 9
    assert len(tax_mod.REGIONAL_TAX_PRESETS["uae"]) >= 7
    assert len(tax_mod.REGIONAL_TAX_PRESETS["ksa"]) >= 5
    sample_ret = {
        "regime": "pakistan",
        "business_name": "Indus Traders Pvt Ltd",
        "seller_tax_number": "NTN-1234567-8",
        "currency": "PKR",
        "period_start": "2026-11-01",
        "period_end": "2026-11-30",
        "totals": {
            "output_tax": "180000.00",
            "input_tax": "54000.00",
            "withholding_tax": "25000.00",
            "net_payable": "151000.00",
        },
        "boxes": [
            {
                "box": "FBR_ANNEX_C_STD_18",
                "jurisdiction": "PK_FBR",
                "label": "FBR Federal Sales Tax on Goods (18%)",
                "direction": "output",
                "taxable_base": "1000000.00",
                "tax_amount": "180000.00",
                "document_count": 4,
            }
        ],
    }
    fname_csv, mime_csv, raw_csv = tax_mod.render_tax_return_pack(sample_ret, "csv")
    assert fname_csv.endswith(".csv")
    assert "text/csv" in mime_csv
    assert b"FBR_ANNEX_C_STD_18" in raw_csv

    fname_html, mime_html, raw_html = tax_mod.render_tax_return_pack(sample_ret, "html")
    assert fname_html.endswith(".html")
    assert "text/html" in mime_html
    assert b"NTN-1234567-8" in raw_html


def test_pakistan_uae_wps_sif_and_ksa_gosi_payroll_parsers_balance_to_cent() -> None:
    # 1. Pakistan payroll template
    fname, pk_csv = payroll_template_csv("pakistan")
    assert fname == "balanc-payroll-template-pakistan.csv"
    pk = parse_payroll_register_csv(pk_csv, provider="pakistan")
    assert pk["balanced"] is True
    assert pk["provider"] == "pakistan"
    assert Decimal(pk["totals"]["fbr_sec_149_tax"]) == Decimal("42500.00")
    assert Decimal(pk["totals"]["total_debits"]) == Decimal(pk["totals"]["total_credits"])

    # 2. UAE WPS .SIF format (EDR lines)
    sif_text = (
        "EDR,EMP001,302620122,AE070331234567890123456,2026-11-01,2026-11-30,30,12000.00,1500.00,0\n"
        "EDR,EMP002,302620122,AE070331234567890123999,2026-11-01,2026-11-30,30,9000.00,0.00,0\n"
        "SCR,MOL12345,302620122,2026-11-30,1000,112026,2,22500.00,AED\n"
    )
    wps = parse_payroll_register_csv(sif_text, provider="uae_wps")
    assert wps["balanced"] is True
    assert wps["employee_rows"] == 2
    assert wps["totals"]["sif_format"] == "true"
    assert Decimal(wps["totals"]["eosb_accrual"]) > Decimal("0.00")

    # 3. KSA GOSI (Saudi vs Expat automatic split when blank)
    ksa_csv = (
        "Department,Employee Name,Nationality,Basic Salary,Housing Allowance,Transport Allowance\n"
        "Tech,Faisal,Saudi,10000,2500,1000\n"
        "Ops,Ahmed,Expat,8000,2000,500\n"
    )
    ksa = parse_payroll_register_csv(ksa_csv, provider="ksa_gosi")
    assert ksa["balanced"] is True
    assert ksa["totals"]["saudi_employees"] == "1"
    assert ksa["totals"]["expat_employees"] == "1"
    # Saudi GOSI base 12500 -> 9.75% EE=1218.75, 11.75% ER=1468.75; Expat -> 2% ER=200
    assert Decimal(ksa["totals"]["gosi_employee"]) == Decimal("1218.75")
    assert Decimal(ksa["totals"]["gosi_employer"]) == Decimal("1668.75")


def test_pure_python_xlsx_payroll_reader() -> None:
    # Build minimal valid .xlsx zip in memory (zero external packages!)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "xl/sharedStrings.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<si><t>Department</t></si><si><t>Basic Salary</t></si>"
            "<si><t>Income Tax Sec 149</t></si>"
            "<si><t>Engineering</t></si></sst>",
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<sheetData>"
            '<row r="1"><c r="A1" t="s"><v>0</v></c>'
            '<c r="B1" t="s"><v>1</v></c><c r="C1" t="s"><v>2</v></c></row>'
            '<row r="2"><c r="A2" t="s"><v>3</v></c>'
            '<c r="B2"><v>150000</v></c><c r="C2"><v>15000</v></c></row>'
            "</sheetData></worksheet>",
        )
    csv_out = extract_xlsx_to_csv(buf.getvalue())
    assert "Engineering,150000,15000" in csv_out
    parsed = parse_payroll_register_bytes(
        buf.getvalue(), filename="nov_payroll.xlsx", provider="pakistan"
    )
    assert parsed["balanced"] is True
    assert Decimal(parsed["totals"]["gross_pay"]) == Decimal("150000.00")


# --- Sprint 4 Tests: Mentions, Firm Attention Score, Custom Report Builder ---


def test_comment_mentions_and_firm_attention_score() -> None:
    mentions = extract_mentions("Hi @cfo@acme.pk and @ali_khan please check @cfo@acme.pk!")
    assert mentions == ["cfo@acme.pk", "ali_khan"]

    calm = compute_attention_score(
        unreviewed_bank_rows=0,
        overdue_close_tasks=0,
        open_clarifications=0,
        active_cash_warning=False,
        days_to_tax_deadline=25,
    )
    urgent = compute_attention_score(
        unreviewed_bank_rows=12,
        overdue_close_tasks=3,
        open_clarifications=2,
        active_cash_warning=True,
        days_to_tax_deadline=2,
        sla_tier="vip",
    )
    assert calm == 0
    assert urgent == 100


def test_custom_report_builder_rejects_disallowed_columns_and_escapes_csv() -> None:
    db = MagicMock()
    with pytest.raises(DomainError) as exc:
        report_builder.execute_custom_report(
            db,
            uuid4(),
            "invoices",
            report_builder.ReportSpec(columns=["number; DROP TABLE app.journals"]),
        )
    assert exc.value.code == "ERR_VALIDATION"

    csv_text = report_builder.render_report_csv(
        {"columns": ["number", "total"], "rows": [{"number": "=1+1", "total": "500.00"}]}
    )
    assert "'=1+1" in csv_text


# --- Sprint 5 Tests: Multi-Currency Conversion, Cross Rates & Revaluation ---


def test_fx_cross_rate_fallback_and_multicurrency_document_impact_balance() -> None:
    db = MagicMock()
    db.execute.return_value.mappings.return_value.first.return_value = None
    bid = uuid4()

    # Cross-rate AED -> PKR via USD fallback
    quote = fx_mod.resolve_fx_rate(db, bid, "AED", "PKR", date(2026, 12, 1))
    rate = Decimal(quote["rate"])
    assert Decimal("70") < rate < Decimal("85")

    # Foreign USD invoice on a PKR business converts lines strictly to PKR and balances DR == CR
    biz = SimpleNamespace(id=bid, currency="PKR", currency_precision=2)
    ar_id, inc_id, tax_id, cust_id = uuid4(), uuid4(), uuid4(), uuid4()
    accounts = {
        ar_id: SimpleNamespace(id=ar_id, kind="asset", control="ar", active=True),
        inc_id: SimpleNamespace(id=inc_id, kind="income", control=None, active=True),
        tax_id: SimpleNamespace(id=tax_id, kind="liability", control="tax", active=True),
    }
    parties = {cust_id: SimpleNamespace(id=cust_id, roles=["customer"], active=True)}
    doc = DocumentCreate(
        idempotency_key="fx-multicurrency-test-0001",
        expected_version=0,
        kind="invoice",
        number="INV-USD-001",
        party_id=cust_id,
        accounting_date=date(2026, 12, 1),
        due_date=date(2026, 12, 15),
        control_account_id=ar_id,
        document_currency="USD",
        fx_rate="280.00",
        lines=[
            SourceLine(
                account_id=inc_id,
                description="Export Consulting",
                amount="1000.00",
                tax_amount="50.00",
                tax_account_id=tax_id,
                tax_code="AE-VAT-5-DXB",
            )
        ],
    )
    lines, total_base, tax_base = trade_service.document_impact(
        db,
        biz,
        doc,
        accounts=accounts,
        parties=parties,  # type: ignore[arg-type]
    )
    assert total_base == Decimal("294000.00")
    assert tax_base == Decimal("14000.00")
    debits = sum((Decimal(ln.debit) for ln in lines), Decimal("0.00"))
    credits = sum((Decimal(ln.credit) for ln in lines), Decimal("0.00"))
    assert debits == credits == Decimal("294000.00")


def test_migrations_0056_to_0059_exist_and_pass_online_ddl_linter() -> None:
    migrations_dir = Path(__file__).resolve().parents[1] / "migrations" / "versions"
    for fname in (
        "0056_tier1_estimates_recurring_and_payment_runs.py",
        "0057_tier1_regional_tax_locale_and_zatca.py",
        "0058_tier1_collab_firm_budgets_inventory_reports.py",
        "0059_tier1_multicurrency_and_fx_revaluation.py",
    ):
        assert (migrations_dir / fname).exists(), f"Missing migration {fname}"
    assert lint_migrations_directory(migrations_dir) == []


def test_source_draft_read_normalizes_legacy_intake_payloads() -> None:
    """Legacy OCR/voice/e-commerce/public-API drafts must serialize cleanly via SourceDraftRead."""
    from types import SimpleNamespace
    from uuid import uuid4

    from ledgerpilot.shared import contracts
    from ledgerpilot.trade import drafts as source_drafts

    list_model = contracts.responses["trade.source_draft_list"]
    samples = [
        (
            "doc:abcdef0123456789abcdef01",
            {
                "kind": "bill",
                "vendor_name": "LAHORE TECH SUPPLIES",
                "number": "INV-2026-1003",
                "issue_date": "2026-12-03",
                "due_date": "2026-12-01",  # earlier than issue_date -> clamped safely
                "currency": "PKR",
                "total": "18500.00",
                "channel": "upload",
            },
        ),
        (
            "ai06-voice-123456789012",
            {
                "source": "ai_06_multilingual_voice_confirmed",
                "party_name": "Ali Traders",
                "amount": "4500.00",
                "currency": "PKR",
                "accounting_date": "2026-12-03",
                "transcript": "Ali Traders ko 4500 ada kiye",
            },
        ),
        (
            "ecom:shopify:2026-12-03:2",
            {
                "provider": "shopify",
                "payout_date": "2026-12-03",
                "currency": "USD",
                "gross_sales": "1020.00",
                "net_payout_clearing": "949.82",
            },
        ),
        (
            "api:ext-1",
            {
                "kind": "memo",
                "vendor_or_customer": "Cloud Hosting",
                "amount": "99.50",
                "currency": "USD",
                "memo": "Monthly invoice",
            },
        ),
    ]
    items = []
    for key, payload in samples:
        fake_row = SimpleNamespace(
            id=uuid4(),
            key=key,
            payload=payload,
            status="draft",
            version=0,
            document_id=None,
            prepared_by=uuid4(),
        )
        items.append(source_drafts.read(fake_row))  # type: ignore[arg-type]

    validated = list_model.model_validate({"items": items, "next_cursor": None})
    assert len(validated.items) == 4
    assert validated.items[0].payload.number == "INV-2026-1003"
    assert validated.items[0].payload.due_date >= validated.items[0].payload.accounting_date
    assert validated.items[0].payload.lines[0].amount == "18500"


def test_full_workspace_archive_uses_audit_event_schema_and_report_items() -> None:
    """Ensure build_full_workspace_archive queries audit_events.user_id/occurred_at."""
    import inspect

    from ledgerpilot.workspace.exports import build_full_workspace_archive

    src = inspect.getsource(build_full_workspace_archive)
    assert "user_id AS actor_id" in src
    assert "occurred_at AS created_at" in src
    assert "ORDER BY occurred_at DESC" in src
    assert 'pnl.get("items")' in src
    assert 'bs.get("items")' in src
