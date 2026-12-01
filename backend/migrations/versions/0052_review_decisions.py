"""Remember quick-review decisions so the review queue keeps its place.

One row per reviewed bank transaction: approved and re-categorized ones leave the
queue, skipped ones return at its end. Nothing here posts to the ledger.
"""

from alembic import op

revision = "0052"
down_revision = "0051"
branch_labels = None
depends_on = None


def upgrade() -> None:
    runtime_name = op.get_context().config.attributes.get("runtime_role")
    role = (
        op.get_bind().dialect.identifier_preparer.quote(runtime_name)
        if runtime_name
        else "CURRENT_USER"
    )
    op.execute(f"""
        CREATE TABLE IF NOT EXISTS app.review_decisions (
          business_id uuid NOT NULL REFERENCES app.businesses(id),
          bank_row_id uuid NOT NULL,
          action text NOT NULL CHECK (action IN ('approve', 'reclassify', 'skip')),
          category text,
          note text NOT NULL DEFAULT '',
          decided_by uuid NOT NULL REFERENCES app.users(id),
          decided_at timestamptz NOT NULL DEFAULT now(),
          PRIMARY KEY (business_id, bank_row_id),
          FOREIGN KEY (business_id, bank_row_id)
            REFERENCES app.bank_rows(business_id, id) ON DELETE CASCADE
        );
        ALTER TABLE app.review_decisions ENABLE ROW LEVEL SECURITY;
        ALTER TABLE app.review_decisions FORCE ROW LEVEL SECURITY;
        DROP POLICY IF EXISTS tenant ON app.review_decisions;
        CREATE POLICY tenant ON app.review_decisions
          USING (business_id = app.scope() AND app.has_access(business_id))
          WITH CHECK (business_id = app.scope() AND app.has_access(business_id));
        GRANT SELECT, INSERT, UPDATE, DELETE ON app.review_decisions TO {role};
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS app.review_decisions")
