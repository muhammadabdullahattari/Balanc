"""I1: Multi-tenant scheduled job runner with FOR UPDATE SKIP LOCKED leasing and domain dispatch."""

from __future__ import annotations

import argparse
import json
import logging
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from ledgerpilot.config import Settings, get_settings
from ledgerpilot.database import build_engine, set_context
from ledgerpilot.identity.dependencies import Principal
from ledgerpilot.identity.models import AuthSession, User
from ledgerpilot.shared.errors import DomainError

logger = logging.getLogger("ledgerpilot.jobs.scheduler")

ScheduledJobKind = Literal[
    "amortization_monthly",
    "accrual_month_end_scan",
    "accrual_day1_reversal",
    "flux_day1_analysis",
    "document_chase_24h",
    "cash_flow_early_warning",
    "recurring_invoices",
    "tax_filing_reminders",
    "scheduled_reports",
    "fx_rate_refresh",
    "whatsapp_weekly_digest",
]

DEFAULT_CRON_BY_KIND: dict[ScheduledJobKind, str] = {
    "amortization_monthly": "1 0 1 * *",
    "accrual_month_end_scan": "0 23 28-31 * *",
    "accrual_day1_reversal": "5 0 1 * *",
    "flux_day1_analysis": "15 0 1 * *",
    "document_chase_24h": "0 */6 * * *",
    "cash_flow_early_warning": "0 7 * * *",
    "recurring_invoices": "0 6 * * *",
    "tax_filing_reminders": "30 7 * * *",
    "scheduled_reports": "0 8 * * *",
    "fx_rate_refresh": "15 5 * * *",
    "whatsapp_weekly_digest": "0 9 * * 1",
}


