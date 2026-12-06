"""Add narrow migration-owner SELECT policies for Tier 2 SECURITY DEFINER resolvers.

Under FORCE ROW LEVEL SECURITY with a least-privilege NOBYPASSRLS migration role,
unauthenticated public checkout previews (/pay/:token) and inbound webhook resolvers
(Stripe/Safepay/PayFast, Meta WhatsApp, Shopify/WooCommerce/Daraz) need explicit
owner-only SELECT policies on the tables their SECURITY DEFINER functions join.
"""

from alembic import op
from sqlalchemy import text

revision = "0064"
down_revision = "0063"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    quote = conn.dialect.identifier_preparer.quote
    owner = quote(conn.execute(text("SELECT current_user")).scalar_one())

    op.execute(
        text(
            f"""
            -- 1. Payment-link public preview & webhook reference lookup
            DROP POLICY IF EXISTS invoice_payment_links_definer_select ON app.invoice_payment_links;
            CREATE POLICY invoice_payment_links_definer_select ON app.invoice_payment_links
                FOR SELECT TO {owner} USING (true);

            DROP POLICY IF EXISTS businesses_payment_link_definer_select ON app.businesses;
            CREATE POLICY businesses_payment_link_definer_select ON app.businesses
                FOR SELECT TO {owner}
                USING (
                    EXISTS (
                        SELECT 1 FROM app.invoice_payment_links l
                        WHERE l.business_id = app.businesses.id
                    )
                );

            DROP POLICY IF EXISTS trade_documents_payment_link_definer_select
                ON app.trade_documents;
            CREATE POLICY trade_documents_payment_link_definer_select ON app.trade_documents
                FOR SELECT TO {owner}
                USING (
                    EXISTS (
                        SELECT 1 FROM app.invoice_payment_links l
                        WHERE l.business_id = app.trade_documents.business_id
                          AND l.document_id = app.trade_documents.id
                    )
                );

            -- 2. Inbound Meta WhatsApp & e-commerce webhook resolvers
            DROP POLICY IF EXISTS whatsapp_bindings_definer_select ON app.whatsapp_bindings;
            CREATE POLICY whatsapp_bindings_definer_select ON app.whatsapp_bindings
                FOR SELECT TO {owner} USING (true);

            DROP POLICY IF EXISTS ecommerce_webhook_connections_definer_select
                ON app.ecommerce_webhook_connections;
            CREATE POLICY ecommerce_webhook_connections_definer_select
                ON app.ecommerce_webhook_connections
                FOR SELECT TO {owner} USING (true);

            -- 3. Active workspace member suspension check inside SECURITY DEFINER webhook resolvers
            DROP POLICY IF EXISTS users_webhook_actor_definer_select ON app.users;
            CREATE POLICY users_webhook_actor_definer_select ON app.users
                FOR SELECT TO {owner}
                USING (
                    EXISTS (
                        SELECT 1 FROM app.memberships m
                        WHERE m.user_id = app.users.id
                          AND m.active = true
                    )
                );
            """
        )
    )


def downgrade() -> None:
    op.execute(
        text(
            """
            DROP POLICY IF EXISTS users_webhook_actor_definer_select ON app.users;
            DROP POLICY IF EXISTS ecommerce_webhook_connections_definer_select
                ON app.ecommerce_webhook_connections;
            DROP POLICY IF EXISTS whatsapp_bindings_definer_select ON app.whatsapp_bindings;
            DROP POLICY IF EXISTS trade_documents_payment_link_definer_select
                ON app.trade_documents;
            DROP POLICY IF EXISTS businesses_payment_link_definer_select ON app.businesses;
            DROP POLICY IF EXISTS invoice_payment_links_definer_select ON app.invoice_payment_links;
            """
        )
    )
