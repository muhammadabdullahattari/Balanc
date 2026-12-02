"""Tier 1 Sprint 1: Cash-flow early warning policies and scheduled job kind expansion."""

from alembic import op
from sqlalchemy import text

revision = "0054"
down_revision = "0053"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    quote = conn.dialect.identifier_preparer.quote
    runtime_attr = op.get_context().config.attributes.get("runtime_role")
    runtime = quote(runtime_attr) if runtime_attr else "CURRENT_USER"

    op.execute(
        text(
            f"""
            -- 1. Expand app.scheduled_jobs job_kind check constraint for cash warnings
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
                  'cash_flow_early_warning'
                )
              );

            -- 2. Per-workspace cash-flow early warning thresholds & alert tracking (RLS forced)
            CREATE TABLE IF NOT EXISTS app.cash_warning_policies (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                business_id uuid NOT NULL UNIQUE REFERENCES app.businesses(id),
                min_cash_buffer numeric(24,6) NOT NULL DEFAULT 0 CHECK (min_cash_buffer >= 0),
                payroll_reserve_amount numeric(24,6) NOT NULL DEFAULT 0
                    CHECK (payroll_reserve_amount >= 0),
                warning_horizon_weeks integer NOT NULL DEFAULT 6
                    CHECK (warning_horizon_weeks BETWEEN 1 AND 13),
                notify_email boolean NOT NULL DEFAULT true,
                locale text NOT NULL DEFAULT 'en' CHECK (locale IN ('en', 'ur', 'ur-Latn')),
                enabled boolean NOT NULL DEFAULT true,
                last_alerted_week_start date,
                last_alerted_at timestamptz,
                updated_by uuid REFERENCES app.users(id),
                updated_at timestamptz NOT NULL DEFAULT now()
            );

            ALTER TABLE app.cash_warning_policies ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.cash_warning_policies FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS tenant ON app.cash_warning_policies;
            CREATE POLICY tenant ON app.cash_warning_policies
                USING (business_id = app.scope() AND app.has_access(business_id))
                WITH CHECK (business_id = app.scope() AND app.has_access(business_id));
            GRANT SELECT, INSERT, UPDATE ON app.cash_warning_policies TO {runtime};
            """
        )
    )


def downgrade() -> None:
    op.execute(
        text(
            """
            DROP TABLE IF EXISTS app.cash_warning_policies;

            DELETE FROM app.scheduled_jobs WHERE job_kind = 'cash_flow_early_warning';
            ALTER TABLE app.scheduled_jobs
              DROP CONSTRAINT IF EXISTS scheduled_jobs_job_kind_check;
            ALTER TABLE app.scheduled_jobs
              ADD CONSTRAINT scheduled_jobs_job_kind_check CHECK (
                job_kind IN (
                  'amortization_monthly',
                  'accrual_month_end_scan',
                  'accrual_day1_reversal',
                  'flux_day1_analysis',
                  'document_chase_24h'
                )
              );
            """
        )
    )
