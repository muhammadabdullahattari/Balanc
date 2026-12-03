"""File-based Payroll Register Parser (Gusto, ADP, Paychex, Rippling, Pakistan, UAE WPS, KSA GOSI).

100% free pure-Python parser supporting CSV, UAE WPS .SIF, and Excel .XLSX (stdlib zipfile + XML).
Produces balanced department-level payroll journals with statutory taxes, EOBI/PESSI/PF/Gratuity,
UAE WPS EOSB, and Saudi/Expat GOSI splits.
"""

from __future__ import annotations

import csv
import io
import zipfile
from decimal import Decimal, InvalidOperation
from typing import Any
from xml.etree import ElementTree as ET

from ledgerpilot.shared.errors import DomainError

SUPPORTED_PAYROLL_PROVIDERS = {
    "gusto",
    "adp",
    "paychex",
    "rippling",
    "generic",
    "pakistan",
    "uae_wps",
    "ksa_gosi",
}

PAYROLL_TEMPLATES: dict[str, str] = {
    "pakistan": (
        "Department,Employee Name,Basic Salary,House Rent,Utilities Medical,Overtime,"
        "Income Tax Sec 149,EOBI Employee,EOBI Employer,PESSI SESSI Employer,"
        "Provident Fund Employee,Provident Fund Employer,Gratuity Accrual,Loan Recovery,Net Pay\n"
        "Engineering,Ali Hassan,200000,80000,20000,15000,32000,370,1850,1500,"
        "15000,15000,16667,10000,257630\n"
        "Operations,Ayesha Khan,120000,48000,12000,0,10500,370,1850,1500,9000,9000,10000,0,160130\n"
    ),
    "uae_wps": (
        "Department,Employee Name,Basic Salary,Housing Allowance,Transport Allowance,"
        "Variable Pay,Deductions,EOSB Accrual,Net Pay\n"
        "Sales,Omar Al Mansoori,12000,4000,1500,2000,500,1000,19000\n"
        "Operations,Fatima Noor,9000,3000,1000,500,0,750,13500\n"
    ),
    "ksa_gosi": (
        "Department,Employee Name,Nationality,Basic Salary,Housing Allowance,Transport Allowance,"
        "GOSI Employee,GOSI Employer,EOSB Accrual,Other Deductions,Net Pay\n"
        "Engineering,Faisal Al Saud,Saudi,14000,3500,1500,1706.25,2056.25,729.17,0,17293.75\n"
        "Finance,Bilal Ahmed,Expat,10000,2500,1000,0,250,520.83,200,13300\n"
    ),
    "generic": (
        "Department,Employee Name,Gross Pay,Employer Tax,Employee Tax,"
        "401k Employee,401k Employer,Health Employee,Health Employer,Net Pay\n"
        "Engineering,Jane Doe,10000,765,2200,500,400,250,600,7050\n"
    ),
}


def payroll_template_csv(regime: str) -> tuple[str, str]:
    key = regime.strip().lower()
    if key not in PAYROLL_TEMPLATES:
        raise DomainError(
            "ERR_VALIDATION",
            f"Unsupported payroll template regime '{regime}'. "
            "Choose pakistan, uae_wps, ksa_gosi, or generic.",
            422,
        )
    return f"balanc-payroll-template-{key}.csv", PAYROLL_TEMPLATES[key]


