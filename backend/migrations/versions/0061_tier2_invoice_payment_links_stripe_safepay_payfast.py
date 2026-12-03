"""Tier 2 Sprint 7: Unified Invoice Payment Links (Stripe USD/AED/GBP/EUR
+ Pakistan Safepay & PayFast Raast P2M / JazzCash / Easypaisa).
"""

from alembic import op
from sqlalchemy import text

revision = "0061"
down_revision = "0060"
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
            -- 1. Invoice Payment Links across Stripe, Safepay PK, and PayFast PK
            CREATE TABLE IF NOT EXISTS app.invoice_payment_links (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                business_id uuid NOT NULL REFERENCES app.businesses(id),
                document_id uuid NOT NULL,
                provider varchar(24) NOT NULL
                    CHECK (provider IN ('stripe', 'safepay', 'payfast')),
                mode varchar(16) NOT NULL DEFAULT 'sandbox'
                    CHECK (mode IN ('sandbox', 'live')),
                currency varchar(3) NOT NULL,
                amount numeric(24,6) NOT NULL CHECK (amount > 0),
                deposit_bank_account_id uuid NOT NULL,
                fee_account_id uuid,
                provider_reference varchar(160) NOT NULL,
                checkout_url text NOT NULL,
                public_token varchar(64) NOT NULL UNIQUE,
                status varchar(24) NOT NULL DEFAULT 'active'
                    CHECK (status IN ('active', 'paid', 'expired', 'cancelled')),
                payment_id uuid,
                paid_amount numeric(24,6),
                gateway_fee numeric(24,6) NOT NULL DEFAULT 0 CHECK (gateway_fee >= 0),
                expires_at timestamptz,
                paid_at timestamptz,
                metadata_json jsonb NOT NULL DEFAULT '{{}}'::jsonb,
                created_by uuid NOT NULL REFERENCES app.users(id),
                created_at timestamptz NOT NULL DEFAULT now(),
                updated_at timestamptz NOT NULL DEFAULT now(),
                UNIQUE (provider, provider_reference)
            );
            CREATE INDEX IF NOT EXISTS ix_invoice_payment_links_biz_doc
                ON app.invoice_payment_links (business_id, document_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS ix_invoice_payment_links_status
                ON app.invoice_payment_links (business_id, status, created_at DESC);

            ALTER TABLE app.invoice_payment_links ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.invoice_payment_links FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS tenant ON app.invoice_payment_links;
            CREATE POLICY tenant ON app.invoice_payment_links
                USING (business_id = app.scope() AND app.has_access(business_id))
                WITH CHECK (business_id = app.scope() AND app.has_access(business_id));
            GRANT SELECT, INSERT, UPDATE ON app.invoice_payment_links TO {runtime};

            -- 2. Idempotent settlement webhook event ledger
            CREATE TABLE IF NOT EXISTS app.payment_link_events (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                business_id uuid NOT NULL REFERENCES app.businesses(id),
                payment_link_id uuid NOT NULL REFERENCES app.invoice_payment_links(id),
                provider varchar(24) NOT NULL
                    CHECK (provider IN ('stripe', 'safepay', 'payfast')),
                provider_event_id varchar(160) NOT NULL,
                event_type varchar(64) NOT NULL,
                amount numeric(24,6) NOT NULL DEFAULT 0,
                currency varchar(3) NOT NULL DEFAULT 'USD',
                status varchar(24) NOT NULL DEFAULT 'processed',
                payload_json jsonb NOT NULL DEFAULT '{{}}'::jsonb,
                created_at timestamptz NOT NULL DEFAULT now(),
                UNIQUE (provider, provider_event_id)
            );
            CREATE INDEX IF NOT EXISTS ix_payment_link_events_link
                ON app.payment_link_events (business_id, payment_link_id, created_at DESC);

            ALTER TABLE app.payment_link_events ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.payment_link_events FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS tenant ON app.payment_link_events;
            CREATE POLICY tenant ON app.payment_link_events
                USING (business_id = app.scope() AND app.has_access(business_id))
                WITH CHECK (business_id = app.scope() AND app.has_access(business_id));
            GRANT SELECT, INSERT, UPDATE ON app.payment_link_events TO {runtime};

            -- 3. SECURITY DEFINER webhook lookup by provider + reference
            CREATE OR REPLACE FUNCTION app.resolve_payment_link_by_reference(
                p_provider text,
                p_reference text
            )
            RETURNS TABLE(business_id uuid, link_id uuid, actor_id uuid)
            LANGUAGE sql
            SECURITY DEFINER
            SET search_path = pg_catalog, app
            AS $$
                SELECT l.business_id,
                       l.id AS link_id,
                       COALESCE(
                           (
                               SELECT m.user_id
                               FROM app.memberships m
                               JOIN app.users u ON u.id = m.user_id AND NOT u.suspended
                               WHERE m.business_id = l.business_id
                                 AND m.active = true
                                 AND m.role IN ('owner', 'accountant')
                               ORDER BY CASE WHEN m.user_id = l.created_by THEN 0 ELSE 1 END,
                                        CASE WHEN m.role = 'owner' THEN 0 ELSE 1 END
                               LIMIT 1
                           ),
                           l.created_by
                       ) AS actor_id
                FROM app.invoice_payment_links l
                WHERE l.provider = p_provider
                  AND l.provider_reference = p_reference
                LIMIT 1;
            $$;
            ALTER FUNCTION app.resolve_payment_link_by_reference(text, text) OWNER TO {owner};
            REVOKE ALL ON FUNCTION app.resolve_payment_link_by_reference(text, text) FROM PUBLIC;
            GRANT EXECUTE ON FUNCTION app.resolve_payment_link_by_reference(text, text)
                TO {runtime};

            -- 4. SECURITY DEFINER safe public read for customer-facing hosted checkout preview
            CREATE OR REPLACE FUNCTION app.resolve_public_payment_link(p_token text)
            RETURNS TABLE(
                link_id uuid,
                business_name text,
                invoice_number text,
                provider text,
                mode text,
                currency text,
                amount numeric(24,6),
                status text,
                checkout_url text,
                expires_at timestamptz,
                paid_at timestamptz
            )
            LANGUAGE sql
            SECURITY DEFINER
            SET search_path = pg_catalog, app
            AS $$
                SELECT l.id AS link_id,
                       b.name::text AS business_name,
                       d.number::text AS invoice_number,
                       l.provider::text,
                       l.mode::text,
                       l.currency::text,
                       l.amount,
                       l.status::text,
                       l.checkout_url,
                       l.expires_at,
                       l.paid_at
                FROM app.invoice_payment_links l
                JOIN app.businesses b ON b.id = l.business_id
                JOIN app.trade_documents d
                  ON d.business_id = l.business_id AND d.id = l.document_id
                WHERE l.public_token = p_token
                LIMIT 1;
            $$;
            ALTER FUNCTION app.resolve_public_payment_link(text) OWNER TO {owner};
            REVOKE ALL ON FUNCTION app.resolve_public_payment_link(text) FROM PUBLIC;
            GRANT EXECUTE ON FUNCTION app.resolve_public_payment_link(text) TO {runtime};
            """
        )
    )


def downgrade() -> None:
    op.execute(
        text(
            """
            DROP FUNCTION IF EXISTS app.resolve_public_payment_link(text);
            DROP FUNCTION IF EXISTS app.resolve_payment_link_by_reference(text, text);
            DROP TABLE IF EXISTS app.payment_link_events;
            DROP TABLE IF EXISTS app.invoice_payment_links;
            """
        )
    )
