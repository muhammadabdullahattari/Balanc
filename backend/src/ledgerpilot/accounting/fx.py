"""Sprint 5 Multi-Currency FX Engine ($0 keyless open.er-api.com feed + manual overrides +
month-end unrealized FX revaluation with Day-1 auto-reversal).
"""

from __future__ import annotations

import contextlib
import json
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import httpx
from pydantic import Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from ledgerpilot.accounting import service as accounting_service
from ledgerpilot.accounting.models import Account
from ledgerpilot.accounting.schemas import JournalCreate, LineCreate
from ledgerpilot.audit.service import record
from ledgerpilot.identity.dependencies import Principal
from ledgerpilot.shared import operations as ops
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.schemas import Schema
from ledgerpilot.tenancy.service import authorize, get_business

OPEN_ER_API_URL = "https://open.er-api.com/v6/latest/USD"
FX_PRECISION = Decimal("0.0000000001")
MONEY_PRECISION = Decimal("0.01")

# Curated fallback spot rates if outbound network is unavailable in offline test environments
DEFAULT_SPOT_USD: dict[str, Decimal] = {
    "USD": Decimal("1.0000000000"),
    "PKR": Decimal("278.5000000000"),
    "AED": Decimal("3.6725000000"),
    "SAR": Decimal("3.7500000000"),
    "GBP": Decimal("0.7900000000"),
    "EUR": Decimal("0.9200000000"),
    "CAD": Decimal("1.3800000000"),
    "AUD": Decimal("1.5200000000"),
    "QAR": Decimal("3.6400000000"),
    "KWD": Decimal("0.3070000000"),
    "OMR": Decimal("0.3850000000"),
    "BHD": Decimal("0.3770000000"),
}


class FxManualRateInput(Schema):
    base_currency: str = Field(min_length=3, max_length=3)
    quote_currency: str = Field(min_length=3, max_length=3)
    rate_date: date
    rate: Decimal = Field(gt=0)


class FxRevalueInput(Schema):
    as_of_date: date
    period_id: UUID | None = None
    gain_account_id: UUID | None = None
    loss_account_id: UUID | None = None
    auto_reverse: bool = True
    override_rates: dict[str, Decimal] = Field(default_factory=dict)


def fetch_open_er_api_rates(timeout: float = 6.0) -> tuple[date, dict[str, Decimal]]:
    """Fetch $0 keyless daily USD spot rates from open.er-api.com with NoRedirect safety."""
    with httpx.Client(timeout=timeout, follow_redirects=False) as client:
        resp = client.get(OPEN_ER_API_URL)
        if resp.status_code != 200:
            raise DomainError("ERR_FX_UPSTREAM", f"FX feed returned HTTP {resp.status_code}.", 502)
        payload = resp.json()
        raw_rates = payload.get("rates")
        if not isinstance(raw_rates, dict) or "USD" not in raw_rates:
            raise DomainError("ERR_FX_UPSTREAM", "FX feed response missing rates table.", 502)
        parsed: dict[str, Decimal] = {}
        for code, val in raw_rates.items():
            if isinstance(code, str) and len(code) == 3 and code.isalpha():
                try:
                    d = Decimal(str(val)).quantize(FX_PRECISION)
                    if d > 0:
                        parsed[code.upper()] = d
                except Exception:
                    continue
        return date.today(), parsed


def persist_global_fx_rates(
    db: Session,
    rate_date: date,
    usd_rates: dict[str, Decimal],
) -> int:
    serialized = {k.upper(): str(v) for k, v in usd_rates.items() if v > 0}
    count = db.scalar(
        text("SELECT app.upsert_global_fx_rates(:rdate, 'USD', CAST(:rates AS jsonb))"),
        {"rdate": rate_date, "rates": json.dumps(serialized)},
    )
    return int(count or 0)


def refresh_fx_rates_live(
    db: Session,
    *,
    report_cache: Any = None,
) -> dict[str, Any]:
    """Fetch open.er-api.com rates, cache in Redis if available, and persist in app.fx_rates."""
    rdate, rates = fetch_open_er_api_rates()
    saved = persist_global_fx_rates(db, rdate, rates)
    if report_cache is not None:
        with contextlib.suppress(Exception):
            report_cache.setex(
                f"fx:usd:{rdate.isoformat()}",
                3600 * 12,
                json.dumps({k: str(v) for k, v in rates.items()}),
            )
    return {
        "source": "open_er_api",
        "rate_date": rdate.isoformat(),
        "currencies_updated": saved,
        "sample_rates": {
            k: str(rates[k]) for k in ("PKR", "AED", "SAR", "GBP", "EUR") if k in rates
        },
    }


