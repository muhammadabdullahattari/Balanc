"""Auto-trigger hooks for balance sheet generation and period close/finalization."""

from __future__ import annotations

import logging
from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from ledgerpilot.audit.graph import execute_financial_audit
from ledgerpilot.audit.models import FinancialAuditRun
from ledgerpilot.audit.state import AuditMode, TriggerSource
from ledgerpilot.config import Settings, get_settings
from ledgerpilot.tenancy.models import Business

logger = logging.getLogger("ledgerpilot.operations")


def trigger_auto_audit(
    db: Session,
    *,
    business_id: UUID,
    actor_id: UUID,
    audit_type: AuditMode,
    trigger_source: TriggerSource,
    start_date: date,
    end_date: date,
    trigger_resource_id: str | None = None,
    settings: Settings | None = None,
) -> dict[str, Any] | None:
    """Run an automatic read-only consistency audit inside a savepoint.

    Uses a nested transaction so missing optional tables in isolated unit-test stubs
    never disrupt primary report or close operations, while real PostgreSQL sessions
    persist the full FinancialAuditRun record under RLS.
    """
    cfg = settings or get_settings()
    try:
        with db.begin_nested():
            # The business version changes with every posting, so an audit of the same
            # period at the same version would find the same thing. Reuse it instead.
            ledger_version = db.scalar(select(Business.version).where(Business.id == business_id))
            reused = db.scalar(
                select(FinancialAuditRun.id)
                .where(
                    FinancialAuditRun.business_id == business_id,
                    FinancialAuditRun.audit_type == audit_type,
                    FinancialAuditRun.trigger_source == trigger_source,
                    FinancialAuditRun.period_start == start_date,
                    FinancialAuditRun.period_end == end_date,
                    FinancialAuditRun.status.in_(("completed", "completed_empty")),
                    FinancialAuditRun.scope_filters["ledger_version"].astext == str(ledger_version),
                )
                .limit(1)
            )
            if reused is not None:
                return {"id": str(reused), "status": "reused"}
            filters: dict[str, Any] = {"ledger_version": ledger_version}
            if trigger_resource_id:
                filters["trigger_resource_id"] = trigger_resource_id
            res = execute_financial_audit(
                db,
                business_id=business_id,
                actor_id=actor_id,
                audit_type=audit_type,
                trigger_source=trigger_source,
                request_params={
                    "start_date": start_date.isoformat(),
                    "end_date": end_date.isoformat(),
                },
                scope_filters=filters,
                settings=cfg,
                persist=True,
            )
            return res
    except Exception as exc:
        logger.debug("Auto-triggered audit skipped (%s): %s", trigger_source, type(exc).__name__)
        return None
