"""Chart, periods, posting and exact ledger read APIs."""

from datetime import date
from decimal import Decimal, localcontext
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import ValidationError
from sqlalchemy import func, select, text, tuple_

from ledgerpilot.accounting import drafts, repository, service, tax, usage
from ledgerpilot.accounting.models import Account, Journal, JournalLine, Period
from ledgerpilot.accounting.schemas import (
    AccountBatchCreate,
    AccountCreate,
    AccountUpdate,
    DraftCreate,
    DraftPublish,
    DraftUpdate,
    JournalCreate,
    PeriodCreate,
    PeriodUpdate,
    ReversalCreate,
)
from ledgerpilot.audit.service import record
from ledgerpilot.identity.dependencies import DB, Identity
from ledgerpilot.shared import contracts
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.responses import (
    AccountRead,
    Identifier,
    JournalRead,
    Page,
    PeriodRead,
    TrialBalanceRead,
)
from ledgerpilot.tenancy.service import authorize, effective_policy, get_business

router = APIRouter(prefix="/businesses/{business_id}", tags=["accounting"])


@router.post(
    "/tax/remittances",
    status_code=201,
    response_model=contracts.responses["accounting.tax_remittance"],
    response_model_exclude_unset=True,
)
def tax_remittance(
    business_id: UUID,
    data: tax.Remittance,
    identity: Identity,
    db: DB,
) -> dict[str, object]:
    return tax.remit(business_id, data, identity, db)


@router.post(
    "/journal-drafts",
    status_code=201,
    response_model=contracts.responses["accounting.create_draft"],
    response_model_exclude_unset=True,
)
def create_draft(
    business_id: UUID, data: DraftCreate, identity: Identity, db: DB
) -> dict[str, object]:
    item = drafts.create(db, identity, business_id, data)
    return {"id": str(item.id), "version": item.version, "status": item.status}


@router.patch(
    "/journal-drafts/{journal_id}",
    response_model=contracts.responses["accounting.update_draft"],
    response_model_exclude_unset=True,
)
def update_draft(
    business_id: UUID, journal_id: UUID, data: DraftUpdate, identity: Identity, db: DB
) -> dict[str, object]:
    item = drafts.update(db, identity, business_id, journal_id, data)
    return {"id": str(item.id), "version": item.version, "status": item.status}


@router.post("/journal-drafts/{journal_id}/post", status_code=201, response_model=Identifier)
def publish_draft(
    business_id: UUID, journal_id: UUID, data: DraftPublish, identity: Identity, db: DB
) -> dict[str, str]:
    return {"id": str(drafts.publish(db, identity, business_id, journal_id, data))}


@router.post("/accounts", status_code=201, response_model=Identifier)
def create_account(
    business_id: UUID, data: AccountCreate, identity: Identity, db: DB
) -> dict[str, str]:
    authorize(db, identity, business_id, {"owner", "accountant"})
    get_business(db, business_id, lock=True)
    _require_free_codes(db, business_id, [data.code])
    account = Account(business_id=business_id, **data.model_dump())
    db.add(account)
    db.flush()
    record(db, identity.user.id, "account.created", business_id, account.id)
    return {"id": str(account.id)}


def _require_free_codes(
    db: DB, business_id: UUID, codes: list[str], keep: UUID | None = None
) -> None:
    """Account codes are unique per business, compared without regard to case."""
    wanted = [c.lower() for c in codes]
    repeated = sorted({c for c in wanted if wanted.count(c) > 1})
    if repeated:
        raise DomainError(
            "ERR_ACCOUNT_CODE_TAKEN",
            "Each account needs its own code. Repeated: " + ", ".join(repeated) + ".",
            409,
        )
    query = select(Account.code).where(
        Account.business_id == business_id, func.lower(Account.code).in_(wanted)
    )
    if keep:
        query = query.where(Account.id != keep)
    taken = sorted(db.scalars(query))
    if taken:
        raise DomainError(
            "ERR_ACCOUNT_CODE_TAKEN",
            "These codes are already used by other accounts: " + ", ".join(taken) + ".",
            409,
        )


