"""Tier 2 Sprint 8: Real Shopify / WooCommerce / Daraz HMAC webhook connections
and idempotent order/refund/payout event log.
"""

from alembic import op
from sqlalchemy import text

revision = "0062"
down_revision = "0061"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    quote = conn.dialect.identifier_preparer.quote
    runtime_attr = op.get_context().config.attributes.get("runtime_role")
    runtime = quote(runtime_attr) if runtime_attr else "CURRENT_USER"
    owner = quote(conn.execute(text("SELECT current_user")).scalar_one())

    op.execute(
        text(
            f"""
            -- 1. Storefront HMAC webhook connections (Shopify, WooCommerce, Daraz)
            CREATE TABLE IF NOT EXISTS app.ecommerce_webhook_connections (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                business_id uuid NOT NULL REFERENCES app.businesses(id),
                provider varchar(24) NOT NULL
                    CHECK (provider IN ('shopify', 'woocommerce', 'daraz')),
                short_id varchar(16) NOT NULL,
                store_name varchar(160) NOT NULL,
                store_domain varchar(240) NOT NULL DEFAULT '',
                webhook_secret_encrypted text NOT NULL,
                default_customer_id uuid,
                default_ar_account_id uuid,
                default_revenue_account_id uuid,
                default_fee_account_id uuid,
                active boolean NOT NULL DEFAULT true,
                last_event_at timestamptz,
                created_by uuid NOT NULL REFERENCES app.users(id),
                created_at timestamptz NOT NULL DEFAULT now(),
                updated_at timestamptz NOT NULL DEFAULT now(),
                UNIQUE (business_id, provider, store_name),
                UNIQUE (provider, short_id)
            );
            CREATE INDEX IF NOT EXISTS ix_ecom_webhook_conn_biz
                ON app.ecommerce_webhook_connections (business_id, provider, active);

            ALTER TABLE app.ecommerce_webhook_connections ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.ecommerce_webhook_connections FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS tenant ON app.ecommerce_webhook_connections;
            CREATE POLICY tenant ON app.ecommerce_webhook_connections
                USING (business_id = app.scope() AND app.has_access(business_id))
                WITH CHECK (business_id = app.scope() AND app.has_access(business_id));
            GRANT SELECT, INSERT, UPDATE ON app.ecommerce_webhook_connections TO {runtime};

            -- 2. Idempotent e-commerce order / refund / payout webhook event log
            CREATE TABLE IF NOT EXISTS app.ecommerce_webhook_events (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                business_id uuid NOT NULL REFERENCES app.businesses(id),
                connection_id uuid NOT NULL REFERENCES app.ecommerce_webhook_connections(id),
                provider varchar(24) NOT NULL
                    CHECK (provider IN ('shopify', 'woocommerce', 'daraz')),
                external_event_id varchar(160) NOT NULL,
                topic varchar(64) NOT NULL,
                order_number varchar(120) NOT NULL DEFAULT '',
                gross_amount numeric(24,6) NOT NULL DEFAULT 0,
                fee_amount numeric(24,6) NOT NULL DEFAULT 0,
                net_amount numeric(24,6) NOT NULL DEFAULT 0,
                currency varchar(3) NOT NULL DEFAULT 'USD',
                status varchar(24) NOT NULL DEFAULT 'draft_created',
                source_draft_id uuid,
                payload_json jsonb NOT NULL DEFAULT '{{}}'::jsonb,
                received_at timestamptz NOT NULL DEFAULT now(),
                UNIQUE (business_id, provider, external_event_id)
            );
            CREATE INDEX IF NOT EXISTS ix_ecom_webhook_events_biz
                ON app.ecommerce_webhook_events (business_id, received_at DESC);

            ALTER TABLE app.ecommerce_webhook_events ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.ecommerce_webhook_events FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS tenant ON app.ecommerce_webhook_events;
            CREATE POLICY tenant ON app.ecommerce_webhook_events
                USING (business_id = app.scope() AND app.has_access(business_id))
                WITH CHECK (business_id = app.scope() AND app.has_access(business_id));
            GRANT SELECT, INSERT, UPDATE ON app.ecommerce_webhook_events TO {runtime};

            -- 3. Narrow SECURITY DEFINER resolver for inbound Shopify/WooCommerce/Daraz webhooks
            CREATE OR REPLACE FUNCTION app.resolve_ecommerce_webhook_target(
                p_provider text,
                p_short_id text
            )
            RETURNS TABLE(
                business_id uuid,
                connection_id uuid,
                actor_id uuid,
                webhook_secret_encrypted text
            )
            LANGUAGE sql
            SECURITY DEFINER
            SET search_path = pg_catalog, app
            AS $$
                SELECT c.business_id,
                       c.id AS connection_id,
                       COALESCE(
                           (
                               SELECT m.user_id
                               FROM app.memberships m
                               JOIN app.users u ON u.id = m.user_id AND NOT u.suspended
                               WHERE m.business_id = c.business_id
                                 AND m.active = true
                                 AND m.role IN ('owner', 'accountant', 'bookkeeper')
                               ORDER BY CASE WHEN m.user_id = c.created_by THEN 0 ELSE 1 END,
                                        CASE WHEN m.role = 'owner' THEN 0 ELSE 1 END
                               LIMIT 1
                           ),
                           c.created_by
                       ) AS actor_id,
                       c.webhook_secret_encrypted
                FROM app.ecommerce_webhook_connections c
                WHERE c.provider = p_provider
                  AND c.short_id = p_short_id
                  AND c.active = true
                LIMIT 1;
            $$;
            ALTER FUNCTION app.resolve_ecommerce_webhook_target(text, text) OWNER TO {owner};
            REVOKE ALL ON FUNCTION app.resolve_ecommerce_webhook_target(text, text) FROM PUBLIC;
            GRANT EXECUTE ON FUNCTION app.resolve_ecommerce_webhook_target(text, text)
                TO {runtime};
            """
        )
    )


def downgrade() -> None:
    op.execute(
        text(
            """
            DROP FUNCTION IF EXISTS app.resolve_ecommerce_webhook_target(text, text);
            DROP TABLE IF EXISTS app.ecommerce_webhook_events;
            DROP TABLE IF EXISTS app.ecommerce_webhook_connections;
            """
        )
    )