def extract_xlsx_to_csv(raw_bytes: bytes) -> str:
    """Pure-Python stdlib .xlsx first-sheet reader (zero external dependencies)."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
    except zipfile.BadZipFile as exc:
        raise DomainError("ERR_VALIDATION", "Invalid Excel .xlsx file.", 422) from exc

    with zf:
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.iter():
                if si.tag.endswith("}si") or si.tag == "si":
                    parts = [
                        t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"
                    ]
                    shared_strings.append("".join(parts))

        sheet_candidates = sorted(
            n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
        )
        if not sheet_candidates:
            raise DomainError("ERR_VALIDATION", "Excel workbook has no worksheets.", 422)

        sheet_root = ET.fromstring(zf.read(sheet_candidates[0]))

        def _col_index(cell_ref: str) -> int:
            letters = "".join(ch for ch in cell_ref if ch.isalpha()).upper()
            idx = 0
            for ch in letters:
                idx = idx * 26 + (ord(ch) - ord("A") + 1)
            return max(0, idx - 1)

        rows_out: list[list[str]] = []
        for row_el in sheet_root.iter():
            if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                continue
            row_map: dict[int, str] = {}
            max_col = -1
            for c_el in row_el:
                if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                    continue
                ref = c_el.attrib.get("r", "")
                c_idx = _col_index(ref) if ref else (max_col + 1)
                c_type = c_el.attrib.get("t", "")
                val = ""
                if c_type == "inlineStr":
                    val = "".join(
                        t.text or "" for t in c_el.iter() if t.tag.endswith("}t") or t.tag == "t"
                    )
                else:
                    v_el = next((ch for ch in c_el if ch.tag.endswith("}v") or ch.tag == "v"), None)
                    if v_el is not None and v_el.text is not None:
                        if c_type == "s":
                            si_idx = int(v_el.text)
                            val = (
                                shared_strings[si_idx] if 0 <= si_idx < len(shared_strings) else ""
                            )
                        else:
                            val = v_el.text
                row_map[c_idx] = val.strip()
                max_col = max(max_col, c_idx)
            if max_col >= 0:
                row_vals = [row_map.get(i, "") for i in range(max_col + 1)]
                if any(cell != "" for cell in row_vals):
                    rows_out.append(row_vals)

    if not rows_out:
        raise DomainError("ERR_VALIDATION", "Excel sheet contains no rows.", 422)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerows(rows_out)
    return buf.getvalue()


def _dec(val: Any) -> Decimal:
    raw = (
        str(val or "0")
        .strip()
        .replace("$", "")
        .replace("PKR", "")
        .replace("Rs.", "")
        .replace("AED", "")
        .replace("SAR", "")
        .replace(",", "")
        .strip()
    )
    if not raw or raw in {"-", "N/A", "null"}:
        return Decimal("0.00")
    try:
        return Decimal(raw).quantize(Decimal("0.01"))
    except InvalidOperation:
        return Decimal("0.00")


def _col(row: dict[str, str], *candidates: str) -> Decimal:
    lowered = {k.strip().lower(): v for k, v in row.items() if k is not None}
    for cand in candidates:
        for k, v in lowered.items():
            if cand in k:
                return _dec(v)
    return Decimal("0.00")


def _str_col(row: dict[str, str], *candidates: str, default: str = "General") -> str:
    lowered = {k.strip().lower(): v for k, v in row.items() if k is not None}
    for cand in candidates:
        for k, v in lowered.items():
            if cand in k and str(v or "").strip():
                return str(v).strip()[:80]
    return default


def _finalize_balanced_journal(
    *,
    provider: str,
    employee_rows: int,
    dept_gross: dict[str, Decimal],
    lines: list[dict[str, str]],
    totals_extra: dict[str, str],
    total_net: Decimal,
    bank_withdrawal_amount: Decimal | None,
) -> dict[str, Any]:
    total_debits = sum((Decimal(ln["debit"]) for ln in lines), Decimal("0.00")).quantize(
        Decimal("0.01")
    )
    total_credits = sum((Decimal(ln["credit"]) for ln in lines), Decimal("0.00")).quantize(
        Decimal("0.01")
    )
    imbalance = (total_debits - total_credits).quantize(Decimal("0.01"))
    if imbalance != Decimal("0.00"):
        if imbalance > Decimal("0.00"):
            lines.append(
                {
                    "account": "Other Payroll Deductions Payable",
                    "debit": "0.00",
                    "credit": str(imbalance),
                }
            )
            total_credits = (total_credits + imbalance).quantize(Decimal("0.01"))
        else:
            adj = abs(imbalance)
            lines.append(
                {"account": "Payroll Rounding & Adjustments", "debit": str(adj), "credit": "0.00"}
            )
            total_debits = (total_debits + adj).quantize(Decimal("0.01"))

    bank_match: dict[str, Any] | None = None
    if bank_withdrawal_amount is not None:
        bw = abs(Decimal(str(bank_withdrawal_amount))).quantize(Decimal("0.01"))
        diff = (bw - total_net).quantize(Decimal("0.01"))
        bank_match = {
            "bank_withdrawal_amount": str(bw),
            "expected_net_payroll": str(total_net),
            "difference": str(diff),
            "matched_to_cent": diff == Decimal("0.00"),
        }

    return {
        "provider": provider,
        "employee_rows": employee_rows,
        "departments": {k: str(v) for k, v in sorted(dept_gross.items())},
        "totals": {
            **totals_extra,
            "net_pay": str(total_net.quantize(Decimal("0.01"))),
            "total_debits": str(total_debits),
            "total_credits": str(total_credits),
        },
        "balanced": total_debits == total_credits,
        "bank_match": bank_match,
        "journal_lines": lines,
    }


def _parse_pakistan_payroll(
    rows: list[dict[str, str]], bank_withdrawal_amount: Decimal | None
) -> dict[str, Any]:
    dept_gross: dict[str, Decimal] = {}
    total_gross = Decimal("0.00")
    total_sec149 = Decimal("0.00")
    total_eobi_ee = Decimal("0.00")
    total_eobi_er = Decimal("0.00")
    total_pessi = Decimal("0.00")
    total_pf_ee = Decimal("0.00")
    total_pf_er = Decimal("0.00")
    total_gratuity = Decimal("0.00")
    total_loans = Decimal("0.00")
    total_net = Decimal("0.00")

    for r in rows:
        dept = _str_col(r, "department", "dept", "team", default="General")
        basic = _col(r, "basic salary", "basic")
        hra = _col(r, "house rent", "hra")
        util = _col(r, "utilities", "medical")
        ot = _col(r, "overtime", "allowance")
        gross = _col(r, "gross pay", "gross salary", "gross")
        if gross == Decimal("0.00"):
            gross = (basic + hra + util + ot).quantize(Decimal("0.01"))
        sec149 = _col(r, "sec 149", "income tax", "wht", "tax withheld")
        eobi_ee = _col(r, "eobi employee", "eobi ee")
        eobi_er = _col(r, "eobi employer", "eobi er")
        pessi = _col(r, "pessi", "sessi", "social security")
        pf_ee = _col(r, "provident fund employee", "pf employee", "pf ee")
        pf_er = _col(r, "provident fund employer", "pf employer", "pf er")
        gratuity = _col(r, "gratuity")
        loans = _col(r, "loan recovery", "advance recovery", "loan", "advance")
        net = _col(r, "net pay", "net salary", "net")
        if net == Decimal("0.00") and gross > Decimal("0.00"):
            net = (gross - sec149 - eobi_ee - pf_ee - loans).quantize(Decimal("0.01"))

        dept_gross[dept] = (dept_gross.get(dept, Decimal("0.00")) + gross).quantize(Decimal("0.01"))
        total_gross += gross
        total_sec149 += sec149
        total_eobi_ee += eobi_ee
        total_eobi_er += eobi_er
        total_pessi += pessi
        total_pf_ee += pf_ee
        total_pf_er += pf_er
        total_gratuity += gratuity
        total_loans += loans
        total_net += net

    if total_gross <= Decimal("0.00"):
        raise DomainError(
            "ERR_VALIDATION", "Pakistan payroll total gross pay must be positive.", 422
        )

    lines: list[dict[str, str]] = []
    for dept, amt in sorted(dept_gross.items()):
        if amt > Decimal("0.00"):
            lines.append(
                {"account": f"Salaries & Wages - {dept}", "debit": str(amt), "credit": "0.00"}
            )
    if total_eobi_er > Decimal("0.00"):
        lines.append(
            {
                "account": "EOBI Employer Contribution Expense",
                "debit": str(total_eobi_er),
                "credit": "0.00",
            }
        )
    if total_pessi > Decimal("0.00"):
        lines.append(
            {
                "account": "PESSI / SESSI Employer Expense",
                "debit": str(total_pessi),
                "credit": "0.00",
            }
        )
    if total_pf_er > Decimal("0.00"):
        lines.append(
            {
                "account": "Provident Fund Employer Expense",
                "debit": str(total_pf_er),
                "credit": "0.00",
            }
        )
    if total_gratuity > Decimal("0.00"):
        lines.append(
            {"account": "Staff Gratuity Expense", "debit": str(total_gratuity), "credit": "0.00"}
        )

    if total_net > Decimal("0.00"):
        lines.append(
            {
                "account": "Bank / Net Salaries Payable (PKR)",
                "debit": "0.00",
                "credit": str(total_net),
            }
        )
    if total_sec149 > Decimal("0.00"):
        lines.append(
            {
                "account": "FBR Sec 149 Income Tax Withheld Payable",
                "debit": "0.00",
                "credit": str(total_sec149),
            }
        )
    if (total_eobi_ee + total_eobi_er) > Decimal("0.00"):
        lines.append(
            {
                "account": "EOBI Payable",
                "debit": "0.00",
                "credit": str((total_eobi_ee + total_eobi_er).quantize(Decimal("0.01"))),
            }
        )
    if total_pessi > Decimal("0.00"):
        lines.append(
            {"account": "PESSI / SESSI Payable", "debit": "0.00", "credit": str(total_pessi)}
        )
    if (total_pf_ee + total_pf_er) > Decimal("0.00"):
        lines.append(
            {
                "account": "Provident Fund Payable",
                "debit": "0.00",
                "credit": str((total_pf_ee + total_pf_er).quantize(Decimal("0.01"))),
            }
        )
    if total_gratuity > Decimal("0.00"):
        lines.append(
            {
                "account": "Provision for Staff Gratuity",
                "debit": "0.00",
                "credit": str(total_gratuity),
            }
        )
    if total_loans > Decimal("0.00"):
        lines.append(
            {
                "account": "Employee Loans & Advances Receivable",
                "debit": "0.00",
                "credit": str(total_loans),
            }
        )

    return _finalize_balanced_journal(
        provider="pakistan",
        employee_rows=len(rows),
        dept_gross=dept_gross,
        lines=lines,
        totals_extra={
            "gross_pay": str(total_gross),
            "fbr_sec_149_tax": str(total_sec149),
            "eobi_total": str((total_eobi_ee + total_eobi_er).quantize(Decimal("0.01"))),
            "pessi_sessi": str(total_pessi),
            "provident_fund_total": str((total_pf_ee + total_pf_er).quantize(Decimal("0.01"))),
            "gratuity_accrual": str(total_gratuity),
            "loan_recoveries": str(total_loans),
        },
        total_net=total_net,
        bank_withdrawal_amount=bank_withdrawal_amount,
    )


def _parse_uae_wps(raw_text: str, bank_withdrawal_amount: Decimal | None) -> dict[str, Any]:
    """Parse UAE WPS .SIF (EDR lines) OR CSV salary sheet with EOSB monthly accrual."""
    dept_gross: dict[str, Decimal] = {}
    total_gross = Decimal("0.00")
    total_deductions = Decimal("0.00")
    total_eosb = Decimal("0.00")
    total_net = Decimal("0.00")
    emp_count = 0

    raw_lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
    edr_lines = [ln for ln in raw_lines if ln.upper().startswith("EDR,")]
    if edr_lines:
        # UAE WPS SIF EDR: EDR,EmpID,BankCode,IBAN,Start,End,Days,Fixed,Variable,Leave
        for ln in edr_lines:
            parts = [p.strip() for p in next(csv.reader([ln]))]
            fixed = _dec(parts[7]) if len(parts) > 7 else Decimal("0.00")
            variable = _dec(parts[8]) if len(parts) > 8 else Decimal("0.00")
            gross = (fixed + variable).quantize(Decimal("0.01"))
            # UAE Labour Law standard 21/360 monthly EOSB accrual on basic/fixed salary (~5.833%)
            eosb = (fixed * Decimal("21") / Decimal("360")).quantize(Decimal("0.01"))
            dept_gross["WPS Payroll"] = (
                dept_gross.get("WPS Payroll", Decimal("0.00")) + gross
            ).quantize(Decimal("0.01"))
            total_gross += gross
            total_eosb += eosb
            total_net += gross
            emp_count += 1
    else:
        rows = list(csv.DictReader(io.StringIO(raw_text.strip())))
        if not rows:
            raise DomainError("ERR_VALIDATION", "UAE WPS register has no rows.", 422)
        for r in rows:
            dept = _str_col(r, "department", "dept", default="General")
            basic = _col(r, "basic salary", "basic")
            housing = _col(r, "housing")
            transport = _col(r, "transport")
            variable = _col(r, "variable", "bonus", "overtime")
            gross = _col(r, "gross")
            if gross == Decimal("0.00"):
                gross = (basic + housing + transport + variable).quantize(Decimal("0.01"))
            ded = _col(r, "deduction", "recovery", "absence")
            eosb = _col(r, "eosb", "gratuity", "end of service")
            if eosb == Decimal("0.00") and basic > Decimal("0.00"):
                eosb = (basic * Decimal("21") / Decimal("360")).quantize(Decimal("0.01"))
            net = _col(r, "net pay", "net salary", "net")
            if net == Decimal("0.00") and gross > Decimal("0.00"):
                net = (gross - ded).quantize(Decimal("0.01"))
            dept_gross[dept] = (dept_gross.get(dept, Decimal("0.00")) + gross).quantize(
                Decimal("0.01")
            )
            total_gross += gross
            total_deductions += ded
            total_eosb += eosb
            total_net += net
            emp_count += 1

    if total_gross <= Decimal("0.00"):
        raise DomainError("ERR_VALIDATION", "UAE WPS total gross salary must be positive.", 422)

    lines: list[dict[str, str]] = []
    for dept, amt in sorted(dept_gross.items()):
        if amt > Decimal("0.00"):
            lines.append(
                {"account": f"Salaries & Allowances - {dept}", "debit": str(amt), "credit": "0.00"}
            )
    if total_eosb > Decimal("0.00"):
        lines.append(
            {
                "account": "End-of-Service Benefits (EOSB) Expense",
                "debit": str(total_eosb),
                "credit": "0.00",
            }
        )
    if total_net > Decimal("0.00"):
        lines.append(
            {
                "account": "UAE WPS Bank Clearing / Net Payable (AED)",
                "debit": "0.00",
                "credit": str(total_net),
            }
        )
    if total_deductions > Decimal("0.00"):
        lines.append(
            {
                "account": "Employee Deductions & Advances",
                "debit": "0.00",
                "credit": str(total_deductions),
            }
        )
    if total_eosb > Decimal("0.00"):
        lines.append(
            {
                "account": "Provision for End-of-Service Benefits (EOSB)",
                "debit": "0.00",
                "credit": str(total_eosb),
            }
        )

    return _finalize_balanced_journal(
        provider="uae_wps",
        employee_rows=emp_count,
        dept_gross=dept_gross,
        lines=lines,
        totals_extra={
            "gross_pay": str(total_gross),
            "deductions": str(total_deductions),
            "eosb_accrual": str(total_eosb),
            "sif_format": str(bool(edr_lines)).lower(),
        },
        total_net=total_net,
        bank_withdrawal_amount=bank_withdrawal_amount,
    )


def _parse_ksa_gosi(
    rows: list[dict[str, str]], bank_withdrawal_amount: Decimal | None
) -> dict[str, Any]:
    dept_gross: dict[str, Decimal] = {}
    total_gross = Decimal("0.00")
    total_gosi_ee = Decimal("0.00")
    total_gosi_er = Decimal("0.00")
    total_eosb = Decimal("0.00")
    total_other_ded = Decimal("0.00")
    total_net = Decimal("0.00")
    saudi_count = 0
    expat_count = 0

    for r in rows:
        dept = _str_col(r, "department", "dept", default="General")
        nat = _str_col(r, "nationality", "citizen", "status", default="expat").lower()
        is_saudi = "saudi" in nat or nat in {"sa", "ksa", "national"}
        if is_saudi:
            saudi_count += 1
        else:
            expat_count += 1

        basic = _col(r, "basic salary", "basic")
        housing = _col(r, "housing")
        transport = _col(r, "transport")
        gross = _col(r, "gross")
        if gross == Decimal("0.00"):
            gross = (basic + housing + transport).quantize(Decimal("0.01"))
        gosi_base = (basic + housing).quantize(Decimal("0.01"))
        gosi_ee = _col(r, "gosi employee", "gosi ee")
        gosi_er = _col(r, "gosi employer", "gosi er")
        if (
            gosi_ee == Decimal("0.00")
            and gosi_er == Decimal("0.00")
            and gosi_base > Decimal("0.00")
        ):
            if is_saudi:
                gosi_ee = (gosi_base * Decimal("0.0975")).quantize(Decimal("0.01"))
                gosi_er = (gosi_base * Decimal("0.1175")).quantize(Decimal("0.01"))
            else:
                gosi_er = (gosi_base * Decimal("0.0200")).quantize(Decimal("0.01"))
        eosb = _col(r, "eosb", "end of service", "gratuity")
        if eosb == Decimal("0.00") and gross > Decimal("0.00"):
            eosb = (gross / Decimal("24")).quantize(Decimal("0.01"))
        other_ded = _col(r, "other deduction", "deduction", "loan")
        net = _col(r, "net pay", "net salary", "net")
        if net == Decimal("0.00") and gross > Decimal("0.00"):
            net = (gross - gosi_ee - other_ded).quantize(Decimal("0.01"))

        dept_gross[dept] = (dept_gross.get(dept, Decimal("0.00")) + gross).quantize(Decimal("0.01"))
        total_gross += gross
        total_gosi_ee += gosi_ee
        total_gosi_er += gosi_er
        total_eosb += eosb
        total_other_ded += other_ded
        total_net += net

    if total_gross <= Decimal("0.00"):
        raise DomainError(
            "ERR_VALIDATION", "KSA GOSI payroll total gross pay must be positive.", 422
        )

    lines: list[dict[str, str]] = []
    for dept, amt in sorted(dept_gross.items()):
        if amt > Decimal("0.00"):
            lines.append(
                {"account": f"Salaries & Allowances - {dept}", "debit": str(amt), "credit": "0.00"}
            )
    if total_gosi_er > Decimal("0.00"):
        lines.append(
            {
                "account": "GOSI Employer Contribution Expense",
                "debit": str(total_gosi_er),
                "credit": "0.00",
            }
        )
    if total_eosb > Decimal("0.00"):
        lines.append(
            {
                "account": "KSA End-of-Service Benefits (EOSB) Expense",
                "debit": str(total_eosb),
                "credit": "0.00",
            }
        )
    if total_net > Decimal("0.00"):
        lines.append(
            {
                "account": "Bank / Net Salaries Payable (SAR)",
                "debit": "0.00",
                "credit": str(total_net),
            }
        )
    if (total_gosi_ee + total_gosi_er) > Decimal("0.00"):
        lines.append(
            {
                "account": "GOSI Contributions Payable",
                "debit": "0.00",
                "credit": str((total_gosi_ee + total_gosi_er).quantize(Decimal("0.01"))),
            }
        )
    if total_eosb > Decimal("0.00"):
        lines.append(
            {"account": "Provision for KSA EOSB", "debit": "0.00", "credit": str(total_eosb)}
        )
    if total_other_ded > Decimal("0.00"):
        lines.append(
            {
                "account": "Employee Deductions Payable",
                "debit": "0.00",
                "credit": str(total_other_ded),
            }
        )

    return _finalize_balanced_journal(
        provider="ksa_gosi",
        employee_rows=len(rows),
        dept_gross=dept_gross,
        lines=lines,
        totals_extra={
            "gross_pay": str(total_gross),
            "gosi_employee": str(total_gosi_ee),
            "gosi_employer": str(total_gosi_er),
            "eosb_accrual": str(total_eosb),
            "saudi_employees": str(saudi_count),
            "expat_employees": str(expat_count),
        },
        total_net=total_net,
        bank_withdrawal_amount=bank_withdrawal_amount,
    )


def parse_payroll_register_csv(
    csv_text: str,
    *,
    provider: str = "gusto",
    bank_withdrawal_amount: Decimal | None = None,
) -> dict[str, Any]:
    """Parse US (Gusto/ADP/Paychex/Rippling) or PK/UAE/KSA payroll registers."""
    prov = provider.strip().lower()
    if prov not in SUPPORTED_PAYROLL_PROVIDERS:
        raise DomainError(
            "ERR_VALIDATION",
            "Payroll provider must be gusto, adp, paychex, rippling, generic, "
            "pakistan, uae_wps, or ksa_gosi.",
            422,
        )
    if prov == "uae_wps":
        return _parse_uae_wps(csv_text, bank_withdrawal_amount)

    reader = csv.DictReader(io.StringIO(csv_text.strip()))
    rows = list(reader)
    if not rows:
        raise DomainError("ERR_VALIDATION", "Payroll register CSV has no data rows.", 422)

    if prov == "pakistan":
        return _parse_pakistan_payroll(rows, bank_withdrawal_amount)
    if prov == "ksa_gosi":
        return _parse_ksa_gosi(rows, bank_withdrawal_amount)

    dept_gross: dict[str, Decimal] = {}
    total_gross = Decimal("0.00")
    total_er_tax = Decimal("0.00")
    total_ee_tax = Decimal("0.00")
    total_401k_ee = Decimal("0.00")
    total_401k_er = Decimal("0.00")
    total_health_ee = Decimal("0.00")
    total_health_er = Decimal("0.00")
    total_net = Decimal("0.00")

    for r in rows:
        dept = _str_col(r, "department", "dept", "cost center", "team", default="General")
        gross = _col(r, "gross pay", "gross wages", "gross")
        er_tax = _col(r, "employer tax", "er tax", "er fica", "company tax")
        ee_tax = _col(r, "employee tax", "ee tax", "withholding", "fed tax")
        k401_ee = _col(r, "401k employee", "401(k) employee", "401k ee", "401k deferral")
        k401_er = _col(r, "401k employer", "401(k) employer", "401k match", "401k er")
        health_ee = _col(r, "health employee", "medical ee", "health ee")
        health_er = _col(r, "health employer", "medical er", "health er", "employer health")
        net = _col(r, "net pay", "net wages", "net")
        if net == Decimal("0.00") and gross > Decimal("0.00"):
            net = (gross - ee_tax - k401_ee - health_ee).quantize(Decimal("0.01"))

        dept_gross[dept] = (dept_gross.get(dept, Decimal("0.00")) + gross).quantize(Decimal("0.01"))
        total_gross += gross
        total_er_tax += er_tax
        total_ee_tax += ee_tax
        total_401k_ee += k401_ee
        total_401k_er += k401_er
        total_health_ee += health_ee
        total_health_er += health_er
        total_net += net

    if total_gross <= Decimal("0.00"):
        raise DomainError(
            "ERR_VALIDATION", "Payroll register total gross pay must be positive.", 422
        )

    lines: list[dict[str, str]] = []
    for dept, amt in sorted(dept_gross.items()):
        if amt > Decimal("0.00"):
            lines.append(
                {"account": f"Salaries & Wages - {dept}", "debit": str(amt), "credit": "0.00"}
            )
    if total_er_tax > Decimal("0.00"):
        lines.append(
            {
                "account": "Employer Payroll Tax Expense",
                "debit": str(total_er_tax),
                "credit": "0.00",
            }
        )
    if total_401k_er > Decimal("0.00"):
        lines.append(
            {
                "account": "401(k) Employer Match Expense",
                "debit": str(total_401k_er),
                "credit": "0.00",
            }
        )
    if total_health_er > Decimal("0.00"):
        lines.append(
            {
                "account": "Employer Health Benefits Expense",
                "debit": str(total_health_er),
                "credit": "0.00",
            }
        )

    tax_payable = (total_ee_tax + total_er_tax).quantize(Decimal("0.01"))
    k401_payable = (total_401k_ee + total_401k_er).quantize(Decimal("0.01"))
    health_payable = (total_health_ee + total_health_er).quantize(Decimal("0.01"))

    if total_net > Decimal("0.00"):
        lines.append(
            {
                "account": "Operating Checking (Net Payroll)",
                "debit": "0.00",
                "credit": str(total_net),
            }
        )
    if tax_payable > Decimal("0.00"):
        lines.append(
            {"account": "Payroll Taxes Payable", "debit": "0.00", "credit": str(tax_payable)}
        )
    if k401_payable > Decimal("0.00"):
        lines.append(
            {
                "account": "401(k) Contributions Payable",
                "debit": "0.00",
                "credit": str(k401_payable),
            }
        )
    if health_payable > Decimal("0.00"):
        lines.append(
            {"account": "Health Insurance Payable", "debit": "0.00", "credit": str(health_payable)}
        )

    return _finalize_balanced_journal(
        provider=prov,
        employee_rows=len(rows),
        dept_gross=dept_gross,
        lines=lines,
        totals_extra={
            "gross_pay": str(total_gross),
            "employer_taxes": str(total_er_tax),
            "employee_taxes": str(total_ee_tax),
            "401k_employee": str(total_401k_ee),
            "401k_employer_match": str(total_401k_er),
            "health_employee": str(total_health_ee),
            "health_employer": str(total_health_er),
        },
        total_net=total_net,
        bank_withdrawal_amount=bank_withdrawal_amount,
    )


def parse_payroll_register_bytes(
    raw_bytes: bytes,
    *,
    filename: str,
    provider: str = "pakistan",
    bank_withdrawal_amount: Decimal | None = None,
) -> dict[str, Any]:
    """Parse either an uploaded .xlsx, .sif, or .csv payroll file."""
    lower = (filename or "").lower()
    if lower.endswith(".xlsx") or raw_bytes[:2] == b"PK":
        csv_text = extract_xlsx_to_csv(raw_bytes)
    else:
        csv_text = raw_bytes.decode("utf-8-sig", errors="replace")
    return parse_payroll_register_csv(
        csv_text, provider=provider, bank_withdrawal_amount=bank_withdrawal_amount
    )