@router.post(
    "/accounts/batch",
    status_code=201,
    response_model=contracts.responses["accounting.create_accounts"],
)
def create_accounts(
    business_id: UUID, data: AccountBatchCreate, identity: Identity, db: DB
) -> dict[str, object]:
    """Create several reviewed accounts at once; either all are created or none."""
    authorize(db, identity, business_id, {"owner", "accountant"})
    get_business(db, business_id, lock=True)
    _require_free_codes(db, business_id, [a.code for a in data.accounts])
    created = []
    for item in data.accounts:
        account = Account(business_id=business_id, **item.model_dump())
        db.add(account)
        db.flush()
        record(db, identity.user.id, "account.created", business_id, account.id)
        created.append(str(account.id))
    return {"ids": created}


@router.get("/accounts", response_model=Page[AccountRead])
def accounts(
    business_id: UUID,
    identity: Identity,
    db: DB,
    limit: int = Query(50, ge=1, le=200),
    cursor: UUID | None = None,
) -> dict[str, object]:
    authorize(db, identity, business_id)
    query = (
        select(Account)
        .where(Account.business_id == business_id)
        .order_by(Account.id)
        .limit(limit + 1)
    )
    if cursor:
        query = query.where(Account.id > cursor)
    rows = list(db.scalars(query))
    used = usage.used_accounts(db, business_id, [a.id for a in rows[:limit]])
    return {
        "items": [
            {
                "id": str(a.id),
                "code": a.code,
                "name": a.name,
                "kind": a.kind,
                "control": a.control,
                "active": a.active,
                "version": a.version,
                "in_use": a.id in used,
            }
            for a in rows[:limit]
        ],
        "next_cursor": str(rows[limit - 1].id) if len(rows) > limit else None,
    }


@router.patch(
    "/accounts/{account_id}",
    response_model=contracts.responses["accounting.update_account"],
    response_model_exclude_unset=True,
)
def update_account(
    business_id: UUID, account_id: UUID, data: AccountUpdate, identity: Identity, db: DB
) -> dict[str, object]:
    authorize(db, identity, business_id, {"owner", "accountant"})
    get_business(db, business_id, lock=True)
    account = repository.account(db, business_id, account_id)
    if not account:
        raise DomainError("ERR_NOT_FOUND", "Record not found.", 404)
    if account.version != data.expected_version:
        raise DomainError("ERR_VERSION", "Refresh the account before updating.", 409)
    sent = data.model_fields_set - {"expected_version"}
    definition = {
        field: getattr(data, field)
        for field in ("code", "name", "kind", "control")
        if field in sent and getattr(data, field) != getattr(account, field)
    }
    if definition:
        if usage.in_use(db, business_id, account.id):
            raise DomainError(
                "ERR_ACCOUNT_IN_USE",
                "This account is already used in your books, so its code, name and type "
                "can no longer change. You can still make it inactive.",
                409,
            )
        merged = {
            "code": account.code,
            "name": account.name,
            "kind": account.kind,
            "control": account.control,
        } | definition
        if "kind" in definition and "control" not in sent and merged["control"]:
            # A new type drops a purpose that no longer fits it.
            fits = {
                "ar": {"asset"},
                "ap": {"liability"},
                "loan_receivable": {"asset"},
                "loan_payable": {"liability"},
                "tax": {"asset", "liability"},
                "clearing": {"asset"},
            }
            if merged["kind"] not in fits[str(merged["control"])]:
                merged["control"] = None
        try:
            checked = AccountCreate.model_validate(merged)
        except ValidationError:
            raise DomainError(
                "ERR_VALIDATION",
                "Choose a control purpose that matches the classification.",
                422,
            ) from None
        if "code" in definition:
            _require_free_codes(db, business_id, [checked.code], keep=account.id)
        for field, value in checked.model_dump().items():
            setattr(account, field, value)
    if data.active is not None:
        account.active = data.active
    account.version += 1
    record(db, identity.user.id, "account.updated", business_id, account.id)
    return {
        "id": str(account.id),
        "version": account.version,
        "active": account.active,
        "code": account.code,
        "name": account.name,
        "kind": account.kind,
        "control": account.control,
    }


