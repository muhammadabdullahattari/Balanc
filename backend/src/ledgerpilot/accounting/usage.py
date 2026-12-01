"""Which accounts are already used by records, so their definition must stay fixed.

An account is in use once any stored record points at it: a journal line, an invoice or
bill line, a payment, a bank import or rule, a loan, a schedule and so on. Unused
accounts may still be corrected freely.
"""

from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

# References that do not mean the account is used: derived totals and suggestions.
_NOT_USES = {
    ("balance_summaries", "account_id"),
    ("merchant_profiles", "suggested_account_id"),
}

_references: list[tuple[str, str]] | None = None


def _referencing_columns(db: Session) -> list[tuple[str, str]]:
    """Every (table, column) in the app schema with a foreign key to an account."""
    global _references
    if _references is None:
        rows = db.execute(
            text(
                """
                SELECT DISTINCT cl.relname, a.attname
                FROM pg_constraint c
                JOIN pg_class cl ON cl.oid = c.conrelid
                JOIN pg_namespace n ON n.oid = cl.relnamespace
                JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)
                WHERE c.contype = 'f'
                  AND c.confrelid = 'app.accounts'::regclass
                  AND n.nspname = 'app'
                  AND a.attname <> 'business_id'
                ORDER BY 1, 2
                """
            )
        ).all()
        _references = [(str(t), str(c)) for t, c in rows if (t, c) not in _NOT_USES]
    return _references


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def used_accounts(db: Session, business_id: UUID, account_ids: Iterable[UUID]) -> set[UUID]:
    """The subset of ``account_ids`` that some record of this business refers to."""
    ids = [str(i) for i in account_ids]
    if not ids:
        return set()
    parts = [
        f"SELECT {_quoted(column)} AS id FROM app.{_quoted(table)} "
        f"WHERE {_quoted(column)} = ANY (CAST(:ids AS uuid[]))"
        for table, column in _referencing_columns(db)
    ]
    # Invoice and bill lines keep their income, expense and tax accounts inside the lines.
    parts.append(
        """
        SELECT CAST(line ->> key AS uuid) AS id
        FROM app.trade_documents d,
             jsonb_array_elements(d.lines) AS line,
             unnest(ARRAY['account_id', 'tax_account_id']) AS key
        WHERE d.business_id = :business_id
          AND line ->> key = ANY (CAST(:ids AS text[]))
        """
    )
    found: list[object] = list(
        db.execute(
            text("SELECT DISTINCT id FROM (" + " UNION ALL ".join(parts) + ") AS used"),
            {"ids": ids, "business_id": business_id},
        ).scalars()
    )
    return {UUID(str(i)) for i in found if i is not None}


def in_use(db: Session, business_id: UUID, account_id: UUID) -> bool:
    return account_id in used_accounts(db, business_id, [account_id])
