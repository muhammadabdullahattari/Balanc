"""Tier 1 Sprint 4: Collaboration comments, firm client assignments, accounting tags,
budgets, trader inventory reorder metadata, and saved custom reports.
"""

from alembic import op
from sqlalchemy import text

revision = "0058"
down_revision = "0057"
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
            -- 1. Expand app.scheduled_jobs job_kind check constraint for scheduled reports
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
                  'scheduled_reports'
                )
              );

            -- 2. Collaboration Inside the Books: Threaded Transaction Comments with @mentions
            CREATE TABLE IF NOT EXISTS app.transaction_comments (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                business_id uuid NOT NULL REFERENCES app.businesses(id),
                resource_kind varchar(32) NOT NULL
                    CHECK (resource_kind IN (
                        'journal', 'trade_document', 'bank_transaction', 'evidence', 'estimate'
                    )),
                resource_id uuid NOT NULL,
                parent_id uuid REFERENCES app.transaction_comments(id),
                author_id uuid NOT NULL REFERENCES app.users(id),
                body text NOT NULL CHECK (length(trim(body)) > 0 AND length(body) <= 4000),
                mentioned_user_ids uuid[] NOT NULL DEFAULT '{{}}'::uuid[],
                resolved_at timestamptz,
                resolved_by uuid REFERENCES app.users(id),
                created_at timestamptz NOT NULL DEFAULT now()
            );
            CREATE INDEX IF NOT EXISTS ix_transaction_comments_resource
                ON app.transaction_comments (business_id, resource_kind, resource_id, created_at ASC);

            ALTER TABLE app.transaction_comments ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.transaction_comments FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS tenant ON app.transaction_comments;
            CREATE POLICY tenant ON app.transaction_comments
                USING (business_id = app.scope() AND app.has_access(business_id))
                WITH CHECK (business_id = app.scope() AND app.has_access(business_id));
            GRANT SELECT, INSERT, UPDATE ON app.transaction_comments TO {runtime};

            -- 3. Accounting Firm Workspace: Per-Client Staff Assignments & SLA Tier
            CREATE TABLE IF NOT EXISTS app.firm_client_assignments (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                business_id uuid NOT NULL UNIQUE REFERENCES app.businesses(id),
                assignee_user_id uuid REFERENCES app.users(id),
                sla_tier varchar(20) NOT NULL DEFAULT 'standard'
                    CHECK (sla_tier IN ('standard', 'priority', 'vip')),
                notes text NOT NULL DEFAULT '',
                updated_by uuid REFERENCES app.users(id),
                updated_at timestamptz NOT NULL DEFAULT now()
            );

            ALTER TABLE app.firm_client_assignments ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.firm_client_assignments FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS tenant ON app.firm_client_assignments;
            CREATE POLICY tenant ON app.firm_client_assignments
                USING (business_id = app.scope() AND app.has_access(business_id))
                WITH CHECK (business_id = app.scope() AND app.has_access(business_id));
            DROP POLICY IF EXISTS firm_assignments_definer_select ON app.firm_client_assignments;
            CREATE POLICY firm_assignments_definer_select ON app.firm_client_assignments
                FOR SELECT TO {owner} USING (true);
            GRANT SELECT, INSERT, UPDATE ON app.firm_client_assignments TO {runtime};

            -- 4. Flexible Accounting Tags / Classes / Departments + Journal Line Join
            CREATE TABLE IF NOT EXISTS app.accounting_tags (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                business_id uuid NOT NULL REFERENCES app.businesses(id),
                category varchar(64) NOT NULL DEFAULT 'class',
                name varchar(120) NOT NULL,
                active boolean NOT NULL DEFAULT true,
                created_at timestamptz NOT NULL DEFAULT now(),
                UNIQUE (business_id, category, name)
            );
            ALTER TABLE app.accounting_tags ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.accounting_tags FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS tenant ON app.accounting_tags;
            CREATE POLICY tenant ON app.accounting_tags
                USING (business_id = app.scope() AND app.has_access(business_id))
                WITH CHECK (business_id = app.scope() AND app.has_access(business_id));
            GRANT SELECT, INSERT, UPDATE ON app.accounting_tags TO {runtime};

            CREATE TABLE IF NOT EXISTS app.journal_line_tags (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                business_id uuid NOT NULL REFERENCES app.businesses(id),
                journal_line_id uuid NOT NULL,
                tag_id uuid NOT NULL REFERENCES app.accounting_tags(id),
                created_by uuid REFERENCES app.users(id),
                created_at timestamptz NOT NULL DEFAULT now(),
                UNIQUE (business_id, journal_line_id, tag_id)
            );
            CREATE INDEX IF NOT EXISTS ix_journal_line_tags_line
                ON app.journal_line_tags (business_id, journal_line_id);
            ALTER TABLE app.journal_line_tags ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.journal_line_tags FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS tenant ON app.journal_line_tags;
            CREATE POLICY tenant ON app.journal_line_tags
                USING (business_id = app.scope() AND app.has_access(business_id))
                WITH CHECK (business_id = app.scope() AND app.has_access(business_id));
            GRANT SELECT, INSERT, DELETE ON app.journal_line_tags TO {runtime};

            -- 5. Fiscal Year Budgets & Monthly Budget Lines
            CREATE TABLE IF NOT EXISTS app.budgets (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                business_id uuid NOT NULL REFERENCES app.businesses(id),
                name varchar(160) NOT NULL,
                fiscal_year integer NOT NULL CHECK (fiscal_year BETWEEN 2000 AND 2100),
                status varchar(20) NOT NULL DEFAULT 'active'
                    CHECK (status IN ('draft', 'active', 'archived')),
                created_by uuid NOT NULL REFERENCES app.users(id),
                created_at timestamptz NOT NULL DEFAULT now(),
                UNIQUE (business_id, name, fiscal_year)
            );
            ALTER TABLE app.budgets ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.budgets FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS tenant ON app.budgets;
            CREATE POLICY tenant ON app.budgets
                USING (business_id = app.scope() AND app.has_access(business_id))
                WITH CHECK (business_id = app.scope() AND app.has_access(business_id));
            GRANT SELECT, INSERT, UPDATE ON app.budgets TO {runtime};

            CREATE TABLE IF NOT EXISTS app.budget_lines (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                business_id uuid NOT NULL REFERENCES app.businesses(id),
                budget_id uuid NOT NULL REFERENCES app.budgets(id) ON DELETE CASCADE,
                account_id uuid NOT NULL,
                month_index integer NOT NULL CHECK (month_index BETWEEN 1 AND 12),
                amount numeric(24,6) NOT NULL DEFAULT 0,
                project_id uuid,
                tag_id uuid REFERENCES app.accounting_tags(id),
                UNIQUE (business_id, budget_id, account_id, month_index)
            );
            CREATE INDEX IF NOT EXISTS ix_budget_lines_budget
                ON app.budget_lines (business_id, budget_id);
            ALTER TABLE app.budget_lines ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.budget_lines FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS tenant ON app.budget_lines;
            CREATE POLICY tenant ON app.budget_lines
                USING (business_id = app.scope() AND app.has_access(business_id))
                WITH CHECK (business_id = app.scope() AND app.has_access(business_id));
            GRANT SELECT, INSERT, UPDATE, DELETE ON app.budget_lines TO {runtime};

            -- 6. Trader Inventory reorder metadata columns on app.p4_inventory_items
            ALTER TABLE app.p4_inventory_items
              ADD COLUMN IF NOT EXISTS reorder_point numeric(18,4) NOT NULL DEFAULT 0;
            ALTER TABLE app.p4_inventory_items
              ADD COLUMN IF NOT EXISTS reorder_quantity numeric(18,4) NOT NULL DEFAULT 0;
            ALTER TABLE app.p4_inventory_items
              ADD COLUMN IF NOT EXISTS preferred_supplier_id uuid;
            ALTER TABLE app.p4_inventory_items
              ADD COLUMN IF NOT EXISTS sku_barcode varchar(80);

            -- 7. Saved Custom Reports + Scheduled Email Delivery
            CREATE TABLE IF NOT EXISTS app.saved_reports (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                business_id uuid NOT NULL REFERENCES app.businesses(id),
                name varchar(160) NOT NULL,
                dataset varchar(40) NOT NULL
                    CHECK (dataset IN (
                        'gl_lines', 'invoices', 'bills', 'bank_transactions', 'projects', 'inventory'
                    )),
                spec jsonb NOT NULL DEFAULT '{{}}'::jsonb,
                schedule_cron varchar(64),
                recipients text[] NOT NULL DEFAULT '{{}}'::text[],
                format varchar(10) NOT NULL DEFAULT 'csv' CHECK (format IN ('csv', 'json')),
                enabled boolean NOT NULL DEFAULT false,
                next_run_at timestamptz,
                last_run_at timestamptz,
                created_by uuid NOT NULL REFERENCES app.users(id),
                created_at timestamptz NOT NULL DEFAULT now()
            );
            CREATE INDEX IF NOT EXISTS ix_saved_reports_due
                ON app.saved_reports (business_id, enabled, next_run_at);

            ALTER TABLE app.saved_reports ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.saved_reports FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS tenant ON app.saved_reports;
            CREATE POLICY tenant ON app.saved_reports
                USING (business_id = app.scope() AND app.has_access(business_id))
                WITH CHECK (business_id = app.scope() AND app.has_access(business_id));
            DROP POLICY IF EXISTS saved_reports_definer_select ON app.saved_reports;
            CREATE POLICY saved_reports_definer_select ON app.saved_reports
                FOR SELECT TO {owner} USING (true);
            GRANT SELECT, INSERT, UPDATE ON app.saved_reports TO {runtime};

            -- Narrow SECURITY DEFINER peek function for scheduled saved reports
            CREATE OR REPLACE FUNCTION app.peek_due_saved_report_target()
            RETURNS TABLE(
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
                    r.business_id,
                    (
                        SELECT m.user_id
                        FROM app.memberships m
                        WHERE m.business_id = r.business_id
                          AND m.active = true
                          AND m.role IN ('owner', 'accountant')
                        ORDER BY (m.user_id = min(r.created_by::text)::uuid) DESC,
                                 (m.role = 'owner') DESC
                        LIMIT 1
                    ) AS actor_id,
                    count(*)::bigint AS due_count
                FROM app.saved_reports r
                WHERE r.enabled = true
                  AND r.next_run_at IS NOT NULL
                  AND r.next_run_at <= now()
                GROUP BY r.business_id
                ORDER BY min(r.next_run_at) ASC
                LIMIT 25;
            $$;
            REVOKE ALL ON FUNCTION app.peek_due_saved_report_target() FROM PUBLIC;
            GRANT EXECUTE ON FUNCTION app.peek_due_saved_report_target() TO {runtime};
            """
        )
    )


def downgrade() -> None:
    op.execute(
        text(
            """
            DROP FUNCTION IF EXISTS app.peek_due_saved_report_target();
            DROP TABLE IF EXISTS app.saved_reports;
            ALTER TABLE app.p4_inventory_items DROP COLUMN IF EXISTS sku_barcode;
            ALTER TABLE app.p4_inventory_items DROP COLUMN IF EXISTS preferred_supplier_id;
            ALTER TABLE app.p4_inventory_items DROP COLUMN IF EXISTS reorder_quantity;
            DROP TABLE IF EXISTS app.budget_lines;
            DROP TABLE IF EXISTS app.budgets;
            DROP TABLE IF EXISTS app.journal_line_tags;
            DROP TABLE IF EXISTS app.accounting_tags;
            DROP TABLE IF EXISTS app.firm_client_assignments;
            DROP TABLE IF EXISTS app.transaction_comments;

            DELETE FROM app.scheduled_jobs WHERE job_kind = 'scheduled_reports';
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
                  'tax_filing_reminders'
                )
              );
            """
        )
    )