@router.post("/periods", status_code=201, response_model=Identifier)
def create_period(
    business_id: UUID, data: PeriodCreate, identity: Identity, db: DB
) -> dict[str, str]:
    authorize(db, identity, business_id, {"owner", "accountant"}, posting=True)
    get_business(db, business_id, lock=True)
    overlap = db.scalar(
        select(Period.id).where(
            Period.business_id == business_id,
            Period.start_date <= data.end_date,
            Period.end_date >= data.start_date,
        )
    )
    if overlap:
        raise DomainError("ERR_PERIOD_OVERLAP", "Periods cannot overlap.", 409)
    period = Period(business_id=business_id, **data.model_dump())
    db.add(period)
    db.flush()
    record(db, identity.user.id, "period.created", business_id, period.id)
    return {"id": str(period.id)}


@router.get("/periods", response_model=Page[PeriodRead])
def periods(
    business_id: UUID,
    identity: Identity,
    db: DB,
    limit: int = Query(50, ge=1, le=200),
    cursor: UUID | None = None,
) -> dict[str, object]:
    authorize(db, identity, business_id)
    query = (
        select(Period).where(Period.business_id == business_id).order_by(Period.id).limit(limit + 1)
    )
    if cursor:
        query = query.where(Period.id > cursor)
    rows = list(db.scalars(query))
    return {
        "items": [
            {
                "id": str(p.id),
                "start_date": p.start_date.isoformat(),
                "end_date": p.end_date.isoformat(),
                "locked": p.locked,
                "version": p.version,
                "status": p.status,
                "locked_by": str(p.locked_by) if p.locked_by else None,
            }
            for p in rows[:limit]
        ],
        "next_cursor": str(rows[limit - 1].id) if len(rows) > limit else None,
    }


@router.patch(
    "/periods/{period_id}",
    response_model=contracts.responses["accounting.lock_period"],
    response_model_exclude_unset=True,
)
def lock_period(
    business_id: UUID, period_id: UUID, data: PeriodUpdate, identity: Identity, db: DB
) -> dict[str, object]:
    authorize(db, identity, business_id, {"owner", "accountant"}, posting=True)
    get_business(db, business_id, lock=True)
    period = db.scalar(
        select(Period).where(Period.business_id == business_id, Period.id == period_id)
    )
    if not period:
        raise DomainError("ERR_NOT_FOUND", "Record not found.", 404)
    if period.version != data.expected_version:
        raise DomainError("ERR_VERSION", "Refresh the period before updating.", 409)
    period.locked = data.locked
    period.version += 1
    record(
        db,
        identity.user.id,
        "period.locked" if data.locked else "period.unlocked",
        business_id,
        period.id,
    )
    db.flush()
    response_payload: dict[str, object] = {
        "id": str(period.id),
        "locked": period.locked,
        "version": period.version,
    }
    if data.locked:
        from ledgerpilot.audit.triggers import trigger_auto_audit

        trigger_auto_audit(
            db,
            business_id=business_id,
            actor_id=identity.user.id,
            audit_type="auto_period_close",
            trigger_source="period_locked",
            start_date=period.start_date,
            end_date=period.end_date,
            trigger_resource_id=str(period.id),
        )
    return response_payload


@router.post("/journals", status_code=201, response_model=Identifier)
def post(business_id: UUID, data: JournalCreate, identity: Identity, db: DB) -> dict[str, str]:
    return {"id": str(service.post(db, identity, business_id, data))}


