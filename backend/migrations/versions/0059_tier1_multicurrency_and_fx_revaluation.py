"""Tier 1 Sprint 5: Multi-currency invoices/bills/payments, free FX rate table,
and month-end unrealized FX revaluation runs.
"""

from alembic import op
from sqlalchemy import text

revision = "0059"
down_revision = "0058"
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
            -- 1. Expand app.scheduled_jobs job_kind check constraint for daily FX refresh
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

            -- 2. FX Rates table (global shared feed when business_id IS NULL + per-workspace overrides)
            CREATE TABLE IF NOT EXISTS app.fx_rates (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                business_id uuid REFERENCES app.businesses(id),
                base_currency varchar(3) NOT NULL,
                quote_currency varchar(3) NOT NULL,
                rate_date date NOT NULL,
                rate numeric(24,10) NOT NULL CHECK (rate > 0),
                source varchar(40) NOT NULL DEFAULT 'manual'
                    CHECK (source IN ('open_er_api', 'manual')),
                created_at timestamptz NOT NULL DEFAULT now()
            );
            CREATE UNIQUE INDEX IF NOT EXISTS ux_fx_rates_global
                ON app.fx_rates (base_currency, quote_currency, rate_date)
                WHERE business_id IS NULL;
            CREATE UNIQUE INDEX IF NOT EXISTS ux_fx_rates_tenant
                ON app.fx_rates (business_id, base_currency, quote_currency, rate_date)
                WHERE business_id IS NOT NULL;
            CREATE INDEX IF NOT EXISTS ix_fx_rates_lookup
                ON app.fx_rates (base_currency, quote_currency, rate_date DESC);

            ALTER TABLE app.fx_rates ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.fx_rates FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS fx_rates_select ON app.fx_rates;
            CREATE POLICY fx_rates_select ON app.fx_rates
                FOR SELECT
                USING (
                    business_id IS NULL
                    OR (business_id = app.scope() AND app.has_access(business_id))
                );
            DROP POLICY IF EXISTS fx_rates_write ON app.fx_rates;
            CREATE POLICY fx_rates_write ON app.fx_rates
                FOR ALL
                USING (business_id IS NOT NULL AND business_id = app.scope() AND app.has_access(business_id))
                WITH CHECK (business_id IS NOT NULL AND business_id = app.scope() AND app.has_access(business_id));
            DROP POLICY IF EXISTS fx_rates_definer ON app.fx_rates;
            CREATE POLICY fx_rates_definer ON app.fx_rates
                FOR ALL TO {owner} USING (true) WITH CHECK (true);
            GRANT SELECT, INSERT, UPDATE ON app.fx_rates TO {runtime};

            -- Narrow SECURITY DEFINER function to upsert global open.er-api.com USD spot snapshots
            CREATE OR REPLACE FUNCTION app.upsert_global_fx_rates(
                p_rate_date date,
                p_base varchar(3),
                p_rates jsonb
            ) RETURNS integer
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = pg_catalog
            AS $$
            DECLARE
                kv record;
                cnt integer := 0;
                parsed_rate numeric(24,10);
            BEGIN
                FOR kv IN SELECT key, value FROM jsonb_each_text(p_rates) LOOP
                    IF length(kv.key) = 3 THEN
                        parsed_rate := kv.value::numeric(24,10);
                        IF parsed_rate > 0 THEN
                            INSERT INTO app.fx_rates (
                                id, business_id, base_currency, quote_currency,
                                rate_date, rate, source
                            ) VALUES (
                                gen_random_uuid(), NULL, upper(p_base), upper(kv.key),
                                p_rate_date, parsed_rate, 'open_er_api'
                            )
                            ON CONFLICT (base_currency, quote_currency, rate_date)
                            WHERE business_id IS NULL
                            DO UPDATE SET rate = EXCLUDED.rate, source = 'open_er_api';
                            cnt := cnt + 1;
                        END IF;
                    END IF;
                END LOOP;
                RETURN cnt;
            END;
            $$;
            REVOKE ALL ON FUNCTION app.upsert_global_fx_rates(date, varchar, jsonb) FROM PUBLIC;
            GRANT EXECUTE ON FUNCTION app.upsert_global_fx_rates(date, varchar, jsonb) TO {runtime};

            -- 3. Month-End Unrealized FX Revaluation Runs (RLS forced)
            CREATE TABLE IF NOT EXISTS app.fx_revaluation_runs (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                business_id uuid NOT NULL REFERENCES app.businesses(id),
                period_id uuid,
                as_of_date date NOT NULL,
                journal_id uuid NOT NULL,
                reversal_journal_id uuid,
                total_unrealized_gain_loss numeric(24,6) NOT NULL DEFAULT 0,
                detail jsonb NOT NULL DEFAULT '[]'::jsonb,
                created_by uuid NOT NULL REFERENCES app.users(id),
                created_at timestamptz NOT NULL DEFAULT now()
            );
            CREATE INDEX IF NOT EXISTS ix_fx_revaluation_runs_biz_date
                ON app.fx_revaluation_runs (business_id, as_of_date DESC);
            ALTER TABLE app.fx_revaluation_runs ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.fx_revaluation_runs FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS tenant ON app.fx_revaluation_runs;
            CREATE POLICY tenant ON app.fx_revaluation_runs
                USING (business_id = app.scope() AND app.has_access(business_id))
                WITH CHECK (business_id = app.scope() AND app.has_access(business_id));
            GRANT SELECT, INSERT, UPDATE ON app.fx_revaluation_runs TO {runtime};

            -- 4. Backwards-compatible multi-currency columns on app.trade_documents & app.payments
            ALTER TABLE app.trade_documents
              ADD COLUMN IF NOT EXISTS document_currency varchar(3);
            ALTER TABLE app.trade_documents
              ADD COLUMN IF NOT EXISTS fx_rate numeric(24,10) NOT NULL DEFAULT 1;
            ALTER TABLE app.trade_documents
              ADD COLUMN IF NOT EXISTS foreign_total numeric(24,6);
            ALTER TABLE app.trade_documents
              ADD COLUMN IF NOT EXISTS foreign_tax numeric(24,6);

            UPDATE app.trade_documents d
            SET document_currency = b.currency,
                foreign_total = COALESCE(d.foreign_total, d.total),
                foreign_tax = COALESCE(d.foreign_tax, d.tax)
            FROM app.businesses b
            WHERE b.id = d.business_id
              AND d.document_currency IS NULL;

            ALTER TABLE app.payments
              ADD COLUMN IF NOT EXISTS payment_currency varchar(3);
            ALTER TABLE app.payments
              ADD COLUMN IF NOT EXISTS fx_rate numeric(24,10) NOT NULL DEFAULT 1;
            ALTER TABLE app.payments
              ADD COLUMN IF NOT EXISTS foreign_total numeric(24,6);
            ALTER TABLE app.payments
              ADD COLUMN IF NOT EXISTS realized_fx_gain_loss numeric(24,6) NOT NULL DEFAULT 0;

            UPDATE app.payments p
            SET payment_currency = b.currency,
                foreign_total = COALESCE(p.foreign_total, p.total)
            FROM app.businesses b
            WHERE b.id = p.business_id
              AND p.payment_currency IS NULL;
            """
        )
    )


def downgrade() -> None:
    op.execute(
        text(
            """
            ALTER TABLE app.payments DROP COLUMN IF EXISTS realized_fx_gain_loss;
            ALTER TABLE app.payments DROP COLUMN IF EXISTS foreign_total;
            ALTER TABLE app.payments DROP COLUMN IF EXISTS fx_rate;
            ALTER TABLE app.payments DROP COLUMN IF EXISTS payment_currency;
            ALTER TABLE app.trade_documents DROP COLUMN IF EXISTS foreign_tax;
            ALTER TABLE app.trade_documents DROP COLUMN IF EXISTS foreign_total;
            ALTER TABLE app.trade_documents DROP COLUMN IF EXISTS fx_rate;
            ALTER TABLE app.trade_documents DROP COLUMN IF EXISTS document_currency;
            DROP TABLE IF EXISTS app.fx_revaluation_runs;
            DROP FUNCTION IF EXISTS app.upsert_global_fx_rates(date, varchar, jsonb);
            DROP TABLE IF EXISTS app.fx_rates;

            DELETE FROM app.scheduled_jobs WHERE job_kind = 'fx_rate_refresh';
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
                  'recurring_invoices',
                  'tax_filing_reminders',
                  'scheduled_reports'
                )
              );
            """
        )
    )
