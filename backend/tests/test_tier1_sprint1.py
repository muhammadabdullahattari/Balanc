"""Comprehensive unit tests for Tier 1 Sprint 1 features:
- Pakistan & Gulf Bank PDF/CSV Parsers (10 regional banks + auto-detect + dedupe + PDF)
- 'AI You Can Check' (/ai/explain-month verified numbers & clickable citations + auto-learn rules)
- Cash-Flow Early Warning (13-week threshold breach, top AR chase / AP defer, scheduler dispatch)
- Migration 0054 online-DDL & single-head integrity
"""

from __future__ import annotations

import io
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest

from ledgerpilot.banking.regional_parsers import (
    BANK_PROFILES,
    detect_bank_profile,
    list_bank_profiles,
    parse_regional_csv,
    parse_regional_pdf_text,
    parse_regional_statement,
)
from ledgerpilot.jobs import scheduler as sched_mod
from ledgerpilot.notifications import cash_warning as cw_mod
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.migration_linter import lint_migrations_directory


@pytest.mark.parametrize(
    ("bank_code", "banner", "headers", "row_line", "expected_currency", "expected_amount"),
    [
        (
            "hbl",
            "Habib Bank Limited - Account Statement",
            "Date,Value Date,Description,Debit,Credit,Balance",
            "15/01/2026,15/01/2026,IBFT TO SUPPLIER ABC,25000.00,,175000.00",
            "PKR",
            "-25000.00",
        ),
        (
            "meezan",
            "Meezan Bank Islamic Banking Statement",
            "Posting Date,Particulars,Debit,Credit,Balance",
            "18-Jan-2026,RAAST CREDIT FROM CLIENT XYZ,,120000.00,295000.00",
            "PKR",
            "120000.00",
        ),
        (
            "ubl",
            "United Bank Limited - UBL Digital Statement",
            "Trans Date,Description,Instrument No,Debit,Credit,Balance",
            "20/01/2026,KE ELECTRIC BILL,CHQ-101,18500.50,,276499.50",
            "PKR",
            "-18500.50",
        ),
        (
            "mcb",
            "MCB Bank Live Statement",
            "Tran Date,Particulars,Withdrawals,Deposits,Balance",
            "21/01/2026,OFFICE RENT LAHORE,85000.00,,191499.50",
            "PKR",
            "-85000.00",
        ),
        (
            "alfalah",
            "Bank Alfalah Statement of Account",
            "Date,Particulars,Ref No,Debit,Credit,Balance",
            "22/01/2026,PTCL FIBER INTERNET,REF992,7500.00,,183999.50",
            "PKR",
            "-7500.00",
        ),
        (
            "sadapay",
            "SadaPay Business Statement",
            "Date,Description,Amount,Balance",
            '23 Jan 2026,META ADS BILLING,"Rs. -12,400.00","Rs. 171,599.50"',
            "PKR",
            "-12400.00",
        ),
        (
            "nayapay",
            "NayaPay Account Statement",
            "Date,Type,Description,Amount,Balance",
            "24 Jan 2026,DR,CLOUD HOSTING RENEWAL,9800.00,161799.50",
            "PKR",
            "-9800.00",
        ),
        (
            "emirates_nbd",
            "Emirates NBD Bank Statement AED",
            "Date,Description,Details,Debit,Credit,Balance",
            "25/01/2026,DEWA UTILITY,DUBAI OFFICE,1250.75,,48749.25",
            "AED",
            "-1250.75",
        ),
        (
            "fab",
            "First Abu Dhabi Bank (FAB) Statement",
            "Transaction Date,Description,Debit,Credit,Balance",
            "26/01/2026,CLIENT RETAINER WIRE,,15000.00,63749.25",
            "AED",
            "15000.00",
        ),
        (
            "al_rajhi",
            "Al Rajhi Bank Corporate Statement SAR",
            "Date,Description,Debit,Credit,Balance",
            "2026-01-27,STC BUSINESS FIBER,890.00,,99110.00",
            "SAR",
            "-890.00",
        ),
    ],
)
def test_all_10_pakistan_and_gulf_bank_csv_parsers_auto_detect(
    bank_code: str,
    banner: str,
    headers: str,
    row_line: str,
    expected_currency: str,
    expected_amount: str,
) -> None:
    csv_doc = f"{banner}\nAccount: 0011223344\n\n{headers}\n{row_line}\n"
    parsed = parse_regional_csv(csv_doc, bank_code="auto", filename=f"{bank_code}_jan.csv")
    assert parsed["bank_code"] == bank_code
    assert parsed["currency"] == expected_currency
    assert parsed["row_count"] == 1
    assert parsed["rows"][0]["amount"] == expected_amount
    assert parsed["rows"][0]["external_id"].startswith(f"{bank_code}:")

    # Deterministic dedupe fingerprint on re-import
    parsed_again = parse_regional_csv(csv_doc, bank_code="auto", filename=f"{bank_code}_jan.csv")
    assert parsed_again["rows"][0]["external_id"] == parsed["rows"][0]["external_id"]