def upsert_manual_fx_rate(
    db: Session,
    who: Principal,
    bid: UUID,
    data: FxManualRateInput,
) -> dict[str, Any]:
    authorize(db, who, bid, {"owner", "accountant", "bookkeeper"})
    base = data.base_currency.strip().upper()
    quote = data.quote_currency.strip().upper()
    if base == quote:
        raise DomainError("ERR_VALIDATION", "Base and quote currencies must differ.", 422)
    rate_val = data.rate.quantize(FX_PRECISION)
    row = (
        db.execute(
            text(
                """
                INSERT INTO app.fx_rates (
                    id, business_id, base_currency, quote_currency, rate_date, rate, source
                ) VALUES (
                    :id, :bid, :base, :quote, :rdate, :rate, 'manual'
                )
                ON CONFLICT (business_id, base_currency, quote_currency, rate_date)
                WHERE business_id IS NOT NULL
                DO UPDATE SET rate = EXCLUDED.rate, source = 'manual'
                RETURNING id, base_currency, quote_currency, rate_date, rate, source
                """
            ),
            {
                "id": uuid4(),
                "bid": bid,
                "base": base,
                "quote": quote,
                "rdate": data.rate_date,
                "rate": rate_val,
            },
        )
        .mappings()
        .one()
    )
    record(db, who.user.id, "fx.manual_rate_saved", bid, row["id"])
    return {
        "id": str(row["id"]),
        "base_currency": str(row["base_currency"]),
        "quote_currency": str(row["quote_currency"]),
        "rate_date": row["rate_date"].isoformat(),
        "rate": str(Decimal(str(row["rate"])).quantize(FX_PRECISION)),
        "source": str(row["source"]),
    }


def _lookup_direct_rate(
    db: Session,
    bid: UUID,
    base: str,
    quote: str,
    as_of: date,
) -> tuple[Decimal, str] | None:
    # Prefer workspace manual override on or before as_of, then global open_er_api feed
    row = (
        db.execute(
            text(
                """
                SELECT rate, source, (business_id IS NOT NULL) AS is_override
                FROM app.fx_rates
                WHERE (business_id = :bid OR business_id IS NULL)
                  AND base_currency = :base
                  AND quote_currency = :quote
                  AND rate_date <= :as_of
                ORDER BY (business_id IS NOT NULL) DESC, rate_date DESC
                LIMIT 1
                """
            ),
            {"bid": bid, "base": base, "quote": quote, "as_of": as_of},
        )
        .mappings()
        .first()
    )
    if row is not None:
        return Decimal(str(row["rate"])).quantize(FX_PRECISION), str(row["source"])
    return None


def resolve_fx_rate(
    db: Session,
    bid: UUID,
    from_currency: str,
    to_currency: str,
    as_of: date | None = None,
) -> dict[str, Any]:
    """Compute exact Decimal conversion rate (1 unit of from_currency = X units of to_currency)."""
    src = from_currency.strip().upper()
    dst = to_currency.strip().upper()
    ref_date = as_of or date.today()
    if src == dst:
        return {
            "from_currency": src,
            "to_currency": dst,
            "rate_date": ref_date.isoformat(),
            "rate": "1.0000000000",
            "source": "identity",
        }

    # 1. Direct lookup (from -> to)
    direct = _lookup_direct_rate(db, bid, src, dst, ref_date)
    if direct is not None:
        return {
            "from_currency": src,
            "to_currency": dst,
            "rate_date": ref_date.isoformat(),
            "rate": str(direct[0]),
            "source": direct[1],
        }

    # 2. Inverse lookup (to -> from)
    inv = _lookup_direct_rate(db, bid, dst, src, ref_date)
    if inv is not None and inv[0] > 0:
        rate = (Decimal("1") / inv[0]).quantize(FX_PRECISION)
        return {
            "from_currency": src,
            "to_currency": dst,
            "rate_date": ref_date.isoformat(),
            "rate": str(rate),
            "source": f"{inv[1]}_inverse",
        }

    # 3. Cross-rate via USD: (USD -> to) / (USD -> from)
    usd_to_src = (
        (Decimal("1"), "identity")
        if src == "USD"
        else _lookup_direct_rate(db, bid, "USD", src, ref_date)
    )
    usd_to_dst = (
        (Decimal("1"), "identity")
        if dst == "USD"
        else _lookup_direct_rate(db, bid, "USD", dst, ref_date)
    )
    if usd_to_src is not None and usd_to_dst is not None and usd_to_src[0] > 0:
        rate = (usd_to_dst[0] / usd_to_src[0]).quantize(FX_PRECISION)
        return {
            "from_currency": src,
            "to_currency": dst,
            "rate_date": ref_date.isoformat(),
            "rate": str(rate),
            "source": "cross_usd",
        }

    # 4. Curated fallback table so offline/test workspaces resolve PKR/AED/SAR/USD pairs
    if src in DEFAULT_SPOT_USD and dst in DEFAULT_SPOT_USD:
        rate = (DEFAULT_SPOT_USD[dst] / DEFAULT_SPOT_USD[src]).quantize(FX_PRECISION)
        return {
            "from_currency": src,
            "to_currency": dst,
            "rate_date": ref_date.isoformat(),
            "rate": str(rate),
            "source": "reference_fallback",
        }

    raise DomainError(
        "ERR_FX_RATE_MISSING",
        f"No FX rate available for {src} -> {dst} on or before {ref_date.isoformat()}. "
        "Add a manual rate or refresh spot rates.",
        422,
    )


