"""Repeated reviewed corrections suggest a draft rule, never activate it."""

from collections import defaultdict
from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from ledgerpilot.accounting.models import Account, Journal
from ledgerpilot.banking.models import BankCorrection, BankRow
from ledgerpilot.documents.duplicates import normalize


def correction_rules(db: Session, bid: UUID) -> dict[str, Any]:
    rows = db.execute(
        select(BankCorrection, BankRow.description)
        .join(
            BankRow,
            (BankRow.business_id == BankCorrection.business_id)
            & (BankRow.id == BankCorrection.row_id),
        )
        .join(
            Journal,
            (Journal.business_id == BankCorrection.business_id)
            & (Journal.id == BankCorrection.journal_id),
        )
        .where(BankCorrection.business_id == bid)
        .order_by(Journal.posted_at.desc(), BankCorrection.id.desc())
        .limit(10001)
    )
    groups: dict[tuple[str, str], list[str]] = defaultdict(list)
    active = {
        str(a)
        for a in db.scalars(
            select(Account.id).where(
                Account.business_id == bid,
                Account.active.is_(True),
                Account.control.is_(None),
                Account.kind.in_(["income", "expense"]),
            )
        )
    }
    descriptions: dict[str, str] = {}
    seen: set[UUID] = set()
    for correction, description in rows:
        if correction.row_id in seen:
            continue
        seen.add(correction.row_id)
        normalized = normalize(description)
        if len(correction.splits) != 1 or len(normalized) < 2:
            continue
        key = (normalized, correction.splits[0]["account_id"])
        if key[1] not in active:
            continue
        descriptions.setdefault(normalized, description[:120])
        groups[key].append(str(correction.id))
    dismissed_pairs: set[tuple[str, str]] = set()
    try:
        dismissed_rows = db.execute(
            text(
                """
                SELECT descriptor, account_id::text AS account_id
                FROM app.dismissed_rule_suggestions
                WHERE business_id = :bid
                """
            ),
            {"bid": bid},
        ).mappings()
        dismissed_pairs = {(str(r["descriptor"]), str(r["account_id"])) for r in dismissed_rows}
    except Exception:
        dismissed_pairs = set()

    return {
        "items": [
            {
                "descriptor": merchant,
                "suggested_contains": descriptions[merchant],
                "account_id": account,
                "correction_ids": ids,
                "sample_count": len(ids),
                "requires_preview_and_approval": True,
                "active": False,
            }
            for (merchant, account), ids in sorted(groups.items())
            if len(ids) >= 2 and (merchant, account) not in dismissed_pairs
        ],
        "minimum_distinct_transactions": 2,
        "automatic_activation": False,
    }


def review_auto_learn_suggestions(db: Session, bid: UUID) -> dict[str, Any]:
    """Suggest 1-click rules after a user approves/reclassifies the same merchant >= 2 times."""
    from ledgerpilot.banking.models import BankRule

    existing_rules = {
        normalize(r.contains)
        for r in db.scalars(select(BankRule).where(BankRule.business_id == bid))
        if r.contains
    }
    accounts_by_name: dict[str, tuple[UUID, str]] = {}
    for acc in db.scalars(
        select(Account).where(
            Account.business_id == bid,
            Account.active.is_(True),
            Account.control.is_(None),
            Account.kind.in_(["income", "expense"]),
        )
    ):
        accounts_by_name[acc.name.strip().lower()] = (acc.id, acc.name)

    try:
        rows = (
            db.execute(
                text(
                    """
                    SELECT rd.category, br.description, rd.bank_row_id
                    FROM app.review_decisions rd
                    JOIN app.bank_rows br
                      ON br.business_id = rd.business_id AND br.id = rd.bank_row_id
                    WHERE rd.business_id = :bid
                      AND rd.action IN ('approve', 'reclassify')
                      AND rd.category IS NOT NULL
                      AND length(trim(rd.category)) > 0
                    ORDER BY rd.decided_at DESC
                    LIMIT 500
                    """
                ),
                {"bid": bid},
            )
            .mappings()
            .all()
        )
    except Exception:
        rows = []

    counts: dict[tuple[str, str], list[str]] = defaultdict(list)
    sample_label: dict[str, str] = {}
    for r in rows:
        desc = str(r["description"] or "").strip()
        cat = str(r["category"] or "").strip()
        norm = normalize(desc)
        if len(norm) < 2 or norm in existing_rules:
            continue
        sample_label.setdefault(norm, desc[:80])
        counts[(norm, cat)].append(str(r["bank_row_id"]))

    suggestions: list[dict[str, Any]] = []
    for (norm, cat), row_ids in sorted(counts.items(), key=lambda kv: -len(kv[1])):
        if len(row_ids) < 2:
            continue
        matched_acc = accounts_by_name.get(cat.lower())
        if matched_acc is None:
            for acc_lower, pair in accounts_by_name.items():
                if cat.lower() in acc_lower or acc_lower in cat.lower():
                    matched_acc = pair
                    break
        suggestions.append(
            {
                "descriptor": norm,
                "suggested_contains": sample_label[norm],
                "category": cat,
                "account_id": str(matched_acc[0]) if matched_acc else None,
                "account_name": matched_acc[1] if matched_acc else cat,
                "sample_count": len(row_ids),
                "prompt": f"Always categorize '{sample_label[norm]}' as {cat}",
            }
        )
    return {
        "items": suggestions[:20],
        "minimum_distinct_transactions": 2,
    }