@router.get("/journals/{journal_id}", response_model=JournalRead)
def journal(business_id: UUID, journal_id: UUID, identity: Identity, db: DB) -> dict[str, object]:
    authorize(db, identity, business_id)
    item = repository.journal(db, business_id, journal_id)
    if not item:
        raise DomainError("ERR_NOT_FOUND", "Record not found.", 404)
    asset_id = None
    if item.idempotency_key.startswith("asset."):
        try:
            candidate = UUID(item.idempotency_key.split(".")[1])
            if db.scalar(
                text("SELECT id FROM app.fixed_assets WHERE business_id=:b AND id=:id"),
                {"b": business_id, "id": candidate},
            ):
                asset_id = str(candidate)
        except (ValueError, IndexError):
            pass
    reversed_by = repository.reversal_id(db, business_id, journal_id)
    return {
        "id": str(item.id),
        "accounting_date": item.accounting_date.isoformat(),
        "memo": item.memo,
        "currency": item.currency,
        "asset_id": asset_id,
        "reversal_of": str(item.reversal_of) if item.reversal_of else None,
        "status": "reversed" if reversed_by else item.status,
        "reversed_by": str(reversed_by) if reversed_by else None,
        "version": item.version,
        "operation_key": str(item.operation_key),
        "period_id": str(item.period_id) if item.period_id else None,
        "policy_id": str(item.policy_id) if item.policy_id else None,
        "source_kind": item.source_kind,
        "source_id": str(item.source_id) if item.source_id else None,
        "approved_by": str(item.approved_by) if item.approved_by else None,
        "posted_at": item.posted_at.isoformat() if item.posted_at else None,
        "book": item.book,
        "lines": [
            {
                "account_id": str(line.account_id),
                "debit": str(line.debit),
                "credit": str(line.credit),
                "position": line.position,
            }
            for line in repository.lines(db, business_id, journal_id)
        ],
    }