def list_fx_rates(db: Session, bid: UUID, limit: int = 100) -> list[dict[str, Any]]:
    rows = (
        db.execute(
            text(
                """
                SELECT id, business_id, base_currency, quote_currency, rate_date, rate, source
                FROM app.fx_rates
                WHERE business_id = :bid OR business_id IS NULL
                ORDER BY (business_id IS NOT NULL) DESC, rate_date DESC, quote_currency ASC
                LIMIT :lim
                """
            ),
            {"bid": bid, "lim": max(1, min(limit, 250))},
        )
        .mappings()
        .all()
    )
    return [
        {
            "id": str(r["id"]),
            "is_override": r["business_id"] is not None,
            "base_currency": str(r["base_currency"]),
            "quote_currency": str(r["quote_currency"]),
            "rate_date": r["rate_date"].isoformat(),
            "rate": str(Decimal(str(r["rate"])).quantize(FX_PRECISION)),
            "source": str(r["source"]),
        }
        for r in rows
    ]


def _pick_fx_account(
    db: Session,
    bid: UUID,
    kind: str,
    explicit_id: UUID | None,
) -> Account:
    if explicit_id is not None:
        acc = db.scalar(
            select(Account).where(
                Account.business_id == bid, Account.id == explicit_id, Account.active.is_(True)
            )
        )
        if acc is None or acc.kind != kind:
            raise DomainError("ERR_ACCOUNT", f"Selected FX {kind} account is invalid.", 422)
        return acc

    candidates = list(
        db.scalars(
            select(Account)
            .where(Account.business_id == bid, Account.kind == kind, Account.active.is_(True))
            .order_by(Account.code.asc())
        )
    )
    for acc in candidates:
        low = acc.name.lower()
        if "fx" in low or "foreign" in low or "exchange" in low or "currency" in low:
            return acc
    if candidates:
        return candidates[0]
    raise DomainError(
        "ERR_ACCOUNT",
        f"Create an active {kind} account for FX gains/losses before revaluing.",
        422,
    )


