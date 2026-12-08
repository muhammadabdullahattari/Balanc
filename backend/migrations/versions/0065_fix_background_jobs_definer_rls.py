"""Add narrow migration-owner policy on app.background_jobs for SECURITY DEFINER worker functions.

Under FORCE ROW LEVEL SECURITY with a least-privilege NOBYPASSRLS migration role,
multi-tenant worker functions (`app.claim_background_job`, `app.finish_background_job`,
`app.finish_background_job_scrub`, `app.fail_background_job`, `app.background_job_queue_metrics`)
run as the migration owner without an active `app.business_id` scope. Without an explicit
owner-only policy, tenant-scoped background jobs (such as `workspace_email`) are invisible to
`balanc-worker`.
"""

from alembic import op
from sqlalchemy import text

revision = "0065"
down_revision = "0064"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    quote = conn.dialect.identifier_preparer.quote
    owner = quote(conn.execute(text("SELECT current_user")).scalar_one())

    op.execute(
        text(
            f"""
            DROP POLICY IF EXISTS background_jobs_definer ON app.background_jobs;
            CREATE POLICY background_jobs_definer ON app.background_jobs
                FOR ALL TO {owner} USING (true) WITH CHECK (true);
            """
        )
    )


def downgrade() -> None:
    op.execute(text("DROP POLICY IF EXISTS background_jobs_definer ON app.background_jobs;"))
