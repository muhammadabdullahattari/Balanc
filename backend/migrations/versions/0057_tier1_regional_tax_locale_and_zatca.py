"""Tier 1 Sprint 3: Pakistan & Gulf statutory tax codes, filing calendar, ZATCA metadata,
and user preferred_locale (en | ur | ur-Latn).
"""

from alembic import op
from sqlalchemy import text

revision = "0057"
down_revision = "0056"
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
            -- 1. Expand app.scheduled_jobs job_kind check constraint for tax filing reminders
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
                  'tax_filing_reminders'
                )
              );

            -- 2. Seller & Party Tax Registration / ATL Filer metadata + User preferred locale
            ALTER TABLE app.businesses
              ADD COLUMN IF NOT EXISTS seller_tax_number varchar(64);

            ALTER TABLE app.parties
              ADD COLUMN IF NOT EXISTS tax_number varchar(64);
            ALTER TABLE app.parties
              ADD COLUMN IF NOT EXISTS filer_status varchar(16) NOT NULL DEFAULT 'unknown';
            DO $$
            BEGIN
                IF NOT EXISTS (
                    SELECT 1 FROM pg_constraint
                    WHERE conrelid = 'app.parties'::regclass
                      AND conname = 'parties_filer_status_check'
                ) THEN
                    ALTER TABLE app.parties
                      ADD CONSTRAINT parties_filer_status_check
                      CHECK (filer_status IN ('filer', 'non_filer', 'unknown'));
                END IF;
            END $$;

            ALTER TABLE app.users
              ADD COLUMN IF NOT EXISTS preferred_locale varchar(16) NOT NULL DEFAULT 'en';
            DO $$
            BEGIN
                IF NOT EXISTS (
                    SELECT 1 FROM pg_constraint
                    WHERE conrelid = 'app.users'::regclass
                      AND conname = 'users_preferred_locale_check'
                ) THEN
                    ALTER TABLE app.users
                      ADD CONSTRAINT users_preferred_locale_check
                      CHECK (preferred_locale IN ('en', 'ur', 'ur-Latn'));
                END IF;
            END $$;

            -- 3. Statutory Tax Codes (Pakistan FBR/Provincial/WHT-153, UAE FTA, KSA ZATCA)
            CREATE TABLE IF NOT EXISTS app.tax_codes (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                business_id uuid NOT NULL REFERENCES app.businesses(id),
                code varchar(40) NOT NULL,
                jurisdiction varchar(24) NOT NULL
                    CHECK (jurisdiction IN (
                        'PK_FBR', 'PK_SRB', 'PK_PRA', 'PK_KPRA', 'PK_BRA', 'PK_WHT_153',
                        'AE_FTA', 'SA_ZATCA', 'GENERIC'
                    )),
                name varchar(160) NOT NULL,
                rate numeric(8,6) NOT NULL DEFAULT 0 CHECK (rate >= 0 AND rate <= 1),
                direction varchar(20) NOT NULL DEFAULT 'output'
                    CHECK (direction IN ('output', 'input', 'withholding')),
                return_box varchar(80) NOT NULL DEFAULT '',
                filer_rate numeric(8,6) CHECK (filer_rate IS NULL OR (filer_rate >= 0 AND filer_rate <= 1)),
                non_filer_rate numeric(8,6) CHECK (non_filer_rate IS NULL OR (non_filer_rate >= 0 AND non_filer_rate <= 1)),
                tax_account_id uuid,
                active boolean NOT NULL DEFAULT true,
                created_at timestamptz NOT NULL DEFAULT now(),
                UNIQUE (business_id, code)
            );
            CREATE INDEX IF NOT EXISTS ix_tax_codes_business_jur
                ON app.tax_codes (business_id, jurisdiction, active);

            ALTER TABLE app.tax_codes ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.tax_codes FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS tenant ON app.tax_codes;
            CREATE POLICY tenant ON app.tax_codes
                USING (business_id = app.scope() AND app.has_access(business_id))
                WITH CHECK (business_id = app.scope() AND app.has_access(business_id));
            GRANT SELECT, INSERT, UPDATE ON app.tax_codes TO {runtime};

            -- 4. Tax Filing Calendar & Reminder Tracking
            CREATE TABLE IF NOT EXISTS app.tax_filing_calendar (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                business_id uuid NOT NULL REFERENCES app.businesses(id),
                jurisdiction varchar(24) NOT NULL
                    CHECK (jurisdiction IN (
                        'PK_FBR', 'PK_SRB', 'PK_PRA', 'PK_KPRA', 'PK_BRA', 'PK_WHT_153',
                        'AE_FTA', 'SA_ZATCA', 'GENERIC'
                    )),
                period_label varchar(40) NOT NULL,
                period_start date NOT NULL,
                period_end date NOT NULL,
                due_date date NOT NULL,
                status varchar(20) NOT NULL DEFAULT 'upcoming'
                    CHECK (status IN ('upcoming', 'prepared', 'filed', 'remitted')),
                reminded_7d_at timestamptz,
                reminded_2d_at timestamptz,
                filed_at timestamptz,
                notes text NOT NULL DEFAULT '',
                created_at timestamptz NOT NULL DEFAULT now(),
                UNIQUE (business_id, jurisdiction, period_label)
            );
            CREATE INDEX IF NOT EXISTS ix_tax_filing_calendar_due
                ON app.tax_filing_calendar (business_id, status, due_date);

            ALTER TABLE app.tax_filing_calendar ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.tax_filing_calendar FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS tenant ON app.tax_filing_calendar;
            CREATE POLICY tenant ON app.tax_filing_calendar
                USING (business_id = app.scope() AND app.has_access(business_id))
                WITH CHECK (business_id = app.scope() AND app.has_access(business_id));
            DROP POLICY IF EXISTS tax_filing_calendar_definer_select ON app.tax_filing_calendar;
            CREATE POLICY tax_filing_calendar_definer_select ON app.tax_filing_calendar
                FOR SELECT TO {owner} USING (true);
            GRANT SELECT, INSERT, UPDATE ON app.tax_filing_calendar TO {runtime};

            -- Narrow SECURITY DEFINER peek function for due tax filing reminders
            CREATE OR REPLACE FUNCTION app.peek_due_tax_reminder_target(
                p_as_of date DEFAULT current_date
            ) RETURNS TABLE(
                business_id uuid,
                actor_id uuid,
                upcoming_count bigint
            )
            LANGUAGE sql
            SECURITY DEFINER
            STABLE
            SET search_path = pg_catalog
            AS $$
                SELECT
                    c.business_id,
                    (
                        SELECT m.user_id
                        FROM app.memberships m
                        WHERE m.business_id = c.business_id
                          AND m.active = true
                          AND m.role IN ('owner', 'accountant')
                        ORDER BY (m.role = 'owner') DESC
                        LIMIT 1
                    ) AS actor_id,
                    count(*)::bigint AS upcoming_count
                FROM app.tax_filing_calendar c
                WHERE c.status IN ('upcoming', 'prepared')
                  AND c.due_date BETWEEN p_as_of AND (p_as_of + 7)
                  AND (
                      (c.due_date <= p_as_of + 7 AND c.reminded_7d_at IS NULL)
                      OR (c.due_date <= p_as_of + 2 AND c.reminded_2d_at IS NULL)
                  )
                GROUP BY c.business_id
                ORDER BY min(c.due_date) ASC
                LIMIT 25;
            $$;
            REVOKE ALL ON FUNCTION app.peek_due_tax_reminder_target(date) FROM PUBLIC;
            GRANT EXECUTE ON FUNCTION app.peek_due_tax_reminder_target(date) TO {runtime};
            """
        )
    )


def downgrade() -> None:
    op.execute(
        text(
            """
            DROP FUNCTION IF EXISTS app.peek_due_tax_reminder_target(date);
            DROP TABLE IF EXISTS app.tax_filing_calendar;
            DROP TABLE IF EXISTS app.tax_codes;
            ALTER TABLE app.users DROP CONSTRAINT IF EXISTS users_preferred_locale_check;
            ALTER TABLE app.users DROP COLUMN IF EXISTS preferred_locale;
            ALTER TABLE app.parties DROP CONSTRAINT IF EXISTS parties_filer_status_check;
            ALTER TABLE app.parties DROP COLUMN IF EXISTS filer_status;
            ALTER TABLE app.parties DROP COLUMN IF EXISTS tax_number;
            ALTER TABLE app.businesses DROP COLUMN IF EXISTS seller_tax_number;

            DELETE FROM app.scheduled_jobs WHERE job_kind = 'tax_filing_reminders';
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
                  'cash_flow_early_warning',
                  'recurring_invoices'
                )
              );
            """
        )
    )