def preview_fx_revaluation(
    db: Session,
    bid: UUID,
    as_of: date,
    *,
    override_rates: dict[str, Decimal] | None = None,
) -> dict[str, Any]:
    """Scan open foreign-currency AR/AP documents as of as_of and compute unrealized FX delta."""
    business = get_business(db, bid)
    base_ccy = business.currency.upper()
    overrides = {k.upper(): Decimal(str(v)) for k, v in (override_rates or {}).items()}

    docs = (
        db.execute(
            text(
                """
                SELECT d.id, d.kind, d.number, d.party_id, p.name AS party_name,
                       d.control_account_id, d.accounting_date, d.due_date,
                       d.total AS base_total,
                       COALESCE(d.document_currency, :base) AS document_currency,
                       COALESCE(d.fx_rate, 1) AS booking_rate,
                       COALESCE(d.foreign_total, d.total) AS foreign_total,
                       COALESCE(
                           (SELECT sum(a.amount) FROM app.allocations a
                            WHERE a.business_id = d.business_id
                              AND a.document_id = d.id
                              AND a.accounting_date <= :as_of), 0
                       ) AS paid_base
                FROM app.trade_documents d
                JOIN app.parties p
                  ON p.business_id = d.business_id AND p.id = d.party_id
                WHERE d.business_id = :bid
                  AND d.kind IN ('invoice', 'bill')
                  AND d.accounting_date <= :as_of
                  AND NOT d.disputed
                  AND COALESCE(d.document_currency, :base) <> :base
                ORDER BY d.accounting_date ASC
                LIMIT 1000
                """
            ),
            {"bid": bid, "base": base_ccy, "as_of": as_of},
        )
        .mappings()
        .all()
    )

    items: list[dict[str, Any]] = []
    total_gain_loss = Decimal("0.00")

    for d in docs:
        base_tot = Decimal(str(d["base_total"])).quantize(MONEY_PRECISION)
        paid_base = Decimal(str(d["paid_base"])).quantize(MONEY_PRECISION)
        open_base = (base_tot - paid_base).quantize(MONEY_PRECISION)
        if open_base <= Decimal("0.00"):
            continue
        open_ratio = (open_base / base_tot) if base_tot > 0 else Decimal("0")
        foreign_tot = Decimal(str(d["foreign_total"])).quantize(MONEY_PRECISION)
        open_foreign = (foreign_tot * open_ratio).quantize(MONEY_PRECISION)
        booking_rate = Decimal(str(d["booking_rate"])).quantize(FX_PRECISION)
        doc_ccy = str(d["document_currency"]).upper()

        if doc_ccy in overrides and overrides[doc_ccy] > 0:
            closing_rate = overrides[doc_ccy].quantize(FX_PRECISION)
            rate_source = "manual_override"
        else:
            resolved = resolve_fx_rate(db, bid, doc_ccy, base_ccy, as_of)
            closing_rate = Decimal(resolved["rate"]).quantize(FX_PRECISION)
            rate_source = resolved["source"]

        revalued_base = (open_foreign * closing_rate).quantize(MONEY_PRECISION)
        # For AR (invoice): higher closing base value => unrealized GAIN (+).
        # For AP (bill): higher closing base liability => unrealized LOSS (-).
        if d["kind"] == "invoice":
            unrealized = (revalued_base - open_base).quantize(MONEY_PRECISION)
        else:
            unrealized = (open_base - revalued_base).quantize(MONEY_PRECISION)

        total_gain_loss = (total_gain_loss + unrealized).quantize(MONEY_PRECISION)
        items.append(
            {
                "document_id": str(d["id"]),
                "kind": str(d["kind"]),
                "number": str(d["number"]),
                "party_name": str(d["party_name"]),
                "control_account_id": str(d["control_account_id"]),
                "document_currency": doc_ccy,
                "open_foreign_amount": str(open_foreign),
                "booking_rate": str(booking_rate),
                "closing_rate": str(closing_rate),
                "rate_source": rate_source,
                "carrying_base_amount": str(open_base),
                "revalued_base_amount": str(revalued_base),
                "unrealized_gain_loss": str(unrealized),
            }
        )

    return {
        "business_currency": base_ccy,
        "as_of_date": as_of.isoformat(),
        "open_foreign_documents": len(items),
        "total_unrealized_gain_loss": str(total_gain_loss),
        "items": items,
    }