def _safe_zone(timezone_name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo((timezone_name or "UTC").strip() or "UTC")
    except Exception:
        return ZoneInfo("UTC")


def compute_next_run(
    job_kind: ScheduledJobKind,
    from_dt: datetime | None = None,
    timezone: str = "UTC",
) -> datetime:
    """Compute the next deterministic UTC trigger timestamp honoring workspace timezone."""
    tz = _safe_zone(timezone)
    local_now = (from_dt or datetime.now(UTC)).astimezone(tz)
    if job_kind == "whatsapp_weekly_digest":
        days_ahead = (0 - local_now.weekday()) % 7
        target = (local_now + timedelta(days=days_ahead)).replace(
            hour=9, minute=0, second=0, microsecond=0
        )
        if target <= local_now:
            target = target + timedelta(days=7)
        return target.astimezone(UTC)
    if job_kind == "document_chase_24h":
        return (local_now + timedelta(hours=6)).astimezone(UTC)
    if job_kind in {
        "cash_flow_early_warning",
        "recurring_invoices",
        "tax_filing_reminders",
        "scheduled_reports",
        "fx_rate_refresh",
    }:
        hour_map = {
            "fx_rate_refresh": (5, 15),
            "recurring_invoices": (6, 0),
            "cash_flow_early_warning": (7, 0),
            "tax_filing_reminders": (7, 30),
            "scheduled_reports": (8, 0),
        }
        hr, mn = hour_map[job_kind]
        target = local_now.replace(hour=hr, minute=mn, second=0, microsecond=0)
        if target <= local_now:
            target = target + timedelta(days=1)
        return target.astimezone(UTC)
    year = local_now.year + (1 if local_now.month == 12 else 0)
    month = 1 if local_now.month == 12 else local_now.month + 1
    if job_kind == "accrual_month_end_scan":
        next_first = datetime(year, month, 1, 23, 0, tzinfo=tz)
        last_day = next_first - timedelta(days=1)
        if last_day > local_now:
            return last_day.astimezone(UTC)
        # Advance to last day of the following month
        next_year = year + (1 if month == 12 else 0)
        next_month = 1 if month == 12 else month + 1
        following_last = datetime(next_year, next_month, 1, 23, 0, tzinfo=tz) - timedelta(days=1)
        return following_last.astimezone(UTC)
    minute = (
        1
        if job_kind == "amortization_monthly"
        else (5 if job_kind == "accrual_day1_reversal" else 15)
    )
    return datetime(year, month, 1, 0, minute, tzinfo=tz).astimezone(UTC)


def upsert_scheduled_job(
    db: Session,
    *,
    business_id: UUID,
    actor_id: UUID,
    job_kind: ScheduledJobKind,
    cron_expr: str | None = None,
    timezone: str = "UTC",
    enabled: bool = True,
) -> dict[str, Any]:
    """Register or update a workspace scheduled automation job."""
    jid = uuid4()
    expr = (cron_expr or DEFAULT_CRON_BY_KIND[job_kind]).strip()
    tz_clean = str(_safe_zone(timezone))
    next_at = compute_next_run(job_kind, timezone=tz_clean)
    row = (
        db.execute(
            text(
                """
                INSERT INTO app.scheduled_jobs (
                  id, business_id, job_kind, cron_expr, timezone,
                  next_run_at, enabled, created_by
                ) VALUES (
                  :id, :bid, :jk, :cron, :tz, :nxt, :en, :uid
                )
                ON CONFLICT (business_id, job_kind) DO UPDATE SET
                  cron_expr = EXCLUDED.cron_expr,
                  timezone = EXCLUDED.timezone,
                  enabled = EXCLUDED.enabled,
                  next_run_at = EXCLUDED.next_run_at
                RETURNING id, job_kind, cron_expr, timezone, next_run_at, last_run_at, enabled
                """
            ),
            {
                "id": jid,
                "bid": business_id,
                "jk": job_kind,
                "cron": expr,
                "tz": tz_clean,
                "nxt": next_at,
                "en": enabled,
                "uid": actor_id,
            },
        )
        .mappings()
        .one()
    )
    return {
        "id": str(row["id"]),
        "job_kind": str(row["job_kind"]),
        "cron_expr": str(row["cron_expr"]),
        "timezone": str(row["timezone"]),
        "next_run_at": row["next_run_at"].isoformat(),
        "last_run_at": row["last_run_at"].isoformat() if row["last_run_at"] else None,
        "enabled": bool(row["enabled"]),
    }


def list_scheduled_jobs(db: Session, business_id: UUID) -> list[dict[str, Any]]:
    """List scheduled automation jobs for the workspace."""
    rows = (
        db.execute(
            text(
                """
                SELECT id, job_kind, cron_expr, timezone, next_run_at, last_run_at, enabled
                FROM app.scheduled_jobs
                WHERE business_id = :bid
                ORDER BY job_kind ASC
                """
            ),
            {"bid": business_id},
        )
        .mappings()
        .all()
    )
    return [
        {
            "id": str(r["id"]),
            "job_kind": str(r["job_kind"]),
            "cron_expression": str(r["cron_expr"]),
            "timezone": str(r["timezone"]),
            "next_run_at": r["next_run_at"].isoformat() if r["next_run_at"] else None,
            "last_run_at": r["last_run_at"].isoformat() if r["last_run_at"] else None,
            "enabled": bool(r["enabled"]),
        }
        for r in rows
    ]


def lease_next_due_job(
    db: Session,
    *,
    business_id: UUID,
    lease_seconds: int = 120,
) -> dict[str, Any] | None:
    """Atomically lease one due job for a specific business via FOR UPDATE SKIP LOCKED."""
    tok = f"sched-{uuid4().hex[:12]}"
    exp = datetime.now(UTC) + timedelta(seconds=lease_seconds)
    row = (
        db.execute(
            text(
                """
                UPDATE app.scheduled_jobs
                SET lease_token = :tok,
                    lease_expires_at = :exp
                WHERE id = (
                  SELECT id
                  FROM app.scheduled_jobs
                  WHERE business_id = :bid
                    AND enabled = true
                    AND next_run_at <= now()
                    AND (lease_expires_at IS NULL OR lease_expires_at <= now())
                  ORDER BY next_run_at ASC
                  LIMIT 1
                  FOR UPDATE SKIP LOCKED
                )
                RETURNING id, business_id, job_kind, cron_expr, timezone, lease_token
                """
            ),
            {"tok": tok, "exp": exp, "bid": business_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    return {
        "id": str(row["id"]),
        "business_id": str(row["business_id"]),
        "job_kind": str(row["job_kind"]),
        "timezone": str(row["timezone"]),
        "lease_token": str(row["lease_token"]),
    }


def lease_next_due_job_global(
    db: Session,
    *,
    lease_seconds: int = 180,
) -> dict[str, Any] | None:
    """Atomically lease one due job across all tenants via SECURITY DEFINER function."""
    tok = f"sched-{uuid4().hex[:12]}"
    row = (
        db.execute(
            text("SELECT * FROM app.claim_due_scheduled_job(:tok, :secs)"),
            {"tok": tok, "secs": lease_seconds},
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    return {
        "id": str(row["id"]),
        "business_id": str(row["business_id"]),
        "actor_id": str(row["actor_id"]),
        "job_kind": str(row["job_kind"]),
        "timezone": str(row["timezone"]),
        "lease_token": str(row["lease_token"]),
    }


def record_scheduled_run(
    db: Session,
    *,
    business_id: UUID,
    job_id: UUID,
    job_kind: ScheduledJobKind,
    period_key: str,
    status: Literal["completed", "skipped", "failed"],
    items_processed: int = 0,
    summary: dict[str, Any] | None = None,
    error_code: str = "",
    timezone: str = "UTC",
    retry_after_minutes: int | None = None,
) -> dict[str, Any]:
    """Record an idempotent job execution and advance next_run_at while clearing the lease."""
    idem_key = f"{job_kind}:{business_id}:{period_key}"
    existing = db.scalar(
        text(
            "SELECT id FROM app.scheduled_job_runs "
            "WHERE business_id = :bid AND idempotency_key = :ik"
        ),
        {"bid": business_id, "ik": idem_key},
    )
    if existing is not None:
        nxt = compute_next_run(job_kind, timezone=timezone)
        db.execute(
            text(
                """
                UPDATE app.scheduled_jobs
                SET next_run_at = :nxt,
                    lease_token = '',
                    lease_expires_at = NULL
                WHERE business_id = :bid AND id = :jid
                """
            ),
            {"nxt": nxt, "bid": business_id, "jid": job_id},
        )
        return {"run_id": str(existing), "idempotent_replay": True, "status": "skipped"}

    rid = uuid4()
    if status != "failed" or retry_after_minutes is None:
        db.execute(
            text(
                """
                INSERT INTO app.scheduled_job_runs (
                  id, business_id, job_id, job_kind, period_key, idempotency_key,
                  status, items_processed, summary_json, error_code
                ) VALUES (
                  :id, :bid, :jid, :jk, :pkey, :ik,
                  :st, :cnt, CAST(:sum AS jsonb), :err
                )
                """
            ),
            {
                "id": rid,
                "bid": business_id,
                "jid": job_id,
                "jk": job_kind,
                "pkey": period_key,
                "ik": idem_key,
                "st": status,
                "cnt": items_processed,
                "sum": json.dumps(summary or {}),
                "err": error_code[:80],
            },
        )
        nxt = compute_next_run(job_kind, timezone=timezone)
    else:
        # Transient failure: schedule bounded retry instead of skipping the entire period.
        nxt = datetime.now(UTC) + timedelta(minutes=max(5, retry_after_minutes))
        db.execute(
            text(
                """
                INSERT INTO app.scheduled_job_runs (
                  id, business_id, job_id, job_kind, period_key, idempotency_key,
                  status, items_processed, summary_json, error_code
                ) VALUES (
                  :id, :bid, :jid, :jk, :pkey, :ik,
                  'failed', :cnt, CAST(:sum AS jsonb), :err
                )
                """
            ),
            {
                "id": rid,
                "bid": business_id,
                "jid": job_id,
                "jk": job_kind,
                "pkey": period_key,
                "ik": f"{idem_key}:err:{rid.hex[:8]}",
                "cnt": items_processed,
                "sum": json.dumps(summary or {}),
                "err": error_code[:80],
            },
        )

    db.execute(
        text(
            """
            UPDATE app.scheduled_jobs
            SET last_run_at = now(),
                next_run_at = :nxt,
                lease_token = '',
                lease_expires_at = NULL
            WHERE business_id = :bid AND id = :jid
            """
        ),
        {"nxt": nxt, "bid": business_id, "jid": job_id},
    )
    return {
        "run_id": str(rid),
        "idempotent_replay": False,
        "status": status,
        "next_run_at": nxt.isoformat(),
    }


def _build_scheduled_principal(
    db: Session,
    *,
    actor_id: UUID,
    mfa_authorized: bool,
) -> Principal:
    """Construct a Principal for a verified active workspace member."""
    user = db.get(User, actor_id)
    if user is None or user.suspended:
        raise DomainError("ERR_ACTOR_UNAVAILABLE", "Scheduled job actor is unavailable.", 403)
    now_dt = datetime.now(UTC)
    session = AuthSession(
        id=uuid4(),
        user_id=user.id,
        family_id=uuid4(),
        refresh_hash="scheduled-worker",
        expires_at=now_dt + timedelta(minutes=10),
        mfa=mfa_authorized,
    )
    return Principal(user=user, family=session)


def _run_flux_scheduled(
    db: Session,
    settings: Settings,
    business_id: UUID,
    as_of: date,
) -> tuple[int, dict[str, Any]]:
    """Compute current vs prior month trial balance and run flux variance analysis."""
    from ledgerpilot.accounting.models import Account
    from ledgerpilot.reports import service as reports
    from ledgerpilot.reports.flux import generate_flux_report

    # Analyze the just-completed month if running on day 1, otherwise month-to-date.
    period_end = (as_of - timedelta(days=1)) if as_of.day == 1 else as_of
    period_start = period_end.replace(day=1)
    prior_end = period_start - timedelta(days=1)

    accounts = list(
        db.scalars(
            select(Account).where(Account.business_id == business_id, Account.active.is_(True))
        )
    )
    if not accounts:
        return 0, {"period_end": period_end.isoformat(), "accounts_analyzed": 0}

    curr_map = reports.balances(db, business_id, period_end)
    prev_map = reports.balances(db, business_id, prior_end)

    def _serialize(bal_map: dict[UUID, Decimal]) -> list[dict[str, Any]]:
        return [
            {
                "account_code": acc.code,
                "account_name": acc.name,
                "account_type": acc.kind,
                "balance": abs(bal_map.get(acc.id, Decimal("0.00"))).quantize(Decimal("0.01")),
            }
            for acc in accounts
        ]

    report = generate_flux_report(
        business_id=business_id,
        period_start=period_start,
        period_end=period_end,
        current_balances=_serialize(curr_map),
        prior_month_balances=_serialize(prev_map),
        settings=settings,
    )
    flagged = len(report.get("material_variances") or [])
    return len(accounts), {
        "period_start": period_start.isoformat(),
        "period_end": period_end.isoformat(),
        "accounts_analyzed": len(accounts),
        "material_variances": flagged,
    }


def _run_document_chase_scheduled(
    db: Session,
    settings: Settings,
    business_id: UUID,
    actor_id: UUID,
) -> tuple[int, dict[str, Any]]:
    """Chase missing receipts for unlinked bank expenses >24h old (max 25 per run, <3 attempts)."""
    from ledgerpilot.workspace.chasing import create_document_chase

    owner_email = db.scalar(
        text(
            """
            SELECT u.email
            FROM app.memberships m
            JOIN app.users u ON u.id = m.user_id
            WHERE m.business_id = :bid
              AND m.active = true
              AND NOT u.suspended
              AND u.verified = true
            ORDER BY (m.user_id = :actor) DESC, (m.role = 'owner') DESC
            LIMIT 1
            """
        ),
        {"bid": business_id, "actor": actor_id},
    )
    if not owner_email:
        return 0, {"chased": 0, "reason": "no_verified_recipient"}

    candidates = (
        db.execute(
            text(
                """
                SELECT br.id, br.description, br.amount
                FROM app.bank_rows br
                WHERE br.business_id = :bid
                  AND br.state = 'for_review'
                  AND br.amount < 0
                  AND br.created_at <= now() - interval '24 hours'
                  AND NOT EXISTS (
                      SELECT 1 FROM app.evidence_links el
                      WHERE el.business_id = br.business_id
                        AND el.resource_kind = 'bank_row'
                        AND el.resource_id = br.id
                  )
                  AND (
                      SELECT count(*) FROM app.document_chase_events dce
                      WHERE dce.business_id = br.business_id
                        AND dce.bank_transaction_id = br.id
                  ) < 3
                  AND NOT EXISTS (
                      SELECT 1 FROM app.document_chase_events recent
                      WHERE recent.business_id = br.business_id
                        AND recent.bank_transaction_id = br.id
                        AND (
                            recent.status = 'RESPONDED'
                            OR recent.created_at > now() - interval '24 hours'
                        )
                  )
                ORDER BY br.accounting_date DESC, br.id ASC
                LIMIT 25
                """
            ),
            {"bid": business_id},
        )
        .mappings()
        .all()
    )
    chased = 0
    failed = 0
    for row in candidates:
        try:
            with db.begin_nested():
                create_document_chase(
                    db,
                    settings,
                    business_id,
                    recipient_email=str(owner_email),
                    bank_transaction_id=UUID(str(row["id"])),
                    channel="email",
                    transaction_summary=f"{row['description']} ({Decimal(str(row['amount'])):.2f})",
                    actor_id=actor_id,
                )
            chased += 1
        except Exception as exc:
            logger.warning(
                "Scheduled chase skipped for bank_row=%s business=%s: %s",
                row["id"],
                business_id,
                exc,
            )
            failed += 1
    return chased, {"candidates": len(candidates), "chased": chased, "failed": failed}


def dispatch_scheduled_job(
    db: Session,
    settings: Settings,
    *,
    business_id: UUID,
    actor_id: UUID,
    job_kind: ScheduledJobKind,
    timezone: str = "UTC",
    as_of: date | None = None,
) -> tuple[Literal["completed", "skipped"], int, dict[str, Any]]:
    """Execute the real domain logic for one leased scheduled job inside RLS scope."""
    set_context(db, actor_id, business_id)
    tz = _safe_zone(timezone)
    today_local = as_of or datetime.now(tz).date()

    if job_kind == "accrual_month_end_scan":
        from ledgerpilot.workspace.accruals import scan_month_end_accruals

        staged = scan_month_end_accruals(db, business_id, today_local, actor_id)
        return (
            "completed",
            len(staged),
            {"period_end": today_local.isoformat(), "staged": len(staged)},
        )

    if job_kind == "accrual_day1_reversal":
        from ledgerpilot.workspace.accruals import run_day1_auto_reversals
        from ledgerpilot.workspace.auto_post import should_auto_post

        allowed, _ = should_auto_post(db, business_id, "accrual_day1_reversal", Decimal("0.01"))
        if not allowed:
            return (
                "skipped",
                0,
                {"reason": "auto_post_policy_disabled", "as_of": today_local.isoformat()},
            )
        principal = _build_scheduled_principal(db, actor_id=actor_id, mfa_authorized=True)
        res = run_day1_auto_reversals(
            db,
            principal,
            business_id,
            today_local,
            respect_auto_post_policy=True,
        )
        return "completed", int(res.get("reversed_count", 0)), res

    if job_kind == "amortization_monthly":
        from ledgerpilot.workspace.amortization import run_monthly_amortization
        from ledgerpilot.workspace.auto_post import should_auto_post

        allowed, _ = should_auto_post(db, business_id, "amortization_monthly", Decimal("0.01"))
        if not allowed:
            return (
                "skipped",
                0,
                {"reason": "auto_post_policy_disabled", "as_of": today_local.isoformat()},
            )
        principal = _build_scheduled_principal(db, actor_id=actor_id, mfa_authorized=True)
        res = run_monthly_amortization(
            db,
            principal,
            business_id,
            today_local,
            respect_auto_post_policy=True,
        )
        return "completed", int(res.get("posted_count", 0)), res

    if job_kind == "flux_day1_analysis":
        count, summary = _run_flux_scheduled(db, settings, business_id, today_local)
        return "completed", count, summary

    if job_kind == "document_chase_24h":
        count, summary = _run_document_chase_scheduled(db, settings, business_id, actor_id)
        return "completed", count, summary

    if job_kind == "cash_flow_early_warning":
        from ledgerpilot.notifications.cash_warning import run_cash_warning_scheduled

        count, summary = run_cash_warning_scheduled(
            db, settings, business_id, actor_id, today_local
        )
        return "completed", count, summary

    if job_kind == "recurring_invoices":
        from ledgerpilot.trade.recurring import run_due_recurring_invoices

        principal = _build_scheduled_principal(db, actor_id=actor_id, mfa_authorized=True)
        count, summary = run_due_recurring_invoices(
            db, settings, principal, business_id, today_local
        )
        return "completed", count, summary

    if job_kind == "tax_filing_reminders":
        from ledgerpilot.accounting.regional_tax import run_tax_filing_reminders_scheduled

        count, summary = run_tax_filing_reminders_scheduled(
            db, settings, business_id, actor_id, today_local
        )
        return "completed", count, summary

    if job_kind == "scheduled_reports":
        from ledgerpilot.reports.builder import run_scheduled_reports

        count, summary = run_scheduled_reports(db, settings, business_id, actor_id, today_local)
        return "completed", count, summary

    if job_kind == "fx_rate_refresh":
        from ledgerpilot.accounting.fx import refresh_fx_rates_live

        summary = refresh_fx_rates_live(db)
        return "completed", int(summary.get("currencies_updated", 0)), summary

    if job_kind == "whatsapp_weekly_digest":
        from ledgerpilot.workspace.whatsapp_two_way import run_weekly_whatsapp_digest

        count, summary = run_weekly_whatsapp_digest(
            db, settings, business_id, actor_id, today_local
        )
        return "completed", count, summary

    raise ValueError(f"Unsupported scheduled job kind: {job_kind}")


def run_due_scheduled_jobs_once(
    sessions: sessionmaker[Session],
    settings: Settings,
    *,
    max_jobs: int = 20,
) -> int:
    """Drain up to max_jobs due multi-tenant scheduled jobs with full error isolation."""
    processed = 0
    for _ in range(max_jobs):
        with sessions.begin() as lease_db:
            leased = lease_next_due_job_global(lease_db, lease_seconds=180)
        if leased is None:
            break

        bid = UUID(leased["business_id"])
        actor_id = UUID(leased["actor_id"])
        job_id = UUID(leased["id"])
        job_kind: ScheduledJobKind = leased["job_kind"]
        tz_name = leased.get("timezone") or "UTC"
        local_now = datetime.now(_safe_zone(tz_name))
        period_key = (
            local_now.strftime("%Y-%m-%d:%H")
            if job_kind == "document_chase_24h"
            else local_now.strftime("%Y-%m-%d")
        )

        with sessions.begin() as run_db:
            set_context(run_db, actor_id, bid)
            try:
                with run_db.begin_nested():
                    status, count, summary = dispatch_scheduled_job(
                        run_db,
                        settings,
                        business_id=bid,
                        actor_id=actor_id,
                        job_kind=job_kind,
                        timezone=tz_name,
                        as_of=local_now.date(),
                    )
                record_scheduled_run(
                    run_db,
                    business_id=bid,
                    job_id=job_id,
                    job_kind=job_kind,
                    period_key=period_key,
                    status=status,
                    items_processed=count,
                    summary={**summary, "leased_by": leased["lease_token"]},
                    timezone=tz_name,
                )
            except Exception as exc:
                err_code = getattr(exc, "code", type(exc).__name__)
                logger.exception(
                    "Scheduled job %s (%s) failed for business %s: %s",
                    job_id,
                    job_kind,
                    bid,
                    exc,
                )
                record_scheduled_run(
                    run_db,
                    business_id=bid,
                    job_id=job_id,
                    job_kind=job_kind,
                    period_key=period_key,
                    status="failed",
                    items_processed=0,
                    summary={"error": str(exc)[:300], "leased_by": leased["lease_token"]},
                    error_code=str(err_code)[:80],
                    timezone=tz_name,
                    retry_after_minutes=15,
                )
        processed += 1
    return processed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LedgerPilot scheduled automation runner.")
    parser.add_argument("--actor", type=UUID, default=None)
    parser.add_argument("--business", type=UUID, default=None)
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--interval", type=int, default=30)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    settings = get_settings()
    engine = build_engine(settings)
    sessions = sessionmaker(engine, expire_on_commit=False)
    try:
        while True:
            if args.business is not None and args.actor is not None:
                with sessions.begin() as db:
                    set_context(db, args.actor, args.business)
                    leased = lease_next_due_job(db, business_id=args.business)
                    if leased is not None:
                        tz_name = leased.get("timezone") or "UTC"
                        local_now = datetime.now(_safe_zone(tz_name))
                        jk: ScheduledJobKind = leased["job_kind"]
                        period_key = (
                            local_now.strftime("%Y-%m-%d:%H")
                            if jk == "document_chase_24h"
                            else local_now.strftime("%Y-%m-%d")
                        )
                        status, count, summary = dispatch_scheduled_job(
                            db,
                            settings,
                            business_id=args.business,
                            actor_id=args.actor,
                            job_kind=jk,
                            timezone=tz_name,
                            as_of=local_now.date(),
                        )
                        out = record_scheduled_run(
                            db,
                            business_id=args.business,
                            job_id=UUID(leased["id"]),
                            job_kind=jk,
                            period_key=period_key,
                            status=status,
                            items_processed=count,
                            summary={**summary, "leased_by": leased["lease_token"]},
                            timezone=tz_name,
                        )
                        print(json.dumps({"job": leased, "result": out}), flush=True)
            else:
                count = run_due_scheduled_jobs_once(sessions, settings)
                if count:
                    logger.info("Processed %d due scheduled job(s)", count)
            if not args.watch:
                break
            time.sleep(max(5, args.interval))
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
