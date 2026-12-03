"""Tier 2 Sprint 6: 2-Way WhatsApp bookkeeping bindings, message inbox,
weekly digest scheduler support, and SECURITY DEFINER webhook resolvers.
"""

from alembic import op
from sqlalchemy import text

revision = "0060"
down_revision = "0059"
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
            -- 1. Expand app.scheduled_jobs job_kind check constraint for WhatsApp weekly digest
            DO $$
            DECLARE
                c_name text;
            BEGIN
                SELECT conname INTO c_name
                FROM pg_constraint
                WHERE conrelid = 'app.scheduled_jobs'::regclass
                  AND contype = 'c'
                  AND pg_get_constraintdef(oid) ILIKE '%job_kind%';
                IF c_name IS NOT NULL THEN
                    EXECUTE format('ALTER TABLE app.scheduled_jobs DROP CONSTRAINT %I', c_name);
                END IF;
            END $$;

            ALTER TABLE app.scheduled_jobs
              ADD CONSTRAINT scheduled_jobs_job_kind_check CHECK (
                job_kind IN (
                  'amortization_monthly',
                  'accrual_month_end_scan',
                  'accrual_day1_reversal',
                  'flux_day1_analysis',
                  'document_chase_24h',
                  'cash_flow_early_warning',
                  'recurring_invoices',
                  'tax_filing_reminders',
                  'scheduled_reports',
                  'fx_rate_refresh',
                  'whatsapp_weekly_digest'
                )
              );

            -- 2. Verified WhatsApp phone bindings per workspace & user
            CREATE TABLE IF NOT EXISTS app.whatsapp_bindings (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                business_id uuid NOT NULL REFERENCES app.businesses(id),
                user_id uuid NOT NULL REFERENCES app.users(id),
                phone_e164 varchar(32) NOT NULL,
                phone_number_id varchar(64) NOT NULL DEFAULT '',
                display_name varchar(120) NOT NULL DEFAULT '',
                locale varchar(16) NOT NULL DEFAULT 'en'
                    CHECK (locale IN ('en', 'ur', 'ur-Latn')),
                weekly_digest_enabled boolean NOT NULL DEFAULT true,
                digest_day_of_week integer NOT NULL DEFAULT 1
                    CHECK (digest_day_of_week BETWEEN 0 AND 6),
                active boolean NOT NULL DEFAULT true,
                last_inbound_at timestamptz,
                created_at timestamptz NOT NULL DEFAULT now(),
                updated_at timestamptz NOT NULL DEFAULT now(),
                UNIQUE (business_id, phone_e164)
            );
            CREATE INDEX IF NOT EXISTS ix_whatsapp_bindings_phone
                ON app.whatsapp_bindings (phone_e164, active);

            ALTER TABLE app.whatsapp_bindings ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.whatsapp_bindings FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS tenant ON app.whatsapp_bindings;
            CREATE POLICY tenant ON app.whatsapp_bindings
                USING (business_id = app.scope() AND app.has_access(business_id))
                WITH CHECK (business_id = app.scope() AND app.has_access(business_id));
            GRANT SELECT, INSERT, UPDATE ON app.whatsapp_bindings TO {runtime};

            -- 3. 2-Way WhatsApp message & action audit log (idempotent on provider_message_id)
            CREATE TABLE IF NOT EXISTS app.whatsapp_messages (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                business_id uuid NOT NULL REFERENCES app.businesses(id),
                provider_message_id varchar(160) NOT NULL,
                direction varchar(16) NOT NULL CHECK (direction IN ('inbound', 'outbound')),
                from_phone varchar(32) NOT NULL DEFAULT '',
                to_phone varchar(32) NOT NULL DEFAULT '',
                message_type varchar(24) NOT NULL DEFAULT 'text',
                body_text text NOT NULL DEFAULT '',
                media_id varchar(160) NOT NULL DEFAULT '',
                intent varchar(48) NOT NULL DEFAULT 'general',
                linked_entity_type varchar(48),
                linked_entity_id uuid,
                status varchar(32) NOT NULL DEFAULT 'received',
                reply_text text NOT NULL DEFAULT '',
                metadata_json jsonb NOT NULL DEFAULT '{{}}'::jsonb,
                created_at timestamptz NOT NULL DEFAULT now(),
                UNIQUE (business_id, provider_message_id)
            );
            CREATE INDEX IF NOT EXISTS ix_whatsapp_messages_business_created
                ON app.whatsapp_messages (business_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS ix_whatsapp_messages_from_created
                ON app.whatsapp_messages (business_id, from_phone, created_at DESC);

            ALTER TABLE app.whatsapp_messages ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.whatsapp_messages FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS tenant ON app.whatsapp_messages;
            CREATE POLICY tenant ON app.whatsapp_messages
                USING (business_id = app.scope() AND app.has_access(business_id))
                WITH CHECK (business_id = app.scope() AND app.has_access(business_id));
            GRANT SELECT, INSERT, UPDATE ON app.whatsapp_messages TO {runtime};

            -- 4. Narrow SECURITY DEFINER resolver for Meta WhatsApp webhook (NOBYPASSRLS-safe)
            CREATE OR REPLACE FUNCTION app.resolve_whatsapp_binding(
                p_phone_number_id text,
                p_sender_digits text
            )
            RETURNS TABLE(business_id uuid, user_id uuid, locale text)
            LANGUAGE sql
            SECURITY DEFINER
            SET search_path = pg_catalog, app
            AS $$
                SELECT wb.business_id, wb.user_id, wb.locale::text
                FROM app.whatsapp_bindings wb
                JOIN app.memberships m
                  ON m.business_id = wb.business_id
                 AND m.user_id = wb.user_id
                 AND m.active = true
                JOIN app.users u
                  ON u.id = wb.user_id
                 AND NOT u.suspended
                WHERE wb.active = true
                  AND regexp_replace(wb.phone_e164, '[^0-9]', '', 'g') = p_sender_digits
                  AND (
                    p_phone_number_id = ''
                    OR wb.phone_number_id = ''
                    OR wb.phone_number_id = p_phone_number_id
                  )
                ORDER BY
                  CASE WHEN wb.phone_number_id = p_phone_number_id AND p_phone_number_id <> ''
                       THEN 0 ELSE 1 END,
                  wb.updated_at DESC
                LIMIT 1;
            $$;
            ALTER FUNCTION app.resolve_whatsapp_binding(text, text) OWNER TO {owner};
            REVOKE ALL ON FUNCTION app.resolve_whatsapp_binding(text, text) FROM PUBLIC;
            GRANT EXECUTE ON FUNCTION app.resolve_whatsapp_binding(text, text) TO {runtime};

            -- 5. SECURITY DEFINER peek helper for scheduled weekly WhatsApp cash digest
            CREATE OR REPLACE FUNCTION app.peek_due_whatsapp_digest_target()
            RETURNS TABLE(business_id uuid, actor_id uuid)
            LANGUAGE sql
            SECURITY DEFINER
            SET search_path = pg_catalog, app
            AS $$
                SELECT sj.business_id, sj.created_by AS actor_id
                FROM app.scheduled_jobs sj
                WHERE sj.job_kind = 'whatsapp_weekly_digest'
                  AND sj.enabled = true
                  AND sj.next_run_at <= now()
                ORDER BY sj.next_run_at ASC
                LIMIT 1;
            $$;
            ALTER FUNCTION app.peek_due_whatsapp_digest_target() OWNER TO {owner};
            REVOKE ALL ON FUNCTION app.peek_due_whatsapp_digest_target() FROM PUBLIC;
            GRANT EXECUTE ON FUNCTION app.peek_due_whatsapp_digest_target() TO {runtime};
            """
        )
    )


def downgrade() -> None:
    op.execute(
        text(
            """
            DROP FUNCTION IF EXISTS app.peek_due_whatsapp_digest_target();
            DROP FUNCTION IF EXISTS app.resolve_whatsapp_binding(text, text);
            DROP TABLE IF EXISTS app.whatsapp_messages;
            DROP TABLE IF EXISTS app.whatsapp_bindings;

            DO $$
            DECLARE
                c_name text;
            BEGIN
                SELECT conname INTO c_name
                FROM pg_constraint
                WHERE conrelid = 'app.scheduled_jobs'::regclass
                  AND contype = 'c'
                  AND pg_get_constraintdef(oid) ILIKE '%job_kind%';
                IF c_name IS NOT NULL THEN
                    EXECUTE format('ALTER TABLE app.scheduled_jobs DROP CONSTRAINT %I', c_name);
                END IF;
            END $$;

            ALTER TABLE app.scheduled_jobs
              ADD CONSTRAINT scheduled_jobs_job_kind_check CHECK (
                job_kind IN (
                  'amortization_monthly',
                  'accrual_month_end_scan',
                  'accrual_day1_reversal',
                  'flux_day1_analysis',
                  'document_chase_24h',
                  'cash_flow_early_warning',
                  'recurring_invoices',
                  'tax_filing_reminders',
                  'scheduled_reports',
                  'fx_rate_refresh'
                )
              );
            """
        )
    )
