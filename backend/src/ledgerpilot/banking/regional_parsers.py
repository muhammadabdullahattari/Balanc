"""Pure-Python Pakistan & Gulf bank statement CSV and PDF parsers.

Supports zero-cost, zero-bank-API ingestion for:
- Pakistan: HBL, Meezan Bank, UBL, MCB, Bank Alfalah, SadaPay, NayaPay
- Gulf: Emirates NBD, First Abu Dhabi Bank (FAB), Al Rajhi Bank
- Plus auto-detection and flexible generic CSV fallback.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from ledgerpilot.shared.errors import DomainError

MAX_STATEMENT_ROWS = 500
MAX_PDF_PAGES = 50
MAX_STATEMENT_BYTES = 10 * 1024 * 1024


@dataclass(frozen=True)
class BankParserProfile:
    code: str
    name: str
    country: str
    currency: str
    supported_formats: tuple[str, ...]
    keywords: tuple[str, ...]
    date_formats: tuple[str, ...]
    sample_headers: tuple[str, ...]


BANK_PROFILES: dict[str, BankParserProfile] = {
    "hbl": BankParserProfile(
        code="hbl",
        name="HBL (Habib Bank Limited)",
        country="PK",
        currency="PKR",
        supported_formats=("csv", "pdf"),
        keywords=("habib bank", "hbl", "hbl.com", "habib bank limited"),
        date_formats=("%d/%m/%Y", "%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d", "%d %b %Y"),
        sample_headers=("Date", "Value Date", "Description", "Debit", "Credit", "Balance"),
    ),
    "meezan": BankParserProfile(
        code="meezan",
        name="Meezan Bank",
        country="PK",
        currency="PKR",
        supported_formats=("csv", "pdf"),
        keywords=("meezan bank", "meezanbank", "meezan", "islamic banking"),
        date_formats=("%d-%b-%Y", "%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%d %b %Y"),
        sample_headers=("Posting Date", "Particulars", "Debit", "Credit", "Balance"),
    ),
    "ubl": BankParserProfile(
        code="ubl",
        name="UBL (United Bank Limited)",
        country="PK",
        currency="PKR",
        supported_formats=("csv", "pdf"),
        keywords=("united bank limited", "ubl digital", "ubldigital", "ubl"),
        date_formats=("%d/%m/%Y", "%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d", "%d-%b-%y"),
        sample_headers=("Trans Date", "Description", "Instrument No", "Debit", "Credit", "Balance"),
    ),
    "mcb": BankParserProfile(
        code="mcb",
        name="MCB Bank",
        country="PK",
        currency="PKR",
        supported_formats=("csv", "pdf"),
        keywords=("mcb bank", "muslim commercial bank", "mcb live", "mcb"),
        date_formats=("%d/%m/%Y", "%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d"),
        sample_headers=("Tran Date", "Particulars", "Withdrawals", "Deposits", "Balance"),
    ),
    "alfalah": BankParserProfile(
        code="alfalah",
        name="Bank Alfalah",
        country="PK",
        currency="PKR",
        supported_formats=("csv", "pdf"),
        keywords=("bank alfalah", "alfalah", "alfa app"),
        date_formats=("%d/%m/%Y", "%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d"),
        sample_headers=("Date", "Particulars", "Ref No", "Debit", "Credit", "Balance"),
    ),
    "sadapay": BankParserProfile(
        code="sadapay",
        name="SadaPay",
        country="PK",
        currency="PKR",
        supported_formats=("csv", "pdf"),
        keywords=("sadapay", "sada pay", "sadapay.pk"),
        date_formats=("%d %b %Y", "%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%b %d, %Y"),
        sample_headers=("Date", "Description", "Amount", "Balance"),
    ),
    "nayapay": BankParserProfile(
        code="nayapay",
        name="NayaPay",
        country="PK",
        currency="PKR",
        supported_formats=("csv", "pdf"),
        keywords=("nayapay", "naya pay", "nayapay.com"),
        date_formats=("%d %b %Y", "%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%d-%b-%Y"),
        sample_headers=("Date", "Type", "Description", "Amount", "Balance"),
    ),
    "emirates_nbd": BankParserProfile(
        code="emirates_nbd",
        name="Emirates NBD",
        country="AE",
        currency="AED",
        supported_formats=("csv", "pdf"),
        keywords=("emirates nbd", "enbd", "emiratesnbd"),
        date_formats=("%d/%m/%Y", "%d-%b-%Y", "%d %b %Y", "%Y-%m-%d", "%d-%m-%Y"),
        sample_headers=("Date", "Description", "Details", "Debit", "Credit", "Balance"),
    ),
    "fab": BankParserProfile(
        code="fab",
        name="First Abu Dhabi Bank (FAB)",
        country="AE",
        currency="AED",
        supported_formats=("csv", "pdf"),
        keywords=("first abu dhabi", "bankfab", "fab bank", "nbad"),
        date_formats=("%d/%m/%Y", "%d-%b-%Y", "%d %b %Y", "%Y-%m-%d"),
        sample_headers=("Transaction Date", "Description", "Debit", "Credit", "Balance"),
    ),
    "al_rajhi": BankParserProfile(
        code="al_rajhi",
        name="Al Rajhi Bank",
        country="SA",
        currency="SAR",
        supported_formats=("csv", "pdf"),
        keywords=("al rajhi", "alrajhi", "rajhi bank", "alrajhibank"),
        date_formats=("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d-%b-%Y", "%Y/%m/%d"),
        sample_headers=("Date", "Description", "Debit", "Credit", "Balance"),
    ),
    "generic_csv": BankParserProfile(
        code="generic_csv",
        name="Generic Bank CSV / PDF",
        country="INTL",
        currency="USD",
        supported_formats=("csv", "pdf"),
        keywords=(),
        date_formats=(
            "%Y-%m-%d",
            "%d/%m/%Y",
            "%d-%m-%Y",
            "%d-%b-%Y",
            "%d %b %Y",
            "%m/%d/%Y",
            "%Y/%m/%d",
            "%d.%m.%Y",
            "%d-%b-%y",
            "%b %d, %Y",
        ),
        sample_headers=("Date", "Description", "Debit", "Credit", "Balance"),
    ),
}

_DATE_HEADERS = (
    "transaction date",
    "trans date",
    "tran date",
    "posting date",
    "post date",
    "booking date",
    "value date",
    "date",
    "التاريخ",
)
_DESC_HEADERS = (
    "particulars",
    "narration",
    "transaction description",
    "description",
    "details",
    "merchant",
    "memo",
    "remarks",
    "narrative",
    "التفاصيل",
)
_DEBIT_HEADERS = (
    "debit",
    "withdrawal",
    "withdrawals",
    "dr",
    "money out",
    "outflow",
    "paid out",
    "مدين",
)
_CREDIT_HEADERS = (
    "credit",
    "deposit",
    "deposits",
    "cr",
    "money in",
    "inflow",
    "paid in",
    "دائن",
)
_AMOUNT_HEADERS = ("amount", "transaction amount", "net amount", "signed amount", "المبلغ")
_BALANCE_HEADERS = ("running balance", "closing balance", "balance", "الرصيد")
_REF_HEADERS = (
    "reference",
    "ref no",
    "ref",
    "instrument no",
    "cheque no",
    "chq no",
    "transaction id",
    "txn id",
    "stan",
)
_TYPE_HEADERS = ("dr/cr", "cr/dr", "type", "d/c", "indicator")

_ALL_DATE_FORMATS: tuple[str, ...] = (
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d-%b-%Y",
    "%d %b %Y",
    "%d-%B-%Y",
    "%d %B %Y",
    "%Y/%m/%d",
    "%d.%m.%Y",
    "%d/%m/%y",
    "%d-%b-%y",
    "%b %d, %Y",
    "%m/%d/%Y",
)

_PDF_DATE_PREFIX_RE = re.compile(
    r"^\s*(?P<dt>"
    r"\d{4}[-/]\d{2}[-/]\d{2}"
    r"|\d{2}[-/.]\d{2}[-/.]\d{2,4}"
    r"|\d{1,2}[-\s][A-Za-z]{3,9}[-\s]\d{2,4}"
    r"|[A-Za-z]{3}\s+\d{1,2},?\s+\d{4}"
    r")\s+(?P<rest>.+?)\s*$"
)

_AMOUNT_TOKEN_RE = re.compile(
    r"(?:(?:PKR|RS\.?|AED|SAR|USD|EUR|GBP)\s*)?"
    r"(?P<paren>\()?(?P<sign>[+-])?(?P<num>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,4})?)(?P<cparen>\))?"
    r"(?:\s*(?P<dc>DR|CR|Dr|Cr))?(?=\s|$)"
)


def list_bank_profiles() -> list[dict[str, Any]]:
    """Return metadata for all supported Pakistan & Gulf bank statement parsers."""
    return [
        {
            "code": p.code,
            "name": p.name,
            "country": p.country,
            "currency": p.currency,
            "supported_formats": list(p.supported_formats),
            "sample_headers": list(p.sample_headers),
        }
        for p in BANK_PROFILES.values()
    ]


def detect_bank_profile(text: str, filename: str = "") -> tuple[BankParserProfile, float]:
    """Auto-detect regional bank profile from statement text and filename."""
    haystack = f"{filename}\n{text[:4000]}".lower()
    best_code = "generic_csv"
    best_score = 0.0
    for code, profile in BANK_PROFILES.items():
        if code == "generic_csv":
            continue
        score = 0.0
        for kw in profile.keywords:
            if kw in haystack:
                score += 1.0 if len(kw) > 4 else 0.6
        if profile.currency.lower() in haystack:
            score += 0.15
        if score > best_score:
            best_score = score
            best_code = code
    confidence = min(0.99, round(0.45 + best_score * 0.25, 2)) if best_score > 0 else 0.5
    return BANK_PROFILES[best_code], confidence


def _parse_date(raw: str, preferred_formats: tuple[str, ...]) -> date | None:
    cleaned = re.sub(r"\s+", " ", (raw or "").strip())
    # Strip trailing timestamps like "12/01/2026 14:32:00" or "2026-01-12T10:00:00Z"
    cleaned = re.sub(r"[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?$", "", cleaned)
    cleaned = cleaned.strip()
    if not cleaned:
        return None
    seen: set[str] = set()
    for fmt in (*preferred_formats, *_ALL_DATE_FORMATS):
        if fmt in seen:
            continue
        seen.add(fmt)
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    return None


def _parse_decimal(raw: str | None) -> tuple[Decimal | None, str | None]:
    """Parse regional money strings (e.g. 'PKR 12,500.00 DR', '(1,250.50)', 'Rs. -450')."""
    if raw is None:
        return None, None
    s = str(raw).strip()
    if not s or s in {"-", "--", "N/A", "nil", "NIL", "null"}:
        return None, None
    dc_flag: str | None = None
    upper = s.upper()
    if re.search(r"\bDR\b", upper) or upper.endswith("DR"):
        dc_flag = "DR"
        s = re.sub(r"\bDR\b", "", s, flags=re.IGNORECASE).strip()
    elif re.search(r"\bCR\b", upper) or upper.endswith("CR"):
        dc_flag = "CR"
        s = re.sub(r"\bCR\b", "", s, flags=re.IGNORECASE).strip()

    negative = False
    if s.startswith("(") and s.endswith(")"):
        negative = True
        s = s[1:-1].strip()
    s = re.sub(r"^(?:PKR|RS\.?|AED|SAR|USD|EUR|GBP|ر\.س\.?|د\.إ\.?)\s*", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*(?:PKR|RS\.?|AED|SAR|USD|EUR|GBP)$", "", s, flags=re.IGNORECASE)
    s = s.replace(",", "").replace(" ", "")
    if not s:
        return None, dc_flag
    try:
        val = Decimal(s)
    except InvalidOperation:
        return None, dc_flag
    if negative and val > 0:
        val = -val
    return val.quantize(Decimal("0.01")), dc_flag


def _normalize_desc(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _make_fingerprint(
    bank_code: str,
    tx_date: date,
    amount: Decimal,
    description: str,
    seq: int,
    ref: str = "",
) -> str:
    norm = _normalize_desc(description)[:120]
    raw = f"{bank_code}|{tx_date.isoformat()}|{amount:.2f}|{norm}|{ref.strip()}|{seq}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    return f"{bank_code}:{digest}"


def _find_header_row(rows: list[list[str]]) -> tuple[int, dict[str, int]]:
    """Locate the real CSV header row even when bank exports prepend account summary lines."""
    for idx, row in enumerate(rows[:25]):
        normalized = [re.sub(r"\s+", " ", (c or "").strip().lower()) for c in row]
        if sum(1 for c in normalized if c) < 2:
            continue
        col_map: dict[str, int] = {}
        for c_idx, cell in enumerate(normalized):
            if not cell:
                continue
            if "date" not in col_map and any(h == cell or h in cell for h in _DATE_HEADERS):
                col_map["date"] = c_idx
            elif "description" not in col_map and any(
                h == cell or h in cell for h in _DESC_HEADERS
            ):
                col_map["description"] = c_idx
            elif "debit" not in col_map and any(h == cell or h in cell for h in _DEBIT_HEADERS):
                col_map["debit"] = c_idx
            elif "credit" not in col_map and any(h == cell or h in cell for h in _CREDIT_HEADERS):
                col_map["credit"] = c_idx
            elif "balance" not in col_map and any(h == cell or h in cell for h in _BALANCE_HEADERS):
                col_map["balance"] = c_idx
            elif "amount" not in col_map and any(h == cell or h in cell for h in _AMOUNT_HEADERS):
                col_map["amount"] = c_idx
            elif "ref" not in col_map and any(h == cell or h in cell for h in _REF_HEADERS):
                col_map["ref"] = c_idx
            elif "type" not in col_map and any(h == cell or h in cell for h in _TYPE_HEADERS):
                col_map["type"] = c_idx
        has_money = ("debit" in col_map and "credit" in col_map) or "amount" in col_map
        if "date" in col_map and has_money:
            return idx, col_map
    raise DomainError(
        "ERR_STATEMENT_FORMAT",
        "Could not detect bank statement header columns (Date and Debit/Credit or Amount).",
        422,
    )


def _check_balance_continuity(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Verify running balance continuity across parsed rows when balance column is present."""
    checked = 0
    mismatches = 0
    prev_bal: Decimal | None = None
    for row in rows:
        bal_raw = row.get("running_balance")
        if bal_raw is None:
            prev_bal = None
            continue
        bal = Decimal(str(bal_raw))
        amt = Decimal(str(row["amount"]))
        if prev_bal is not None:
            checked += 1
            if abs((prev_bal + amt) - bal) > Decimal("0.02"):
                mismatches += 1
        prev_bal = bal
    return {
        "verified": checked > 0 and mismatches == 0,
        "checked_transitions": checked,
        "mismatches": mismatches,
    }


