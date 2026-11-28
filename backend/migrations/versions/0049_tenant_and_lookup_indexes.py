"""Index the tenant filter and parent lookups that had only a primary key.

Every query on these tables filters by business_id (row-level security adds the same
predicate), and none had an index starting with it, so each read scanned the whole
table across all businesses. The parent lookups are the ones the code filters on:
purchase order matches by order, unsent payments by beneficiary, refunds by their
original payment, evidence notes by evidence.

The tables are small today, so a plain CREATE INDEX inside the migration's
transaction is used. On a large live table, build the index CONCURRENTLY by hand
first; IF NOT EXISTS then makes this migration a no-op for it.
"""

from alembic import op

revision = "0049"
down_revision = "0048"
branch_labels = None
depends_on = None

# (index name, table, columns, optional partial-index predicate)
INDEXES = (
    ("bank_rules_business_idx", "bank_rules", "business_id", None),
    ("public_api_keys_business_idx", "public_api_keys", "business_id", None),
    ("webhook_endpoints_business_idx", "webhook_endpoints", "business_id", None),
    ("webhook_deliveries_business_idx", "webhook_deliveries", "business_id", None),
    ("amortization_schedules_business_idx", "amortization_schedules", "business_id", None),
    ("connector_accounts_business_idx", "connector_accounts", "business_id", None),
    ("connector_sync_runs_business_idx", "connector_sync_runs", "business_id", None),
    ("landed_cost_allocations_business_idx", "landed_cost_allocations", "business_id", None),
    ("ai_ocr_cost_benchmarks_business_idx", "ai_ocr_cost_benchmarks", "business_id", None),
    (
        "accounting_expansion_workflows_business_idx",
        "accounting_expansion_workflows",
        "business_id",
        None,
    ),
    ("consents_business_user_idx", "consents", "business_id, user_id", None),
    ("evidence_notes_evidence_idx", "evidence_notes", "business_id, evidence_id", None),
    (
        "purchase_order_matches_order_idx",
        "purchase_order_matches",
        "business_id, purchase_order_id",
        None,
    ),
    (
        "supplier_payment_executions_beneficiary_idx",
        "supplier_payment_executions",
        "business_id, beneficiary_id",
        None,
    ),
    (
        "payments_original_payment_idx",
        "payments",
        "business_id, original_payment_id",
        "original_payment_id IS NOT NULL",
    ),
)


def upgrade() -> None:
    for name, table, columns, predicate in INDEXES:
        where = f" WHERE {predicate}" if predicate else ""
        op.execute(f"CREATE INDEX IF NOT EXISTS {name} ON app.{table} ({columns}){where}")


def downgrade() -> None:
    for name, *_ in INDEXES:
        op.execute(f"DROP INDEX IF EXISTS app.{name}")
