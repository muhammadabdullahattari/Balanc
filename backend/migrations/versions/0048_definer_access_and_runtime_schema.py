"""Let privileged lookups work under a restricted owner, and adopt the runtime schema.

Two changes:

1. Tables with forced row-level security hide their rows from the schema owner as
   well. The lookups that must run before a business is chosen (developer API key,
   inbound email address, background job claim) are SECURITY DEFINER functions owned
   by the migration role, so they returned nothing once the deployment stopped using
   a superuser. Narrow owner-only policies restore exactly those reads, following the
   pattern already used for the Stripe webhook functions. The policies apply to the
   owner role only, so the runtime role still reaches these rows only through the
   functions. Replaying a job now requires access to its business, unless the
   caller is connected directly as the owner (an operator).

2. The remaining tables were created at API start by ai/schema_sync.py. Applying the
   same definitions here lets that startup step be removed, so every schema change
   goes through a migration.
"""

from alembic import op
from sqlalchemy import text

revision = "0048"
down_revision = "0047"
branch_labels = None
depends_on = None

# (table, policy, command). The lookups only read; the job functions also update.
OWNER_POLICIES = (
    # app.lookup_public_api_key: find the business behind a presented token.
    ("public_api_keys", "public_api_key_definer", "SELECT"),
    # app.resolve_inbound_email_business: find the business behind an inbox address.
    ("businesses", "inbound_email_definer", "SELECT"),
    # app.claim_background_job and friends: a worker has no business selected.
    # Each of those functions is bounded by queue and lease token.
    ("background_jobs", "background_job_definer", "ALL"),
)

REPLAY = """
CREATE OR REPLACE FUNCTION app.replay_background_job(p_id uuid)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    updated_rows integer;
BEGIN
    UPDATE app.background_jobs
    SET state = 'queued',
        attempts = 0,
        available_at = now(),
        lease_token = NULL,
        lease_until = NULL,
        started_at = NULL,
        finished_at = NULL,
        error_detail = NULL,
        updated_at = now()
    WHERE id = p_id AND state IN ('failed', 'dead_letter')
      AND (%s);
    GET DIAGNOSTICS updated_rows = ROW_COUNT;
    RETURN updated_rows > 0;
END;
$$;
"""
REPLAY_CHECKED = (
    "session_user = current_user OR (business_id = app.scope() AND app.has_access(business_id))"
)


def upgrade() -> None:
    conn = op.get_bind()
    quote = conn.dialect.identifier_preparer.quote
    owner = quote(conn.execute(text("SELECT current_user")).scalar_one())
    for table, policy, command in OWNER_POLICIES:
        check = "" if command == "SELECT" else " WITH CHECK (true)"
        op.execute(
            text(
                f"""
                DO $$
                BEGIN
                  IF NOT EXISTS (
                    SELECT 1 FROM pg_policies
                    WHERE schemaname = 'app' AND tablename = '{table}'
                      AND policyname = '{policy}'
                  ) THEN
                    EXECUTE 'CREATE POLICY {policy} ON app.{table} FOR {command} '
                      'TO {owner} USING (true){check}';
                  END IF;
                END $$;
                """
            )
        )

    op.execute(REPLAY % REPLAY_CHECKED)

    # Adopt the definitions that used to be applied while the API was starting.
    from ledgerpilot.ai.schema_sync import ensure_extended_schema

    ensure_extended_schema(conn)


def downgrade() -> None:
    op.execute(REPLAY % "true")
    for table, policy, _ in OWNER_POLICIES:
        op.execute(f"DROP POLICY IF EXISTS {policy} ON app.{table}")