def parse_regional_csv(
    csv_text: str,
    *,
    bank_code: str = "auto",
    filename: str = "",
) -> dict[str, Any]:
    """Parse a Pakistan or Gulf bank CSV export into normalized bank statement rows."""
    cleaned = csv_text.lstrip("\ufeff")
    if not cleaned.strip():
        raise DomainError("ERR_CSV_EMPTY", "Bank statement CSV is empty.", 422)

    if bank_code and bank_code != "auto":
        if bank_code not in BANK_PROFILES:
            raise DomainError("ERR_VALIDATION", f"Unknown bank profile '{bank_code}'.", 422)
        profile = BANK_PROFILES[bank_code]
        confidence = 1.0
    else:
        profile, confidence = detect_bank_profile(cleaned, filename=filename)

    # Detect delimiter (comma, semicolon, or tab)
    sample = "\n".join(cleaned.splitlines()[:15])
    delimiter = ","
    if sample.count(";") > sample.count(",") and sample.count(";") >= 3:
        delimiter = ";"
    elif sample.count("\t") > sample.count(",") and sample.count("\t") >= 3:
        delimiter = "\t"

    all_rows = list(csv.reader(io.StringIO(cleaned), delimiter=delimiter))
    header_idx, col_map = _find_header_row(all_rows)
    headers = [c.strip() for c in all_rows[header_idx]]

    parsed_rows: list[dict[str, Any]] = []
    warnings: list[str] = []
    day_seq: dict[tuple[str, str, str], int] = defaultdict(int)
    prev_balance: Decimal | None = None

    for _raw_idx, raw_row in enumerate(all_rows[header_idx + 1 :], start=header_idx + 2):
        if len(parsed_rows) >= MAX_STATEMENT_ROWS:
            warnings.append(f"Stopped at {MAX_STATEMENT_ROWS} row safety cap.")
            break
        if not any(cell.strip() for cell in raw_row):
            continue

        def _get(key: str, _row: list[str] = raw_row) -> str:
            idx = col_map.get(key)
            if idx is None or idx >= len(_row):
                return ""
            return _row[idx].strip()

        dt = _parse_date(_get("date"), profile.date_formats)
        if dt is None:
            # Skip summary footer lines such as "Opening Balance" / "Total"
            continue

        desc = _get("description")
        ref = _get("ref")
        if not desc and ref:
            desc = f"Reference {ref}"
        if not desc:
            desc = f"{profile.name} transaction"
        desc = re.sub(r"\s+", " ", desc)[:1000]

        bal, _ = _parse_decimal(_get("balance")) if "balance" in col_map else (None, None)
        amount: Decimal | None = None

        if "debit" in col_map and "credit" in col_map:
            dr, _ = _parse_decimal(_get("debit"))
            cr, _ = _parse_decimal(_get("credit"))
            dr_abs = abs(dr) if dr is not None else Decimal("0.00")
            cr_abs = abs(cr) if cr is not None else Decimal("0.00")
            if dr_abs == Decimal("0.00") and cr_abs == Decimal("0.00"):
                continue
            amount = (cr_abs - dr_abs).quantize(Decimal("0.01"))
        elif "amount" in col_map:
            amt, dc_flag = _parse_decimal(_get("amount"))
            if amt is None or amt == Decimal("0.00"):
                continue
            tx_type = _get("type").upper()
            if dc_flag == "DR" or tx_type in {"DR", "DEBIT", "D", "OUT", "WITHDRAWAL"}:
                amount = -abs(amt)
            elif dc_flag == "CR" or tx_type in {"CR", "CREDIT", "C", "IN", "DEPOSIT"}:
                amount = abs(amt)
            elif amt > 0 and prev_balance is not None and bal is not None:
                # Infer sign deterministically from running balance when statement omits minus sign
                amount = -amt if abs((prev_balance - amt) - bal) <= Decimal("0.02") else amt
            else:
                amount = amt

        if amount is None or amount == Decimal("0.00"):
            continue

        seq_key = (dt.isoformat(), f"{amount:.2f}", _normalize_desc(desc)[:60])
        day_seq[seq_key] += 1
        ext_id = _make_fingerprint(profile.code, dt, amount, desc, day_seq[seq_key], ref=ref)
        raw_obj = {
            headers[i] if i < len(headers) and headers[i] else f"col_{i}": raw_row[i]
            for i in range(len(raw_row))
        }
        parsed_rows.append(
            {
                "position": len(parsed_rows) + 1,
                "accounting_date": dt.isoformat(),
                "description": desc,
                "amount": f"{amount:.2f}",
                "running_balance": f"{bal:.2f}" if bal is not None else None,
                "external_id": ext_id,
                "reference": ref or None,
                "raw": raw_obj,
            }
        )
        if bal is not None:
            prev_balance = bal

    if not parsed_rows:
        raise DomainError(
            "ERR_STATEMENT_EMPTY",
            "No valid bank transactions were found in this CSV statement.",
            422,
        )

    file_hash = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()
    return {
        "bank_code": profile.code,
        "bank_name": profile.name,
        "country": profile.country,
        "currency": profile.currency,
        "source_format": "csv",
        "detection_confidence": confidence,
        "file_hash": file_hash,
        "row_count": len(parsed_rows),
        "balance_check": _check_balance_continuity(parsed_rows),
        "warnings": warnings,
        "rows": parsed_rows,
    }