@router.post("/journals/{journal_id}/line-evidence", status_code=201)
def attach_journal_line_evidence(
    business_id: UUID,
    journal_id: UUID,
    body: dict[str, Any],
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    """Attach immutable line-level evidence provenance (document + region + model + approver)."""
    import json
    from uuid import uuid4

    authorize(db, identity, business_id, {"owner", "accountant", "bookkeeper"})
    item = repository.journal(db, business_id, journal_id)
    if not item:
        raise DomainError("ERR_NOT_FOUND", "Journal not found.", 404)

    line_id = UUID(str(body["journal_line_id"]))
    ev_id = UUID(str(body["evidence_id"]))
    page = max(1, int(body.get("page") or 1))
    region = body.get("region") if isinstance(body.get("region"), dict) else {}
    model_version = str(body.get("model_version") or "manual-review")[:160]
    field_name = str(body.get("extraction_field") or "amount")[:120]

    link_id = uuid4()
    db.execute(
        text(
            """
            INSERT INTO app.journal_line_evidence (
              id, business_id, journal_id, journal_line_id, evidence_id,
              page, region, model_version, extraction_field, approved_by
            ) VALUES (
              :id, :bid, :jid, :lid, :eid,
              :pg, CAST(:reg AS jsonb), :mv, :ef, :uid
            )
            """
        ),
        {
            "id": link_id,
            "bid": business_id,
            "jid": journal_id,
            "lid": line_id,
            "eid": ev_id,
            "pg": page,
            "reg": json.dumps(region),
            "mv": model_version,
            "ef": field_name,
            "uid": identity.user.id,
        },
    )
    return {
        "id": str(link_id),
        "journal_id": str(journal_id),
        "journal_line_id": str(line_id),
        "evidence_id": str(ev_id),
        "page": page,
        "region": region,
        "model_version": model_version,
        "extraction_field": field_name,
        "approved_by": str(identity.user.id),
    }


@router.get("/journals/{journal_id}/line-evidence")
def list_journal_line_evidence(
    business_id: UUID,
    journal_id: UUID,
    identity: Identity,
    db: DB,
) -> dict[str, Any]:
    """Retrieve immutable line-level evidence links for a journal."""
    authorize(db, identity, business_id)
    rows = (
        db.execute(
            text(
                """
                SELECT id, journal_line_id, evidence_id, page, region,
                       model_version, extraction_field, approved_by, created_at
                FROM app.journal_line_evidence
                WHERE business_id = :bid AND journal_id = :jid
                ORDER BY created_at ASC
                """
            ),
            {"bid": business_id, "jid": journal_id},
        )
        .mappings()
        .all()
    )
    return {
        "journal_id": str(journal_id),
        "items": [
            {
                "id": str(r["id"]),
                "journal_line_id": str(r["journal_line_id"]),
                "evidence_id": str(r["evidence_id"]),
                "page": int(r["page"]),
                "region": dict(r["region"] or {}),
                "model_version": str(r["model_version"]),
                "extraction_field": str(r["extraction_field"]),
                "approved_by": str(r["approved_by"]),
                "created_at": r["created_at"].isoformat(),
            }
            for r in rows
        ],
    }


@router.post("/journals/{journal_id}/reversal", status_code=201, response_model=Identifier)
def reverse(
    business_id: UUID, journal_id: UUID, data: ReversalCreate, identity: Identity, db: DB
) -> dict[str, str]:
    return {"id": str(service.reverse(db, identity, business_id, journal_id, data))}


@router.get(
    "/ledger",
    response_model=contracts.responses["accounting.ledger"],
    response_model_exclude_unset=True,
)
def ledger(
    business_id: UUID,
    identity: Identity,
    db: DB,
    start: date,
    end: date,
    limit: int = Query(50, ge=1, le=200),
    cursor: str | None = Query(default=None, max_length=140),
    account_id: UUID | None = None,
) -> dict[str, object]:
    authorize(db, identity, business_id)
    if start > end:
        raise DomainError("ERR_DATE", "Invalid date range.")
    query = select(Journal, JournalLine).join(
        JournalLine,
        (JournalLine.journal_id == Journal.id) & (JournalLine.business_id == Journal.business_id),
    )
    query = (
        query.where(
            Journal.business_id == business_id,
            Journal.status == "posted",
            Journal.accounting_date.between(start, end),
        )
        .order_by(Journal.accounting_date, Journal.id, JournalLine.position)
        .limit(limit + 1)
    )
    if cursor:
        try:
            cursor_date, cursor_journal, cursor_position = cursor.split("|")
            position = int(cursor_position)
            if not 1 <= position <= 200:
                raise ValueError
            key = (date.fromisoformat(cursor_date), UUID(cursor_journal), position)
        except (ValueError, TypeError):
            raise DomainError("ERR_CURSOR", "Invalid ledger cursor.") from None
        query = query.where(tuple_(Journal.accounting_date, Journal.id, JournalLine.position) > key)
    if account_id:
        query = query.where(JournalLine.account_id == account_id)
    rows = list(db.execute(query))
    b = get_business(db, business_id)
    return {
        "currency": b.currency,
        "timezone": b.timezone,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "report_type": "posted_general_ledger",
        "items": [
            {
                "id": str(line.id),
                "journal_id": str(j.id),
                "date": str(j.accounting_date),
                "account_id": str(line.account_id),
                "debit": str(line.debit),
                "credit": str(line.credit),
            }
            for j, line in rows[:limit]
        ],
        "next_cursor": (
            f"{rows[limit - 1][0].accounting_date}|{rows[limit - 1][0].id}|"
            f"{rows[limit - 1][1].position}"
        )
        if len(rows) > limit
        else None,
    }


@router.get("/trial-balance", response_model=TrialBalanceRead)
def trial_balance(business_id: UUID, identity: Identity, db: DB, as_of: date) -> dict[str, object]:
    authorize(db, identity, business_id)
    b = get_business(db, business_id)
    policy = effective_policy(db, b, as_of)
    rows = repository.trial_balance(db, business_id, as_of)
    with localcontext() as context:
        context.prec = 60
        debit = sum((Decimal(str(r["debit"])) for r in rows), Decimal(0))
        credit = sum((Decimal(str(r["credit"])) for r in rows), Decimal(0))
    return {
        "as_of": as_of.isoformat(),
        "currency": b.currency,
        "timezone": b.timezone,
        "policy_version": policy.version if policy else 1,
        "report_type": "posted_trial_balance",
        "items": rows,
        "total_debit": str(debit),
        "total_credit": str(credit),
        "balanced": debit == credit,
    }