def post_fx_revaluation(
    db: Session,
    who: Principal,
    bid: UUID,
    data: FxRevalueInput,
) -> dict[str, Any]:
    """Post balanced Unrealized FX Revaluation journal + Day-1 auto-reversing journal."""
    authorize(db, who, bid, posting=True)
    business = get_business(db, bid, lock=True)
    preview = preview_fx_revaluation(db, bid, data.as_of_date, override_rates=data.override_rates)
    items = [i for i in preview["items"] if Decimal(i["unrealized_gain_loss"]) != Decimal("0.00")]
    if not items:
        return {
            **preview,
            "posted": False,
            "reason": "No non-zero unrealized FX revaluation adjustments as of this date.",
            "journal_id": None,
            "reversal_journal_id": None,
        }

    gain_acc = _pick_fx_account(db, bid, "income", data.gain_account_id)
    loss_acc = _pick_fx_account(db, bid, "expense", data.loss_account_id)

    lines: list[LineCreate] = []
    rev_lines: list[LineCreate] = []
    total_net = Decimal("0.00")

    for it in items:
        delta = Decimal(it["unrealized_gain_loss"]).quantize(MONEY_PRECISION)
        abs_delta = abs(delta)
        ctrl_id = UUID(it["control_account_id"])
        is_invoice = it["kind"] == "invoice"
        total_net = (total_net + delta).quantize(MONEY_PRECISION)

        if delta > Decimal("0.00"):
            # Gain: Credit FX Gain; Debit AR (if invoice) OR Debit AP (if bill liability shrank)
            lines.append(ops.line(ctrl_id, abs_delta, debit=True))
            lines.append(ops.line(gain_acc.id, abs_delta, debit=False))
            rev_lines.append(ops.line(ctrl_id, abs_delta, debit=False))
            rev_lines.append(ops.line(gain_acc.id, abs_delta, debit=True))
        else:
            # Loss: Debit FX Loss; Credit AR (invoice shrank) or Credit AP (bill grew)
            lines.append(ops.line(loss_acc.id, abs_delta, debit=True))
            lines.append(ops.line(ctrl_id, abs_delta, debit=False))
            rev_lines.append(ops.line(loss_acc.id, abs_delta, debit=False))
            rev_lines.append(ops.line(ctrl_id, abs_delta, debit=True))
        _ = is_invoice

    reval_jid = accounting_service.post(
        db,
        who,
        bid,
        JournalCreate(
            accounting_date=data.as_of_date,
            memo=f"Month-end Unrealized FX Revaluation ({data.as_of_date.isoformat()})",
            currency=business.currency,
            idempotency_key=f"fx-reval-{data.as_of_date.isoformat()}-{uuid4().hex[:12]}",
            expected_version=business.version,
            lines=lines,
        ),
    )

    rev_jid: UUID | None = None
    if data.auto_reverse:
        rev_date = data.as_of_date + timedelta(days=1)
        rev_jid = accounting_service.post(
            db,
            who,
            bid,
            JournalCreate(
                accounting_date=rev_date,
                memo=f"Auto-reversal of Unrealized FX Revaluation ({data.as_of_date.isoformat()})",
                currency=business.currency,
                idempotency_key=f"fx-reval-rev-{rev_date.isoformat()}-{uuid4().hex[:12]}",
                expected_version=business.version,
                lines=rev_lines,
            ),
            reversal_of=reval_jid,
        )

    run_id = uuid4()
    db.execute(
        text(
            """
            INSERT INTO app.fx_revaluation_runs (
                id, business_id, period_id, as_of_date, journal_id,
                reversal_journal_id, total_unrealized_gain_loss, detail, created_by
            ) VALUES (
                :id, :bid, :pid, :as_of, :jid,
                :rjid, :tot, CAST(:detail AS jsonb), :uid
            )
            """
        ),
        {
            "id": run_id,
            "bid": bid,
            "pid": data.period_id,
            "as_of": data.as_of_date,
            "jid": reval_jid,
            "rjid": rev_jid,
            "tot": total_net,
            "detail": json.dumps(items),
            "uid": who.user.id,
        },
    )
    record(db, who.user.id, "fx.revaluation_posted", bid, run_id)

    return {
        **preview,
        "posted": True,
        "run_id": str(run_id),
        "journal_id": str(reval_jid),
        "reversal_journal_id": str(rev_jid) if rev_jid else None,
        "total_unrealized_gain_loss": str(total_net),
    }


def list_fx_revaluation_runs(db: Session, bid: UUID) -> list[dict[str, Any]]:
    rows = (
        db.execute(
            text(
                """
                SELECT id, period_id, as_of_date, journal_id, reversal_journal_id,
                       total_unrealized_gain_loss, detail, created_at
                FROM app.fx_revaluation_runs
                WHERE business_id = :bid
                ORDER BY as_of_date DESC, created_at DESC
                LIMIT 50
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
            "period_id": str(r["period_id"]) if r["period_id"] else None,
            "as_of_date": r["as_of_date"].isoformat(),
            "journal_id": str(r["journal_id"]),
            "reversal_journal_id": str(r["reversal_journal_id"])
            if r["reversal_journal_id"]
            else None,
            "total_unrealized_gain_loss": str(
                Decimal(str(r["total_unrealized_gain_loss"])).quantize(MONEY_PRECISION)
            ),
            "detail": r["detail"]
            if isinstance(r["detail"], list)
            else json.loads(r["detail"] or "[]"),
            "created_at": r["created_at"].isoformat(),
        }
        for r in rows
    ]