def _extract_pdf_text(pdf_bytes: bytes) -> str:
    if len(pdf_bytes) > MAX_STATEMENT_BYTES:
        raise DomainError("ERR_FILE_SIZE", "PDF bank statement exceeds 10 MiB limit.", 413)
    if not pdf_bytes.startswith(b"%PDF-"):
        raise DomainError("ERR_FILE_TYPE", "Uploaded file is not a valid PDF document.", 422)
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(pdf_bytes))
        if len(reader.pages) > MAX_PDF_PAGES:
            raise DomainError(
                "ERR_STATEMENT_LIMIT",
                f"PDF statement exceeds the {MAX_PDF_PAGES}-page limit.",
                422,
            )
        pages_text: list[str] = []
        for page in reader.pages:
            try:
                txt = page.extract_text(extraction_mode="layout") or ""
            except Exception:
                txt = page.extract_text() or ""
            if txt.strip():
                pages_text.append(txt)
        combined = "\n".join(pages_text)
    except DomainError:
        raise
    except Exception as exc:
        raise DomainError(
            "ERR_STATEMENT_PARSE",
            f"Could not extract text from PDF bank statement: {type(exc).__name__}.",
            422,
        ) from None

    if not combined.strip():
        raise DomainError(
            "ERR_STATEMENT_EMPTY",
            "PDF has no embedded text layer (scanned image PDF). Upload CSV or scan via Receipts.",
            422,
        )
    return combined