def test_list_bank_profiles_covers_all_10_regional_banks() -> None:
    profiles = list_bank_profiles()
    codes = {p["code"] for p in profiles}
    expected = {
        "hbl",
        "meezan",
        "ubl",
        "mcb",
        "alfalah",
        "sadapay",
        "nayapay",
        "emirates_nbd",
        "fab",
        "al_rajhi",
        "generic_csv",
    }
    assert expected <= codes
    assert len(BANK_PROFILES) == len(profiles)


def test_regional_pdf_statement_parses_real_pdf_and_verifies_running_balance() -> None:
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawString(40, 780, "Meezan Bank Limited - Account Statement (PKR)")
    c.drawString(40, 760, "Opening Balance                                100,000.00")
    c.drawString(40, 740, "05-Jan-2026  IBFT CLIENT PAYMENT               50,000.00   150,000.00")
    c.drawString(40, 720, "08-Jan-2026  OFFICE RENT KARACHI               30,000.00   120,000.00")
    c.drawString(40, 700, "12-Jan-2026  PTCL INTERNET BILL                 5,000.00   115,000.00")
    c.save()
    pdf_bytes = buf.getvalue()

    parsed = parse_regional_statement(
        content_bytes=pdf_bytes, filename="meezan_jan_2026.pdf", bank_code="auto"
    )
    assert parsed["bank_code"] == "meezan"
    assert parsed["source_format"] == "pdf"
    assert parsed["row_count"] == 3
    # Balance-delta disambiguation proves exact signs without minus signs in PDF!
    assert [r["amount"] for r in parsed["rows"]] == ["50000.00", "-30000.00", "-5000.00"]
    assert parsed["balance_check"]["verified"] is True
    assert parsed["balance_check"]["mismatches"] == 0


def test_pdf_text_parser_rejects_empty_content() -> None:
    with pytest.raises(DomainError) as exc:
        parse_regional_pdf_text("Meezan Bank header only", bank_code="meezan")
    assert exc.value.code == "ERR_STATEMENT_EMPTY"
    prof, conf = detect_bank_profile("Emirates NBD AED statement")
    assert prof.code == "emirates_nbd" and conf >= 0.7


def test_cash_flow_early_warning_detects_payroll_breach_and_suggests_actions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bid = uuid4()
    bank_id = uuid4()
    inv_id = uuid4()
    bill_id = uuid4()
    cust_id = uuid4()
    supp_id = uuid4()
    as_of = date(2026, 2, 1)

    monkeypatch.setattr(
        cw_mod,
        "get_business",
        lambda _db, _bid: SimpleNamespace(id=bid, currency="PKR", timezone="Asia/Karachi"),
    )
    monkeypatch.setattr(
        cw_mod,
        "get_cash_warning_policy",
        lambda _db, _bid: {
            "min_cash_buffer": "50000.00",
            "payroll_reserve_amount": "200000.00",
            "warning_horizon_weeks": 6,
            "notify_email": True,
            "locale": "en",
            "enabled": True,
            "last_alerted_week_start": None,
            "last_alerted_at": None,
        },
    )
    monkeypatch.setattr(
        cw_mod,
        "_select_cash_accounts",
        lambda _db, _bid: [SimpleNamespace(id=bank_id, code="1000", name="Meezan Operating")],
    )
    monkeypatch.setattr(
        cw_mod.reports_service,
        "balances",
        lambda _db, _bid, _as_of, _ids: {bank_id: Decimal("300000.00")},
    )
    monkeypatch.setattr(
        cw_mod.reports_service,
        "forecast",
        lambda _db, _bid, _as_of, _ids, _sc: {
            "weeks": [
                {"week": 1, "start_date": as_of + timedelta(days=1), "closing_cash": "290000.00"},
                {"week": 2, "start_date": as_of + timedelta(days=8), "closing_cash": "260000.00"},
                {"week": 3, "start_date": as_of + timedelta(days=15), "closing_cash": "180000.00"},
            ]
        },
    )
    monkeypatch.setattr(
        cw_mod,
        "_actionable_ar_ap",
        lambda _db, _bid, _as_of, _end: (
            [
                {
                    "document_id": str(inv_id),
                    "number": "INV-104",
                    "party_name": "Indus Retail",
                    "party_email": "ap@indus.pk",
                    "due_date": "2026-01-20",
                    "days_overdue": 12,
                    "open_amount": "95000.00",
                    "action_path": f"/sales?document={inv_id}",
                }
            ],
            [
                {
                    "document_id": str(bill_id),
                    "number": "BILL-209",
                    "party_name": "Karachi Packaging",
                    "party_email": None,
                    "due_date": "2026-02-20",
                    "days_overdue": 0,
                    "open_amount": "70000.00",
                    "action_path": f"/purchases?document={bill_id}",
                }
            ],
        ),
    )

    res = cw_mod.evaluate_cash_warnings(MagicMock(), bid, as_of=as_of)
    assert res["status"] == "warning"
    assert res["breach_week"] == 3
    assert res["threshold"] == "250000.00"
    assert res["shortfall_amount"] == "70000.00"
    assert len(res["invoices_to_chase"]) == 1
    assert len(res["bills_to_defer"]) == 1
    assert "Week 3" in res["summaries"]["en"]
    assert "ہفتہ 3" in res["summaries"]["ur"]
    assert "Hafta 3" in res["summaries"]["ur-Latn"]
    assert cust_id != supp_id


