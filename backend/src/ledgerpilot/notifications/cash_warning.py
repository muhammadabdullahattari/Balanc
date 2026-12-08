"""Cash-flow early warning engine built on the deterministic 13-week forecast & AR/AP aging."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from ledgerpilot.accounting.models import Account
from ledgerpilot.config import Settings
from ledgerpilot.reports import service as reports_service
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.schemas import Schema
from ledgerpilot.tenancy.service import get_business
from ledgerpilot.trade import repository as trade_repo
from ledgerpilot.trade.models import Party, TradeDocument

WarningLocale = Literal["en", "ur", "ur-Latn"]


class CashWarningPolicyUpdate(Schema):
    min_cash_buffer: str = Field(default="0.00", max_length=32)
    payroll_reserve_amount: str = Field(default="0.00", max_length=32)
    warning_horizon_weeks: int = Field(default=6, ge=1, le=13)
    notify_email: bool = True
    locale: WarningLocale = "en"
    enabled: bool = True


def _parse_nonneg_decimal(raw: str, field_name: str) -> Decimal:
    try:
        val = Decimal(str(raw).strip().replace(",", ""))
    except Exception:
        raise DomainError(
            "ERR_VALIDATION", f"Invalid decimal amount for {field_name}.", 422
        ) from None
    if val < 0:
        raise DomainError("ERR_VALIDATION", f"{field_name} cannot be negative.", 422)
    return val.quantize(Decimal("0.01"))


def get_cash_warning_policy(db: Session, business_id: UUID) -> dict[str, Any]:
    """Load per-workspace cash warning threshold policy (or clean defaults)."""
    row = (
        db.execute(
            text(
                """
                SELECT min_cash_buffer, payroll_reserve_amount, warning_horizon_weeks,
                       notify_email, locale, enabled, last_alerted_week_start, last_alerted_at
                FROM app.cash_warning_policies
                WHERE business_id = :bid
                """
            ),
            {"bid": business_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        return {
            "min_cash_buffer": "0.00",
            "payroll_reserve_amount": "0.00",
            "warning_horizon_weeks": 6,
            "notify_email": True,
            "locale": "en",
            "enabled": True,
            "last_alerted_week_start": None,
            "last_alerted_at": None,
        }
    return {
        "min_cash_buffer": f"{Decimal(str(row['min_cash_buffer'])):.2f}",
        "payroll_reserve_amount": f"{Decimal(str(row['payroll_reserve_amount'])):.2f}",
        "warning_horizon_weeks": int(row["warning_horizon_weeks"]),
        "notify_email": bool(row["notify_email"]),
        "locale": str(row["locale"] or "en"),
        "enabled": bool(row["enabled"]),
        "last_alerted_week_start": (
            row["last_alerted_week_start"].isoformat()
            if row["last_alerted_week_start"] is not None
            else None
        ),
        "last_alerted_at": (
            row["last_alerted_at"].isoformat() if row["last_alerted_at"] is not None else None
        ),
    }


def upsert_cash_warning_policy(
    db: Session,
    business_id: UUID,
    actor_id: UUID,
    payload: CashWarningPolicyUpdate,
) -> dict[str, Any]:
    """Persist threshold settings and keep the daily scheduled check aligned."""
    min_buf = _parse_nonneg_decimal(payload.min_cash_buffer, "min_cash_buffer")
    payroll_res = _parse_nonneg_decimal(payload.payroll_reserve_amount, "payroll_reserve_amount")
    db.execute(
        text(
            """
            INSERT INTO app.cash_warning_policies (
                business_id, min_cash_buffer, payroll_reserve_amount,
                warning_horizon_weeks, notify_email, locale, enabled, updated_by, updated_at
            ) VALUES (
                :bid, :buf, :pay, :hz, :notify, :loc, :en, :uid, now()
            )
            ON CONFLICT (business_id) DO UPDATE SET
                min_cash_buffer = EXCLUDED.min_cash_buffer,
                payroll_reserve_amount = EXCLUDED.payroll_reserve_amount,
                warning_horizon_weeks = EXCLUDED.warning_horizon_weeks,
                notify_email = EXCLUDED.notify_email,
                locale = EXCLUDED.locale,
                enabled = EXCLUDED.enabled,
                updated_by = EXCLUDED.updated_by,
                updated_at = now()
            """
        ),
        {
            "bid": business_id,
            "buf": min_buf,
            "pay": payroll_res,
            "hz": int(payload.warning_horizon_weeks),
            "notify": bool(payload.notify_email),
            "loc": payload.locale,
            "en": bool(payload.enabled),
            "uid": actor_id,
        },
    )
    # Keep daily worker scheduler synced for automatic alerts
    business = get_business(db, business_id)
    from ledgerpilot.jobs.scheduler import upsert_scheduled_job

    upsert_scheduled_job(
        db,
        business_id=business_id,
        actor_id=actor_id,
        job_kind="cash_flow_early_warning",
        timezone=business.timezone,
        enabled=bool(payload.enabled and payload.notify_email),
    )
    return get_cash_warning_policy(db, business_id)


def _select_cash_accounts(db: Session, business_id: UUID) -> list[Account]:
    plain_assets = list(
        db.scalars(
            select(Account)
            .where(
                Account.business_id == business_id,
                Account.kind == "asset",
                Account.control.is_(None),
                Account.active.is_(True),
            )
            .order_by(Account.code, Account.id)
        )
    )
    cash_like = [
        a
        for a in plain_assets
        if any(
            kw in a.name.lower()
            for kw in ("cash", "bank", "checking", "savings", "treasury", "meezan", "hbl", "ubl")
        )
        or a.code.startswith(("10", "11"))
    ]
    return cash_like or plain_assets


def _actionable_ar_ap(
    db: Session,
    business_id: UUID,
    as_of: date,
    horizon_end: date,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    docs = list(
        db.scalars(
            select(TradeDocument)
            .where(
                TradeDocument.business_id == business_id,
                TradeDocument.kind.in_(["invoice", "bill"]),
                TradeDocument.accounting_date <= as_of,
                TradeDocument.disputed.is_(False),
                TradeDocument.due_date <= horizon_end,
            )
            .order_by(TradeDocument.due_date, TradeDocument.id)
            .limit(200)
        )
    )
    if not docs:
        return [], []
    due_map = trade_repo.due_snapshots(db, business_id, [as_of], [d.id for d in docs])[as_of]
    party_ids = list({d.party_id for d in docs})
    parties = {
        p.id: p
        for p in db.scalars(
            select(Party).where(Party.business_id == business_id, Party.id.in_(party_ids))
        )
    }

    ar_items: list[dict[str, Any]] = []
    ap_items: list[dict[str, Any]] = []
    for doc in docs:
        open_amt = due_map.get(doc.id, Decimal("0.00"))
        if open_amt <= Decimal("0.00"):
            continue
        party = parties.get(doc.party_id)
        days_overdue = (as_of - doc.due_date).days
        entry = {
            "document_id": str(doc.id),
            "number": doc.number,
            "party_name": party.name if party else "Unknown contact",
            "party_email": party.email if party else None,
            "due_date": doc.due_date.isoformat(),
            "days_overdue": max(0, days_overdue),
            "open_amount": f"{open_amt:.2f}",
            "action_path": (
                f"/sales?document={doc.id}"
                if doc.kind == "invoice"
                else f"/purchases?document={doc.id}"
            ),
        }
        if doc.kind == "invoice":
            ar_items.append(entry)
        else:
            ap_items.append(entry)

    # Chase biggest / most overdue invoices first; defer largest upcoming bills first
    ar_items.sort(key=lambda x: (-int(x["days_overdue"]), -Decimal(x["open_amount"])))
    ap_items.sort(key=lambda x: (-Decimal(x["open_amount"]), x["due_date"]))
    return ar_items[:3], ap_items[:2]


def evaluate_cash_warnings(
    db: Session,
    business_id: UUID,
    *,
    as_of: date | None = None,
    locale: WarningLocale | None = None,
) -> dict[str, Any]:
    """Compute live cash-flow early warnings with clickable invoice chase & bill defer actions."""
    business = get_business(db, business_id)
    ref_date = as_of or date.today()
    policy = get_cash_warning_policy(db, business_id)
    active_locale: WarningLocale = locale or (
        policy["locale"] if policy["locale"] in ("en", "ur", "ur-Latn") else "en"
    )
    min_buf = Decimal(policy["min_cash_buffer"])
    payroll_res = Decimal(policy["payroll_reserve_amount"])
    threshold = (min_buf + payroll_res).quantize(Decimal("0.01"))
    horizon = int(policy["warning_horizon_weeks"])

    cash_accounts = _select_cash_accounts(db, business_id)
    if not cash_accounts:
        empty_en = "Add or activate a cash/bank account to monitor 13-week cash runway."
        return {
            "status": "no_cash_accounts",
            "currency": business.currency,
            "as_of": ref_date.isoformat(),
            "current_cash": "0.00",
            "threshold": f"{threshold:.2f}",
            "min_cash_buffer": f"{min_buf:.2f}",
            "payroll_reserve_amount": f"{payroll_res:.2f}",
            "horizon_weeks": horizon,
            "breach_week": None,
            "breach_week_start": None,
            "breach_closing_cash": None,
            "shortfall_amount": "0.00",
            "invoices_to_chase": [],
            "bills_to_defer": [],
            "summaries": {
                "en": empty_en,
                "ur": "کیش فلو الرٹس کے لیے پہلے اپنا بینک یا کیش اکاؤنٹ شامل کریں۔",
                "ur-Latn": (
                    "Cash-flow alerts ke liye pehle apna bank ya cash account shamil karein."
                ),
            },
            "summary": empty_en,
            "verified_against_ledger": True,
            "policy": policy,
        }

    bank_ids = [a.id for a in cash_accounts]
    bal_map = reports_service.balances(db, business_id, ref_date, bank_ids)
    current_cash = sum((bal_map.get(aid, Decimal("0.00")) for aid in bank_ids), Decimal("0.00"))
    fc = reports_service.forecast(db, business_id, ref_date, bank_ids, None)
    weeks = fc["weeks"][:horizon]

    breach: dict[str, Any] | None = None
    for wk in weeks:
        closing = Decimal(str(wk["closing_cash"]))
        if closing < threshold or closing < Decimal("0.00"):
            breach = wk
            break

    if breach is None:
        ok_en = (
            f"Cash stays above {business.currency} {threshold:,.2f} across the next "
            f"{horizon} weeks (current cash: {business.currency} {current_cash:,.2f})."
        )
        ok_ur = (
            f"آئندہ {horizon} ہفتوں میں آپ کا کیش {business.currency} {threshold:,.2f} سے اوپر ہے "
            f"(موجودہ کیش: {business.currency} {current_cash:,.2f})۔"
        )
        ok_roman = (
            f"Aglay {horizon} hafton mein aap ka cash {business.currency} {threshold:,.2f} "
            f"se upar hai (maujooda cash: {business.currency} {current_cash:,.2f})."
        )
        summaries = {"en": ok_en, "ur": ok_ur, "ur-Latn": ok_roman}
        return {
            "status": "healthy",
            "currency": business.currency,
            "as_of": ref_date.isoformat(),
            "current_cash": f"{current_cash:.2f}",
            "threshold": f"{threshold:.2f}",
            "min_cash_buffer": f"{min_buf:.2f}",
            "payroll_reserve_amount": f"{payroll_res:.2f}",
            "horizon_weeks": horizon,
            "breach_week": None,
            "breach_week_start": None,
            "breach_closing_cash": None,
            "shortfall_amount": "0.00",
            "invoices_to_chase": [],
            "bills_to_defer": [],
            "summaries": summaries,
            "summary": summaries[active_locale],
            "verified_against_ledger": True,
            "policy": policy,
        }

    closing_cash = Decimal(str(breach["closing_cash"])).quantize(Decimal("0.01"))
    shortfall = max(Decimal("0.00"), (threshold - closing_cash)).quantize(Decimal("0.01"))
    week_num = int(breach["week"])
    week_start = breach["start_date"]
    week_start_iso = week_start.isoformat() if isinstance(week_start, date) else str(week_start)
    horizon_end = ref_date + timedelta(days=horizon * 7)
    invoices_to_chase, bills_to_defer = _actionable_ar_ap(db, business_id, ref_date, horizon_end)
    severity = "critical" if closing_cash < Decimal("0.00") else "warning"

    reason_en = (
        "below payroll + buffer"
        if payroll_res > 0
        else ("below zero" if closing_cash < 0 else "below minimum buffer")
    )
    action_bits_en = []
    if invoices_to_chase:
        action_bits_en.append(f"chase {len(invoices_to_chase)} invoice(s)")
    if bills_to_defer:
        action_bits_en.append(f"defer {len(bills_to_defer)} bill(s)")
    action_tail = f" — {' / '.join(action_bits_en)}" if action_bits_en else ""

    sum_en = (
        f"Cash drops {reason_en} in Week {week_num} ({week_start_iso}): "
        f"projected {business.currency} {closing_cash:,.2f} vs target "
        f"{business.currency} {threshold:,.2f} (gap {business.currency} {shortfall:,.2f})"
        f"{action_tail}."
    )
    sum_ur = (
        f"ہفتہ {week_num} ({week_start_iso}) میں کیش ہدف {business.currency} {threshold:,.2f} "
        f"سے کم ہو کر {business.currency} {closing_cash:,.2f} رہ جائے گا "
        f"(کمی: {business.currency} {shortfall:,.2f}) — "
        f"{len(invoices_to_chase)} انوائسز کی وصولی کریں / {len(bills_to_defer)} بل مؤخر کریں۔"
    )
    sum_roman = (
        f"Hafta {week_num} ({week_start_iso}) mein cash target "
        f"{business.currency} {threshold:,.2f} "
        f"se neechay {business.currency} {closing_cash:,.2f} par aa raha hai "
        f"(kami: {business.currency} {shortfall:,.2f}) — "
        f"{len(invoices_to_chase)} invoices chase karein / "
        f"{len(bills_to_defer)} bills defer karein."
    )
    summaries = {"en": sum_en, "ur": sum_ur, "ur-Latn": sum_roman}
    return {
        "status": severity,
        "currency": business.currency,
        "as_of": ref_date.isoformat(),
        "current_cash": f"{current_cash:.2f}",
        "threshold": f"{threshold:.2f}",
        "min_cash_buffer": f"{min_buf:.2f}",
        "payroll_reserve_amount": f"{payroll_res:.2f}",
        "horizon_weeks": horizon,
        "breach_week": week_num,
        "breach_week_start": week_start_iso,
        "breach_closing_cash": f"{closing_cash:.2f}",
        "shortfall_amount": f"{shortfall:.2f}",
        "invoices_to_chase": invoices_to_chase,
        "bills_to_defer": bills_to_defer,
        "summaries": summaries,
        "summary": summaries[active_locale],
        "verified_against_ledger": True,
        "policy": policy,
    }


def run_cash_warning_scheduled(
    db: Session,
    settings: Settings,
    business_id: UUID,
    actor_id: UUID,
    as_of: date,
) -> tuple[int, dict[str, Any]]:
    """Scheduled worker entrypoint: evaluate cash warnings and queue email if newly breached."""
    evaluation = evaluate_cash_warnings(db, business_id, as_of=as_of)
    policy = evaluation["policy"]
    if not policy["enabled"] or evaluation["status"] not in {"warning", "critical"}:
        return 0, {"status": evaluation["status"], "notified": 0}
    if not policy["notify_email"]:
        return 0, {"status": evaluation["status"], "notified": 0, "reason": "email_disabled"}
    breach_start = evaluation["breach_week_start"]
    if policy.get("last_alerted_week_start") == breach_start:
        return 0, {"status": evaluation["status"], "notified": 0, "reason": "already_alerted"}

    recipients = [
        str(r["email"])
        for r in db.execute(
            text(
                """
                SELECT u.email
                FROM app.memberships m
                JOIN app.users u ON u.id = m.user_id
                WHERE m.business_id = :bid
                  AND m.active
                  AND NOT u.suspended
                  AND m.role IN ('owner', 'accountant')
                LIMIT 5
                """
            ),
            {"bid": business_id},
        )
        .mappings()
        .all()
        if r["email"]
    ]
    if not recipients:
        return 0, {"status": evaluation["status"], "notified": 0, "reason": "no_recipients"}

    from ledgerpilot.identity.mail import enqueue_workspace_email

    sent = 0
    for email in recipients:
        ok, _prov, _errs, _jid = enqueue_workspace_email(
            db,
            settings,
            business_id=business_id,
            actor_id=actor_id,
            recipient=email,
            subject=f"Cash-Flow Early Warning: Week {evaluation['breach_week']} Shortfall",
            body_text=(
                f"{evaluation['summary']}\n\n"
                f"Urdu: {evaluation['summaries']['ur']}\n"
                f"Roman Urdu: {evaluation['summaries']['ur-Latn']}\n"
            ),
            tag="cash_flow_early_warning",
            idempotency_key=f"cashwarn:{business_id}:{breach_start}:{email}",
            prefer_sync=True,
        )
        if ok:
            sent += 1

    db.execute(
        text(
            """
            UPDATE app.cash_warning_policies
            SET last_alerted_week_start = :ws,
                last_alerted_at = now()
            WHERE business_id = :bid
            """
        ),
        {"ws": date.fromisoformat(str(breach_start)), "bid": business_id},
    )
    return sent, {
        "status": evaluation["status"],
        "breach_week": evaluation["breach_week"],
        "shortfall_amount": evaluation["shortfall_amount"],
        "notified": sent,
    }
