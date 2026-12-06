"""Allow owners with explicit posting rights (can_post=true) to manage accounting periods.

Preserves Phase 2 default governance: a newly created owner starts with can_post=false and
continues to receive 403 until posting is explicitly enabled in Settings -> Team.
"""

from alembic import op
from sqlalchemy import text

revision = "0063"
down_revision = "0062"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        text(
            """
            DROP POLICY IF EXISTS period_insert_role ON app.periods;
            CREATE POLICY period_insert_role ON app.periods AS RESTRICTIVE FOR INSERT
            WITH CHECK (
                app.has_role(business_id, ARRAY['owner', 'accountant'])
                AND app.can_post(business_id)
            );

            DROP POLICY IF EXISTS period_update_role ON app.periods;
            CREATE POLICY period_update_role ON app.periods AS RESTRICTIVE FOR UPDATE
            USING (
                app.has_role(business_id, ARRAY['owner', 'accountant'])
                AND app.can_post(business_id)
            )
            WITH CHECK (
                app.has_role(business_id, ARRAY['owner', 'accountant'])
                AND app.can_post(business_id)
            );
            """
        )
    )


def downgrade() -> None:
    op.execute(
        text(
            """
            DROP POLICY IF EXISTS period_insert_role ON app.periods;
            CREATE POLICY period_insert_role ON app.periods AS RESTRICTIVE FOR INSERT
            WITH CHECK (app.has_role(business_id, ARRAY['accountant']));

            DROP POLICY IF EXISTS period_update_role ON app.periods;
            CREATE POLICY period_update_role ON app.periods AS RESTRICTIVE FOR UPDATE
            USING (app.has_role(business_id, ARRAY['accountant']))
            WITH CHECK (app.has_role(business_id, ARRAY['accountant']));
            """
        )
    )