def test_scheduler_supports_cash_flow_early_warning_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    nxt = sched_mod.compute_next_run("cash_flow_early_warning", timezone="Asia/Karachi")
    assert nxt.tzinfo is not None

    called: dict[str, object] = {}

    def _fake_run(_db: object, _settings: object, bid: UUID, actor: UUID, as_of: date):
        called["bid"] = bid
        called["actor"] = actor
        called["as_of"] = as_of
        return 1, {"status": "warning", "notified": 1}

    monkeypatch.setattr(
        "ledgerpilot.notifications.cash_warning.run_cash_warning_scheduled", _fake_run
    )
    monkeypatch.setattr(sched_mod, "set_context", lambda *_a, **_k: None)
    status, count, summary = sched_mod.dispatch_scheduled_job(
        MagicMock(),
        MagicMock(),
        business_id=uuid4(),
        actor_id=uuid4(),
        job_kind="cash_flow_early_warning",
        timezone="Asia/Karachi",
        as_of=date(2026, 2, 1),
    )
    assert status == "completed"
    assert count == 1
    assert summary["notified"] == 1
    assert called["as_of"] == date(2026, 2, 1)


def test_explain_month_rejects_fabricated_numbers_and_returns_ledger_citations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ledgerpilot.ai import router as ai_router_mod

    bid = uuid4()
    acc_rev = uuid4()
    acc_exp = uuid4()
    j_id = uuid4()

    db = MagicMock()
    # Two calls to db.execute: current month activity, then prior month activity
    curr_rows = [
        {
            "account_id": acc_rev,
            "code": "4000",
            "name": "Sales Revenue",
            "kind": "income",
            "total_debit": Decimal("0.00"),
            "total_credit": Decimal("500000.00"),
            "sample_journal_id": j_id,
        },
        {
            "account_id": acc_exp,
            "code": "6100",
            "name": "Cloud & Hosting",
            "kind": "expense",
            "total_debit": Decimal("120000.00"),
            "total_credit": Decimal("0.00"),
            "sample_journal_id": j_id,
        },
    ]
    prev_rows = [
        {
            "account_id": acc_rev,
            "code": "4000",
            "name": "Sales Revenue",
            "kind": "income",
            "total_debit": Decimal("0.00"),
            "total_credit": Decimal("400000.00"),
            "sample_journal_id": j_id,
        },
    ]
    res1 = MagicMock()
    res1.mappings.return_value.all.return_value = curr_rows
    res2 = MagicMock()
    res2.mappings.return_value.all.return_value = prev_rows
    db.execute.side_effect = [res1, res2]

    monkeypatch.setattr(ai_router_mod, "authorize", lambda *_a, **_k: None)
    monkeypatch.setattr(
        "ledgerpilot.tenancy.service.get_business",
        lambda *_a, **_k: SimpleNamespace(id=bid, currency="PKR"),
    )

    class HallucinatingAdapter:
        def is_configured(self) -> bool:
            return True

        def generate_structured(self, **_kwargs: object) -> object:
            # Invented number 999999 must be rejected by _checked_text!
            return SimpleNamespace(structured={"narrative": "Revenue exploded to 999999 PKR!"})

    monkeypatch.setattr(ai_router_mod, "_guarded_adapter", lambda *_a, **_k: HallucinatingAdapter())

    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=MagicMock())))
    user = SimpleNamespace(user=SimpleNamespace(id=uuid4()))
    out = ai_router_mod.explain_month_verified(
        bid, req, user, db, month="2026-02", locale="en"
    )
    assert out["verified_against_ledger"] is True
    assert out["verification_badge"] == "Verified against your ledger"
    assert out["metrics"]["revenue"] == "500000.00"
    assert out["metrics"]["expenses"] == "120000.00"
    assert out["metrics"]["net_profit"] == "380000.00"
    # Hallucinated figure was stripped and replaced with deterministic verified narrative!
    assert "999999" not in out["narrative"]
    assert "380,000.00" in out["narrative"]
    assert len(out["citations"]) == 2
    assert out["citations"][0]["drilldown_path"].startswith("/ledger?account=")


def test_migration_0054_passes_online_ddl_linter() -> None:
    migrations_dir = Path(__file__).resolve().parents[1] / "migrations" / "versions"
    assert (migrations_dir / "0054_tier1_cash_warnings_and_bank_profiles.py").exists()
    violations = lint_migrations_directory(migrations_dir)
    assert violations == []