def parse_regional_pdf_text(
    text: str,
    *,
    bank_code: str = "auto",
    filename: str = "",
    raw_bytes: bytes | None = None,
) -> dict[str, Any]:
    """Parse extracted text from a Pakistan or Gulf PDF bank statement."""
    if bank_code and bank_code != "auto":
        if bank_code not in BANK_PROFILES:
            raise DomainError("ERR_VALIDATION", f"Unknown bank profile '{bank_code}'.", 422)
        profile = BANK_PROFILES[bank_code]
        confidence = 1.0
    else:
        profile, confidence = detect_bank_profile(text, filename=filename)

    lines = [line.rstrip() for line in text.splitlines()]
    raw_txns: list[dict[str, Any]] = []
    opening_balance: Decimal | None = None
    warnings: list[str] = []

    for line in lines:
        if not line.strip():
            continue
        low = line.lower()
        if "opening balance" in low or "brought forward" in low or "balance b/f" in low:
            matches = list(_AMOUNT_TOKEN_RE.finditer(line))
            if matches:
                ob, _ = _parse_decimal(matches[-1].group(0))
                if ob is not None:
                    opening_balance = ob
            continue
        if any(
            skip in low
            for skip in (
                "closing balance",
                "total debit",
                "total credit",
                "statement of account",
                "page ",
                "account number",
                "iban",
            )
        ) and not _PDF_DATE_PREFIX_RE.match(line):
            continue

        m = _PDF_DATE_PREFIX_RE.match(line)
        if not m:
            # Append continuation narrative to previous transaction when non-numeric
            if raw_txns and not re.search(r"\d+\.\d{2}", line) and len(line.strip()) < 140:
                extra = re.sub(r"\s+", " ", line.strip())
                if extra and not extra.lower().startswith(("date ", "posting date", "trans date")):
                    raw_txns[-1]["description"] = (
                        f"{raw_txns[-1]['description']} {extra}"[:1000]
                    )
            continue

        dt = _parse_date(m.group("dt"), profile.date_formats)
        if dt is None:
            continue
        rest = m.group("rest")
        # Strip optional second value date immediately after posting date
        m2 = _PDF_DATE_PREFIX_RE.match(rest)
        if m2 and _parse_date(m2.group("dt"), profile.date_formats) is not None:
            rest = m2.group("rest")

        # Extract trailing numeric columns (typically [Debit, Credit, Balance] or [Amount, Balance])
        amount_matches = [
            am
            for am in _AMOUNT_TOKEN_RE.finditer(rest)
            if "." in am.group("num") or am.group("dc") or am.group("sign") or am.group("paren")
        ]
        if not amount_matches:
            continue
        first_amt_pos = amount_matches[0].start()
        desc = re.sub(r"\s+", " ", rest[:first_amt_pos]).strip() or f"{profile.name} transaction"
        nums: list[tuple[Decimal, str | None, str]] = []
        for am in amount_matches[-3:]:
            val, dc = _parse_decimal(am.group(0))
            if val is not None:
                nums.append((val, dc, am.group(0).strip()))
        if not nums:
            continue

        raw_txns.append(
            {
                "date": dt,
                "description": desc[:1000],
                "nums": nums,
                "raw_line": line.strip()[:500],
            }
        )
        if len(raw_txns) >= MAX_STATEMENT_ROWS:
            warnings.append(f"Stopped at {MAX_STATEMENT_ROWS} row safety cap.")
            break

    parsed_rows: list[dict[str, Any]] = []
    day_seq: dict[tuple[str, str, str], int] = defaultdict(int)
    prev_bal = opening_balance

    for item in raw_txns:
        dt = item["date"]
        desc = item["description"]
        row_nums: list[tuple[Decimal, str | None, str]] = item["nums"]
        bal: Decimal | None = None
        amount: Decimal | None = None

        if len(row_nums) >= 3:
            # Explicit [Debit, Credit, Running Balance]
            dr_val, cr_val, bal_val = row_nums[-3][0], row_nums[-2][0], row_nums[-1][0]
            bal = bal_val
            amount = (abs(cr_val) - abs(dr_val)).quantize(Decimal("0.01"))
        elif len(row_nums) == 2:
            # [Transaction Amount, Running Balance]
            amt_val, amt_dc, amt_raw = row_nums[0]
            bal = row_nums[1][0]
            if amt_dc == "DR" or amt_raw.startswith(("-", "(")):
                amount = -abs(amt_val)
            elif amt_dc == "CR" or amt_raw.startswith("+"):
                amount = abs(amt_val)
            elif prev_bal is not None:
                # Balance-delta sign disambiguation (exact mathematical proof)
                if abs((prev_bal - abs(amt_val)) - bal) <= Decimal("0.02"):
                    amount = -abs(amt_val)
                elif abs((prev_bal + abs(amt_val)) - bal) <= Decimal("0.02"):
                    amount = abs(amt_val)
                else:
                    amount = amt_val
            else:
                low_desc = desc.lower()
                if any(
                    k in low_desc
                    for k in ("salary", "deposit", "credit", "received", "refund", "transfer from")
                ):
                    amount = abs(amt_val)
                else:
                    amount = -abs(amt_val)
        else:
            amt_val, amt_dc, amt_raw = row_nums[0]
            amount = (
                -abs(amt_val)
                if amt_dc == "DR" or amt_raw.startswith(("-", "("))
                else amt_val
            )

        if amount is None or amount == Decimal("0.00"):
            continue
        if bal is not None:
            prev_bal = bal

        seq_key = (dt.isoformat(), f"{amount:.2f}", _normalize_desc(desc)[:60])
        day_seq[seq_key] += 1
        ext_id = _make_fingerprint(profile.code, dt, amount, desc, day_seq[seq_key])
        parsed_rows.append(
            {
                "position": len(parsed_rows) + 1,
                "accounting_date": dt.isoformat(),
                "description": desc,
                "amount": f"{amount:.2f}",
                "running_balance": f"{bal:.2f}" if bal is not None else None,
                "external_id": ext_id,
                "reference": None,
                "raw": {"line": item["raw_line"], "bank_profile": profile.code},
            }
        )

    if not parsed_rows:
        raise DomainError(
            "ERR_STATEMENT_EMPTY",
            "No transaction rows could be parsed from this PDF bank statement.",
            422,
        )

    digest_src = raw_bytes if raw_bytes is not None else text.encode("utf-8")
    return {
        "bank_code": profile.code,
        "bank_name": profile.name,
        "country": profile.country,
        "currency": profile.currency,
        "source_format": "pdf",
        "detection_confidence": confidence,
        "file_hash": hashlib.sha256(digest_src).hexdigest(),
        "row_count": len(parsed_rows),
        "balance_check": _check_balance_continuity(parsed_rows),
        "warnings": warnings,
        "rows": parsed_rows,
    }


def parse_regional_statement(
    *,
    content_bytes: bytes,
    filename: str = "",
    bank_code: str = "auto",
) -> dict[str, Any]:
    """Dispatch CSV or PDF bytes to the appropriate regional bank statement parser."""
    if not content_bytes:
        raise DomainError("ERR_STATEMENT_EMPTY", "Uploaded bank statement is empty.", 422)
    if len(content_bytes) > MAX_STATEMENT_BYTES:
        raise DomainError("ERR_FILE_SIZE", "Statement file exceeds 10 MiB limit.", 413)
    is_pdf = content_bytes.startswith(b"%PDF-") or filename.lower().endswith(".pdf")
    if is_pdf:
        text = _extract_pdf_text(content_bytes)
        return parse_regional_pdf_text(
            text, bank_code=bank_code, filename=filename, raw_bytes=content_bytes
        )
    try:
        csv_text = content_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        csv_text = content_bytes.decode("latin-1")
    return parse_regional_csv(csv_text, bank_code=bank_code, filename=filename)
