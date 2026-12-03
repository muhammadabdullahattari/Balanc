"""Tier 1 Sprint 2: Estimates, recurring invoice templates, scheduled payment runs,
and multi-tenant worker peek function.
"""

from alembic import op
from sqlalchemy import text

revision = "0056"
down_revision = "0055"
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
            -- 1. Expand app.scheduled_jobs job_kind check constraint for recurring invoices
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
                  'recurring_invoices'
                )
              );

            -- 2. Estimates / Quotes (1-click conversion into Invoice draft or posted Invoice)
            CREATE TABLE IF NOT EXISTS app.estimates (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                business_id uuid NOT NULL REFERENCES app.businesses(id),
                number varchar(80) NOT NULL,
                customer_id uuid NOT NULL,
                control_account_id uuid,
                issue_date date NOT NULL,
                expiry_date date NOT NULL,
                status varchar(24) NOT NULL DEFAULT 'draft'
                    CHECK (status IN ('draft', 'sent', 'accepted', 'declined', 'expired', 'converted')),
                currency varchar(3) NOT NULL DEFAULT 'USD',
                lines jsonb NOT NULL DEFAULT '[]'::jsonb,
                subtotal numeric(24,6) NOT NULL DEFAULT 0 CHECK (subtotal >= 0),
                tax numeric(24,6) NOT NULL DEFAULT 0 CHECK (tax >= 0),
                total numeric(24,6) NOT NULL DEFAULT 0 CHECK (total >= 0),
                notes text NOT NULL DEFAULT '',
                converted_document_id uuid,
                converted_draft_id uuid,
                version integer NOT NULL DEFAULT 0,
                created_by uuid NOT NULL REFERENCES app.users(id),
                created_at timestamptz NOT NULL DEFAULT now(),
                updated_at timestamptz NOT NULL DEFAULT now(),
                CHECK (expiry_date >= issue_date),
                UNIQUE (business_id, number)
            );
            CREATE INDEX IF NOT EXISTS ix_estimates_business_status
                ON app.estimates (business_id, status, issue_date DESC);

            ALTER TABLE app.estimates ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.estimates FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS tenant ON app.estimates;
            CREATE POLICY tenant ON app.estimates
                USING (business_id = app.scope() AND app.has_access(business_id))
                WITH CHECK (business_id = app.scope() AND app.has_access(business_id));
            GRANT SELECT, INSERT, UPDATE ON app.estimates TO {runtime};

            -- 3. Recurring Invoice Templates driven by scheduler.py
            CREATE TABLE IF NOT EXISTS app.recurring_invoice_templates (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                business_id uuid NOT NULL REFERENCES app.businesses(id),
                name varchar(160) NOT NULL,
                customer_id uuid NOT NULL,
                control_account_id uuid NOT NULL,
                cadence varchar(20) NOT NULL
                    CHECK (cadence IN ('weekly', 'biweekly', 'monthly', 'quarterly', 'yearly')),
                next_issue_date date NOT NULL,
                due_days integer NOT NULL DEFAULT 14 CHECK (due_days BETWEEN 0 AND 365),
                currency varchar(3) NOT NULL DEFAULT 'USD',
                lines jsonb NOT NULL DEFAULT '[]'::jsonb,
                auto_post boolean NOT NULL DEFAULT false,
                auto_email boolean NOT NULL DEFAULT false,
                active boolean NOT NULL DEFAULT true,
                last_generated_at timestamptz,
                generated_count integer NOT NULL DEFAULT 0,
                created_by uuid NOT NULL REFERENCES app.users(id),
                created_at timestamptz NOT NULL DEFAULT now(),
                updated_at timestamptz NOT NULL DEFAULT now()
            );
            CREATE INDEX IF NOT EXISTS ix_recurring_invoices_due
                ON app.recurring_invoice_templates (business_id, active, next_issue_date);

            ALTER TABLE app.recurring_invoice_templates ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.recurring_invoice_templates FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS tenant ON app.recurring_invoice_templates;
            CREATE POLICY tenant ON app.recurring_invoice_templates
                USING (business_id = app.scope() AND app.has_access(business_id))
                WITH CHECK (business_id = app.scope() AND app.has_access(business_id));
            DROP POLICY IF EXISTS recurring_templates_definer_select ON app.recurring_invoice_templates;
            CREATE POLICY recurring_templates_definer_select ON app.recurring_invoice_templates
                FOR SELECT TO {owner} USING (true);
            GRANT SELECT, INSERT, UPDATE ON app.recurring_invoice_templates TO {runtime};

            -- Narrow SECURITY DEFINER peek function for cross-tenant worker polling
            CREATE OR REPLACE FUNCTION app.peek_due_recurring_invoice_target(
                p_as_of date DEFAULT current_date
            ) RETURNS TABLE(
                business_id uuid,
                actor_id uuid,
                due_count bigint
            )
            LANGUAGE sql
            SECURITY DEFINER
            STABLE
            SET search_path = pg_catalog
            AS $$
                SELECT
                    t.business_id,
                    (
                        SELECT m.user_id
                        FROM app.memberships m
                        WHERE m.business_id = t.business_id
                          AND m.active = true
                          AND m.role IN ('owner', 'accountant')
                        ORDER BY (m.user_id = min(t.created_by::text)::uuid) DESC,
                                 (m.role = 'owner') DESC
                        LIMIT 1
                    ) AS actor_id,
                    count(*)::bigint AS due_count
                FROM app.recurring_invoice_templates t
                WHERE t.active = true
                  AND t.next_issue_date <= p_as_of
                GROUP BY t.business_id
                ORDER BY min(t.next_issue_date) ASC
                LIMIT 25;
            $$;
            REVOKE ALL ON FUNCTION app.peek_due_recurring_invoice_target(date) FROM PUBLIC;
            GRANT EXECUTE ON FUNCTION app.peek_due_recurring_invoice_target(date) TO {runtime};

            -- 4. Scheduled Payment Runs with Fraud Shield risk snapshot & dual approval
            CREATE TABLE IF NOT EXISTS app.payment_runs (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                business_id uuid NOT NULL REFERENCES app.businesses(id),
                name varchar(160) NOT NULL,
                scheduled_date date NOT NULL,
                status varchar(24) NOT NULL DEFAULT 'draft'
                    CHECK (status IN ('draft', 'pending_approval', 'approved', 'exported', 'confirmed')),
                currency varchar(3) NOT NULL DEFAULT 'USD',
                total_amount numeric(24,6) NOT NULL DEFAULT 0 CHECK (total_amount >= 0),
                bill_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
                risk_summary jsonb NOT NULL DEFAULT '{{}}'::jsonb,
                prepared_by uuid NOT NULL REFERENCES app.users(id),
                approved_by uuid REFERENCES app.users(id),
                approved_at timestamptz,
                exported_at timestamptz,
                notes text NOT NULL DEFAULT '',
                created_at timestamptz NOT NULL DEFAULT now(),
                updated_at timestamptz NOT NULL DEFAULT now()
            );
            CREATE INDEX IF NOT EXISTS ix_payment_runs_business_status
                ON app.payment_runs (business_id, status, scheduled_date DESC);

            ALTER TABLE app.payment_runs ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.payment_runs FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS tenant ON app.payment_runs;
            CREATE POLICY tenant ON app.payment_runs
                USING (business_id = app.scope() AND app.has_access(business_id))
                WITH CHECK (business_id = app.scope() AND app.has_access(business_id));
            GRANT SELECT, INSERT, UPDATE ON app.payment_runs TO {runtime};
            """
        )
    )


def downgrade() -> None:
    op.execute(
        text(
            """
            DROP TABLE IF EXISTS app.payment_runs;
            DROP FUNCTION IF EXISTS app.peek_due_recurring_invoice_target(date);
            DROP TABLE IF EXISTS app.recurring_invoice_templates;
            DROP TABLE IF EXISTS app.estimates;

            DELETE FROM app.scheduled_jobs WHERE job_kind = 'recurring_invoices';
            ALTER TABLE app.scheduled_jobs
              DROP CONSTRAINT IF EXISTS scheduled_jobs_job_kind_check;
            ALTER TABLE app.scheduled_jobs
              ADD CONSTRAINT scheduled_jobs_job_kind_check CHECK (
                job_kind IN (
                  'amortization_monthly',
                  'accrual_month_end_scan',
                  'accrual_day1_reversal',
                  'flux_day1_analysis',
                  'document_chase_24h',
                  'cash_flow_early_warning'
                )
              );
            """
        )
    )
