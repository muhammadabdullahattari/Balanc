"""Bank feed import. Rows come only from the provider; nothing is substituted."""

import hashlib
import time
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from ledgerpilot.audit.service import record
from ledgerpilot.banking.models import BankImport, BankRow
from ledgerpilot.banking.service import import_limit
from ledgerpilot.config import Settings
from ledgerpilot.provider_integrations import provider
from ledgerpilot.shared import operations as ops
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.tenancy.models import Business
from ledgerpilot.tenancy.service import get_business

STRIPE_TRANSACTIONS_URL = "https://api.stripe.com/v1/balance_transactions"
PAGE_SIZE = 100
MAX_ROWS = 500
# Paging stops here so the request's open database transaction does not sit idle too long.
FETCH_BUDGET_SECONDS = 8.0


@dataclass(frozen=True)
class FeedItem:
    external_id: str
    accounting_date: date
    description: str
    amount: Decimal


@dataclass(frozen=True)
class Feed:
    items: list[FeedItem]
    received: int
    ignored: int  # zero value, another currency, or missing an ID, date or amount
    more_available: bool


def credential_cipher(settings: Settings) -> Fernet:
    """Cipher for stored connector credentials."""
    if settings.evidence_encryption_key:
        return Fernet(settings.evidence_encryption_key.get_secret_value().encode("utf-8"))
    import base64

    derived = hashlib.sha256(
        settings.session_signing_key.get_secret_value().encode("utf-8")
    ).digest()
    return Fernet(base64.urlsafe_b64encode(derived))


def stripe_credential(
    db: Session, settings: Settings, business_id: UUID, connector_id: UUID | None = None
) -> tuple[UUID, str]:
    """The business's own connected Stripe key. Deployment-wide keys are never used."""
    rows = (
        db.execute(
            text(
                "SELECT id, encrypted_credentials FROM app.connector_accounts "
                "WHERE business_id = :b AND connector_kind = 'stripe_fc' "
                "AND status = 'connected' AND encrypted_credentials <> '' "
                "AND (CAST(:c AS uuid) IS NULL OR id = :c) ORDER BY created_at LIMIT 2"
            ),
            {"b": business_id, "c": connector_id},
        )
        .mappings()
        .all()
    )
    if not rows:
        raise DomainError(
            "ERR_FEED_NOT_CONNECTED",
            "Connect this business's Stripe account under Connections before importing.",
            409,
        )
    if len(rows) > 1:
        raise DomainError(
            "ERR_FEED_AMBIGUOUS",
            "More than one Stripe account is connected. Import from the one you want "
            "under Connections.",
            409,
        )
    try:
        token = credential_cipher(settings).decrypt(
            str(rows[0]["encrypted_credentials"]).encode("ascii")
        )
    except (InvalidToken, ValueError):
        raise DomainError(
            "ERR_FEED_NOT_CONNECTED",
            "The saved Stripe connection cannot be read. Connect it again.",
            409,
        ) from None
    return UUID(str(rows[0]["id"])), token.decode("utf-8")


def _item(raw: object, currency: str, precision: int, zone: ZoneInfo) -> FeedItem | None:
    if not isinstance(raw, dict):
        return None
    external_id, net, created = raw.get("id"), raw.get("net"), raw.get("created")
    if (
        not isinstance(external_id, str)
        or not 0 < len(external_id) <= 160
        or type(net) is not int
        or net == 0
        or type(created) is not int
        or str(raw.get("currency", "")).upper() != currency
    ):
        return None
    description = raw.get("description") or f"Stripe {raw.get('type') or 'transaction'}"
    return FeedItem(
        external_id=external_id,
        accounting_date=datetime.fromtimestamp(created, zone).date(),
        description=str(description)[:1000],
        # Stripe reports integer minor units of the transaction currency.
        amount=Decimal(net).scaleb(-precision),
    )


def fetch_stripe(token: str, business: Business) -> Feed:
    """Newest transactions first. Any provider failure raises before anything is saved."""
    zone = ZoneInfo(business.timezone)
    currency = business.currency.upper()
    items: list[FeedItem] = []
    received = 0
    params: dict[str, Any] = {"limit": PAGE_SIZE}
    started = time.monotonic()
    while True:
        body = provider("GET", STRIPE_TRANSACTIONS_URL, auth=(token, ""), params=params)
        page = body.get("data")
        if not isinstance(page, list):
            raise DomainError("ERR_PROVIDER", "The provider request could not be completed.", 502)
        received += len(page)
        for raw in page:
            item = _item(raw, currency, business.currency_precision, zone)
            if item:
                items.append(item)
        has_more = bool(body.get("has_more"))
        last = page[-1].get("id") if page and isinstance(page[-1], dict) else None
        if (
            not has_more
            or not last
            or received >= MAX_ROWS
            or time.monotonic() - started >= FETCH_BUDGET_SECONDS
        ):
            return Feed(items, received, received - len(items), has_more)
        params = {"limit": PAGE_SIZE, "starting_after": last}


def import_feed(
    db: Session,
    actor_id: UUID,
    business_id: UUID,
    account_id: UUID,
    source: str,
    feed: Feed,
) -> tuple[UUID | None, list[BankRow], int]:
    """Insert unseen transactions in the caller's transaction. Returns (import, rows, repeats)."""
    business = get_business(db, business_id, lock=True)  # serializes concurrent imports
    ops.account(db, business_id, account_id, {"asset", "liability"}, plain=True)
    unique = {item.external_id: item for item in feed.items}
    known = set(
        db.scalars(
            select(BankRow.external_id).where(
                BankRow.business_id == business_id,
                BankRow.account_id == account_id,
                BankRow.external_id.in_(list(unique)),
            )
        )
    )
    new = [item for key, item in unique.items() if key not in known]
    repeats = len(feed.items) - len(new)
    if not new:
        return None, [], repeats
    for item in new:
        ops.money(format(abs(item.amount), "f"), business)
    import_limit(db, business_id, {"rows": new, "errors": []})
    batch = BankImport(
        business_id=business_id,
        account_id=account_id,
        file_hash=hashlib.sha256(
            "\n".join([source, *sorted(item.external_id for item in new)]).encode()
        ).hexdigest(),
        mapping={"source": source, "mode": "provider_feed"},
        row_count=len(new),
    )
    db.add(batch)
    db.flush()
    rows = [
        BankRow(
            business_id=business_id,
            import_id=batch.id,
            account_id=account_id,
            position=position,
            accounting_date=item.accounting_date,
            description=item.description,
            amount=item.amount,
            raw={"provider": source, "external_id": item.external_id},
            external_id=item.external_id,
        )
        for position, item in enumerate(new, 1)
    ]
    db.add_all(rows)
    db.flush()
    record(db, actor_id, "bank.feed_imported", business_id, batch.id)
    return batch.id, rows, repeats
