# ruff: noqa: E501
"""Platform Admin Panel tables, customer login events, plan overrides, and RLS-safe functions."""

from alembic import op
from sqlalchemy import text

revision = "0066"
down_revision = "0065"
branch_labels = None
depends_on = None


def _roles() -> tuple[str, str]:
    conn = op.get_bind()
    quote = conn.dialect.identifier_preparer.quote
    runtime = quote(op.get_context().config.attributes["runtime_role"])
    owner = quote(conn.execute(text("SELECT current_user")).scalar_one())
    return runtime, owner


def upgrade() -> None:
    runtime, owner = _roles()

    op.execute(
        text(
            f"""
            -- 1. Add created_at to app.businesses if missing (for workspace creation reporting).
            ALTER TABLE app.businesses
                ADD COLUMN IF NOT EXISTS created_at timestamptz NOT NULL DEFAULT now();

            -- 2. Isolated Platform Admin tables (completely separate from customer app.users).
            CREATE TABLE IF NOT EXISTS app.platform_admins (
                id uuid PRIMARY KEY,
                email text NOT NULL UNIQUE,
                name text NOT NULL,
                role text NOT NULL CHECK (role IN ('super_admin', 'support_ops', 'billing_viewer')),
                password_hash text NOT NULL,
                password_version bigint NOT NULL DEFAULT 0,
                mfa_secret_encrypted text,
                mfa_verified boolean NOT NULL DEFAULT false,
                mfa_last_counter bigint NOT NULL DEFAULT -1,
                active boolean NOT NULL DEFAULT true,
                last_login_at timestamptz,
                created_by uuid REFERENCES app.platform_admins(id),
                created_at timestamptz NOT NULL DEFAULT now()
            );

            CREATE TABLE IF NOT EXISTS app.platform_admin_sessions (
                id uuid PRIMARY KEY,
                admin_id uuid NOT NULL REFERENCES app.platform_admins(id),
                csrf_hash text NOT NULL,
                password_version bigint NOT NULL DEFAULT 0,
                ip_address text,
                user_agent text,
                expires_at timestamptz NOT NULL,
                last_seen_at timestamptz NOT NULL DEFAULT now(),
                revoked_at timestamptz,
                created_at timestamptz NOT NULL DEFAULT now()
            );
            CREATE INDEX IF NOT EXISTS ix_platform_admin_sessions_admin
                ON app.platform_admin_sessions (admin_id, created_at DESC);

            CREATE TABLE IF NOT EXISTS app.platform_admin_challenges (
                token_hash text PRIMARY KEY,
                admin_id uuid NOT NULL REFERENCES app.platform_admins(id),
                purpose text NOT NULL CHECK (purpose IN ('mfa_setup', 'mfa_verify')),
                pending_secret_encrypted text,
                expires_at timestamptz NOT NULL,
                used_at timestamptz,
                created_at timestamptz NOT NULL DEFAULT now()
            );

            CREATE TABLE IF NOT EXISTS app.platform_admin_audit_logs (
                id uuid PRIMARY KEY,
                admin_id uuid REFERENCES app.platform_admins(id),
                admin_email text NOT NULL,
                admin_role text NOT NULL,
                action text NOT NULL,
                target_type text NOT NULL,
                target_id text,
                reason text NOT NULL DEFAULT '',
                details jsonb NOT NULL DEFAULT '{{}}'::jsonb,
                ip_address text,
                created_at timestamptz NOT NULL DEFAULT now()
            );
            CREATE INDEX IF NOT EXISTS ix_platform_admin_audit_logs_created
                ON app.platform_admin_audit_logs (created_at DESC);

            CREATE TABLE IF NOT EXISTS app.platform_plan_overrides (
                business_id uuid PRIMARY KEY REFERENCES app.businesses(id),
                plan text NOT NULL CHECK (plan IN ('starter', 'growth', 'enterprise')),
                status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'revoked')),
                expires_at timestamptz,
                reason text NOT NULL,
                granted_by uuid REFERENCES app.platform_admins(id),
                created_at timestamptz NOT NULL DEFAULT now(),
                updated_at timestamptz NOT NULL DEFAULT now()
            );

            CREATE TABLE IF NOT EXISTS app.user_login_events (
                id uuid PRIMARY KEY,
                user_id uuid NOT NULL REFERENCES app.users(id),
                auth_method text NOT NULL CHECK (auth_method IN ('password', 'password_mfa', 'google')),
                ip_address text,
                user_agent text,
                created_at timestamptz NOT NULL DEFAULT now()
            );
            CREATE INDEX IF NOT EXISTS ix_user_login_events_created
                ON app.user_login_events (created_at DESC);
            CREATE INDEX IF NOT EXISTS ix_user_login_events_user
                ON app.user_login_events (user_id, created_at DESC);

            -- 3. RLS on all new admin/ops tables.
            ALTER TABLE app.platform_admins ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.platform_admins FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS platform_admins_runtime ON app.platform_admins;
            CREATE POLICY platform_admins_runtime ON app.platform_admins
                FOR ALL TO {runtime}, {owner} USING (true) WITH CHECK (true);

            ALTER TABLE app.platform_admin_sessions ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.platform_admin_sessions FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS platform_admin_sessions_runtime ON app.platform_admin_sessions;
            CREATE POLICY platform_admin_sessions_runtime ON app.platform_admin_sessions
                FOR ALL TO {runtime}, {owner} USING (true) WITH CHECK (true);

            ALTER TABLE app.platform_admin_challenges ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.platform_admin_challenges FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS platform_admin_challenges_runtime ON app.platform_admin_challenges;
            CREATE POLICY platform_admin_challenges_runtime ON app.platform_admin_challenges
                FOR ALL TO {runtime}, {owner} USING (true) WITH CHECK (true);

            ALTER TABLE app.platform_admin_audit_logs ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.platform_admin_audit_logs FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS platform_admin_audit_logs_rw ON app.platform_admin_audit_logs;
            CREATE POLICY platform_admin_audit_logs_rw ON app.platform_admin_audit_logs
                FOR SELECT TO {runtime}, {owner} USING (true);
            DROP POLICY IF EXISTS platform_admin_audit_logs_ins ON app.platform_admin_audit_logs;
            CREATE POLICY platform_admin_audit_logs_ins ON app.platform_admin_audit_logs
                FOR INSERT TO {runtime}, {owner} WITH CHECK (true);

            ALTER TABLE app.platform_plan_overrides ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.platform_plan_overrides FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS platform_plan_overrides_definer ON app.platform_plan_overrides;
            CREATE POLICY platform_plan_overrides_definer ON app.platform_plan_overrides
                FOR ALL TO {owner} USING (true) WITH CHECK (true);

            ALTER TABLE app.user_login_events ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.user_login_events FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS user_login_events_definer ON app.user_login_events;
            CREATE POLICY user_login_events_definer ON app.user_login_events
                FOR ALL TO {owner} USING (true) WITH CHECK (true);

            -- Grants for runtime role (audit log is strictly append-only: SELECT + INSERT only).
            GRANT SELECT, INSERT, UPDATE ON app.platform_admins TO {runtime};
            GRANT SELECT, INSERT, UPDATE ON app.platform_admin_sessions TO {runtime};
            GRANT SELECT, INSERT, UPDATE ON app.platform_admin_challenges TO {runtime};
            GRANT SELECT, INSERT ON app.platform_admin_audit_logs TO {runtime};

            -- 4. Narrow owner-only policies for SECURITY DEFINER metadata functions
            -- (under FORCE ROW LEVEL SECURITY with NOBYPASSRLS migration owner).
            DROP POLICY IF EXISTS admin_definer_users ON app.users;
            CREATE POLICY admin_definer_users ON app.users
                FOR ALL TO {owner} USING (true) WITH CHECK (true);

            DROP POLICY IF EXISTS admin_definer_sessions ON app.sessions;
            CREATE POLICY admin_definer_sessions ON app.sessions
                FOR ALL TO {owner} USING (true) WITH CHECK (true);

            DROP POLICY IF EXISTS admin_definer_mfa_factors ON app.mfa_factors;
            CREATE POLICY admin_definer_mfa_factors ON app.mfa_factors
                FOR SELECT TO {owner} USING (true);

            DROP POLICY IF EXISTS admin_definer_google_identities ON app.google_identities;
            CREATE POLICY admin_definer_google_identities ON app.google_identities
                FOR SELECT TO {owner} USING (true);

            DROP POLICY IF EXISTS admin_definer_businesses ON app.businesses;
            CREATE POLICY admin_definer_businesses ON app.businesses
                FOR SELECT TO {owner} USING (true);

            DROP POLICY IF EXISTS admin_definer_memberships ON app.memberships;
            CREATE POLICY admin_definer_memberships ON app.memberships
                FOR SELECT TO {owner} USING (true);

            DROP POLICY IF EXISTS admin_definer_provider_connections ON app.provider_connections;
            CREATE POLICY admin_definer_provider_connections ON app.provider_connections
                FOR SELECT TO {owner} USING (true);

            DROP POLICY IF EXISTS admin_definer_quotas ON app.p4_enterprise_tenant_quotas;
            CREATE POLICY admin_definer_quotas ON app.p4_enterprise_tenant_quotas
                FOR ALL TO {owner} USING (true) WITH CHECK (true);

            DROP POLICY IF EXISTS admin_definer_email_jobs ON app.business_email_jobs;
            CREATE POLICY admin_definer_email_jobs ON app.business_email_jobs
                FOR SELECT TO {owner} USING (true);

            DROP POLICY IF EXISTS admin_definer_channel_conns ON app.workspace_channel_connections;
            CREATE POLICY admin_definer_channel_conns ON app.workspace_channel_connections
                FOR SELECT TO {owner} USING (true);

            DROP POLICY IF EXISTS admin_definer_ai_runs ON app.ai_runs;
            CREATE POLICY admin_definer_ai_runs ON app.ai_runs
                FOR SELECT TO {owner} USING (true);

            DROP POLICY IF EXISTS admin_definer_accounts_cnt ON app.accounts;
            CREATE POLICY admin_definer_accounts_cnt ON app.accounts
                FOR SELECT TO {owner} USING (true);

            DROP POLICY IF EXISTS admin_definer_journals_cnt ON app.journals;
            CREATE POLICY admin_definer_journals_cnt ON app.journals
                FOR SELECT TO {owner} USING (true);

            DROP POLICY IF EXISTS admin_definer_trade_docs_cnt ON app.trade_documents;
            CREATE POLICY admin_definer_trade_docs_cnt ON app.trade_documents
                FOR SELECT TO {owner} USING (true);

            -- 5. Narrow SECURITY DEFINER SQL functions (metadata, billing & counts ONLY).
            CREATE OR REPLACE FUNCTION app.record_user_login_event(
                p_id uuid,
                p_user_id uuid,
                p_auth_method text,
                p_ip text,
                p_user_agent text
            ) RETURNS void
                LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
                INSERT INTO app.user_login_events (id, user_id, auth_method, ip_address, user_agent)
                VALUES (p_id, p_user_id, p_auth_method, left(p_ip, 64), left(p_user_agent, 256));
            $$;

            CREATE OR REPLACE FUNCTION app.active_plan_override(p_business_id uuid)
            RETURNS jsonb
                LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
                SELECT jsonb_build_object(
                    'plan', o.plan,
                    'status', o.status,
                    'expires_at', o.expires_at,
                    'reason', o.reason
                )
                FROM app.platform_plan_overrides o
                WHERE o.business_id = p_business_id
                  AND o.status = 'active'
                  AND (o.expires_at IS NULL OR o.expires_at > now())
                LIMIT 1;
            $$;

            CREATE OR REPLACE FUNCTION app.admin_dashboard_snapshot()
            RETURNS jsonb
                LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
                WITH user_stats AS (
                    SELECT
                        count(*)::int AS total_users,
                        count(*) FILTER (WHERE verified)::int AS verified_users,
                        count(*) FILTER (WHERE suspended)::int AS suspended_users,
                        count(*) FILTER (WHERE created_at >= now() - interval '7 days')::int AS signups_7d,
                        count(*) FILTER (WHERE created_at >= now() - interval '30 days')::int AS signups_30d
                    FROM app.users
                ),
                login_stats AS (
                    SELECT
                        count(DISTINCT user_id) FILTER (WHERE last_seen_at >= now() - interval '24 hours')::int AS active_24h,
                        count(DISTINCT user_id) FILTER (WHERE last_seen_at >= now() - interval '7 days')::int AS active_7d,
                        count(DISTINCT user_id) FILTER (WHERE last_seen_at >= now() - interval '30 days')::int AS active_30d,
                        count(*) FILTER (WHERE revoked_at IS NULL AND expires_at > now())::int AS active_sessions
                    FROM app.sessions
                ),
                ws_plans AS (
                    SELECT
                        b.id,
                        COALESCE(
                            CASE WHEN o.status = 'active' AND (o.expires_at IS NULL OR o.expires_at > now()) THEN o.plan END,
                            pc.details->'snapshot'->>'plan',
                            pc.details->>'plan',
                            ob.plan,
                            'free'
                        ) AS effective_plan,
                        CASE
                            WHEN o.status = 'active' AND (o.expires_at IS NULL OR o.expires_at > now()) THEN 'comped'
                            WHEN COALESCE(pc.details->'snapshot'->>'status', '') IN ('active', 'trialing') THEN 'active'
                            WHEN ob.status IN ('paid', 'claimed') THEN 'active'
                            ELSE 'unpaid'
                        END AS effective_status
                    FROM app.businesses b
                    LEFT JOIN app.platform_plan_overrides o ON o.business_id = b.id
                    LEFT JOIN app.provider_connections pc ON pc.business_id = b.id AND pc.provider = 'stripe'
                    LEFT JOIN LATERAL (
                        SELECT plan, status
                        FROM app.onboarding_subscriptions os
                        WHERE os.business_id = b.id AND os.status IN ('paid', 'claimed')
                        ORDER BY os.created_at DESC
                        LIMIT 1
                    ) ob ON true
                ),
                ws_stats AS (
                    SELECT
                        count(*)::int AS total_workspaces,
                        count(*) FILTER (WHERE effective_status = 'active')::int AS paid_workspaces,
                        count(*) FILTER (WHERE effective_status = 'comped')::int AS comped_workspaces,
                        count(*) FILTER (WHERE effective_status = 'unpaid')::int AS unpaid_workspaces,
                        count(*) FILTER (WHERE effective_plan = 'starter' AND effective_status IN ('active','comped'))::int AS starter_count,
                        count(*) FILTER (WHERE effective_plan = 'growth' AND effective_status IN ('active','comped'))::int AS growth_count,
                        count(*) FILTER (WHERE effective_plan = 'enterprise' AND effective_status IN ('active','comped'))::int AS enterprise_count
                    FROM ws_plans
                ),
                rev_stats AS (
                    SELECT
                        COALESCE(sum(amount_paid) FILTER (WHERE status IN ('paid', 'claimed')), 0)::bigint AS total_collected_cents,
                        count(*) FILTER (WHERE status = 'pending')::int AS pending_checkouts,
                        count(*) FILTER (WHERE status IN ('paid', 'claimed'))::int AS paid_checkouts
                    FROM app.onboarding_subscriptions
                ),
                daily_signups AS (
                    SELECT
                        d::date::text AS day,
                        COALESCE(u.cnt, 0)::int AS signups,
                        COALESCE(s.rev, 0)::bigint AS revenue_cents
                    FROM generate_series(
                        date_trunc('day', now()) - interval '29 days',
                        date_trunc('day', now()),
                        interval '1 day'
                    ) AS d
                    LEFT JOIN (
                        SELECT created_at::date AS dt, count(*) AS cnt
                        FROM app.users
                        WHERE created_at >= now() - interval '30 days'
                        GROUP BY 1
                    ) u ON u.dt = d::date
                    LEFT JOIN (
                        SELECT created_at::date AS dt, sum(COALESCE(amount_paid, 0)) AS rev
                        FROM app.onboarding_subscriptions
                        WHERE status IN ('paid', 'claimed') AND created_at >= now() - interval '30 days'
                        GROUP BY 1
                    ) s ON s.dt = d::date
                    ORDER BY d::date ASC
                ),
                recent_logins AS (
                    SELECT
                        le.id::text AS id,
                        le.user_id::text AS user_id,
                        u.email AS email,
                        le.auth_method AS auth_method,
                        le.ip_address AS ip_address,
                        le.created_at AS created_at
                    FROM app.user_login_events le
                    JOIN app.users u ON u.id = le.user_id
                    ORDER BY le.created_at DESC
                    LIMIT 12
                ),
                recent_subs AS (
                    SELECT
                        os.checkout_session_id AS id,
                        u.email AS user_email,
                        b.name AS workspace_name,
                        os.plan AS plan,
                        os.status AS status,
                        os.amount_paid AS amount_paid,
                        COALESCE(os.currency, 'usd') AS currency,
                        os.created_at AS created_at
                    FROM app.onboarding_subscriptions os
                    JOIN app.users u ON u.id = os.user_id
                    LEFT JOIN app.businesses b ON b.id = os.business_id
                    ORDER BY os.created_at DESC
                    LIMIT 10
                )
                SELECT jsonb_build_object(
                    'users', to_jsonb(user_stats),
                    'logins', to_jsonb(login_stats),
                    'workspaces', to_jsonb(ws_stats),
                    'revenue', to_jsonb(rev_stats),
                    'daily_trend', COALESCE((SELECT jsonb_agg(to_jsonb(daily_signups)) FROM daily_signups), '[]'::jsonb),
                    'recent_logins', COALESCE((SELECT jsonb_agg(to_jsonb(recent_logins)) FROM recent_logins), '[]'::jsonb),
                    'recent_subscriptions', COALESCE((SELECT jsonb_agg(to_jsonb(recent_subs)) FROM recent_subs), '[]'::jsonb)
                )
                FROM user_stats, login_stats, ws_stats, rev_stats;
            $$;

            CREATE OR REPLACE FUNCTION app.admin_list_users(
                p_search text DEFAULT '',
                p_status text DEFAULT 'all',
                p_limit int DEFAULT 50,
                p_offset int DEFAULT 0
            ) RETURNS jsonb
                LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
                WITH base AS (
                    SELECT
                        u.id,
                        u.email,
                        u.verified,
                        u.suspended,
                        u.preferred_locale,
                        u.created_at,
                        COALESCE(mf.verified, false) AS mfa_enabled,
                        (gi.user_id IS NOT NULL) AS google_linked,
                        COALESCE(sess.active_sessions, 0)::int AS active_sessions,
                        GREATEST(sess.last_seen_at, le.last_login_at) AS last_login_at,
                        COALESCE(le.login_count, 0)::int AS login_count,
                        COALESCE(mem.workspace_count, 0)::int AS workspace_count,
                        COALESCE(mem.workspace_names, '[]'::jsonb) AS workspaces
                    FROM app.users u
                    LEFT JOIN app.mfa_factors mf ON mf.user_id = u.id
                    LEFT JOIN app.google_identities gi ON gi.user_id = u.id
                    LEFT JOIN LATERAL (
                        SELECT
                            count(*) FILTER (WHERE revoked_at IS NULL AND expires_at > now()) AS active_sessions,
                            max(last_seen_at) AS last_seen_at
                        FROM app.sessions s
                        WHERE s.user_id = u.id
                    ) sess ON true
                    LEFT JOIN LATERAL (
                        SELECT count(*) AS login_count, max(created_at) AS last_login_at
                        FROM app.user_login_events e
                        WHERE e.user_id = u.id
                    ) le ON true
                    LEFT JOIN LATERAL (
                        SELECT
                            count(*) AS workspace_count,
                            jsonb_agg(jsonb_build_object('id', b.id::text, 'name', b.name, 'role', m.role)) AS workspace_names
                        FROM app.memberships m
                        JOIN app.businesses b ON b.id = m.business_id
                        WHERE m.user_id = u.id AND m.active
                    ) mem ON true
                    WHERE (COALESCE(p_search, '') = '' OR u.email ILIKE '%' || p_search || '%')
                      AND (
                          COALESCE(p_status, 'all') = 'all'
                          OR (p_status = 'verified' AND u.verified AND NOT u.suspended)
                          OR (p_status = 'unverified' AND NOT u.verified)
                          OR (p_status = 'suspended' AND u.suspended)
                          OR (p_status = 'mfa' AND COALESCE(mf.verified, false))
                      )
                ),
                paged AS (
                    SELECT *
                    FROM base
                    ORDER BY last_login_at DESC NULLS LAST, created_at DESC
                    LIMIT GREATEST(1, LEAST(p_limit, 200))
                    OFFSET GREATEST(0, p_offset)
                )
                SELECT jsonb_build_object(
                    'total', (SELECT count(*)::int FROM base),
                    'items', COALESCE((SELECT jsonb_agg(to_jsonb(paged)) FROM paged), '[]'::jsonb)
                );
            $$;

            CREATE OR REPLACE FUNCTION app.admin_user_detail(p_user_id uuid)
            RETURNS jsonb
                LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
                SELECT jsonb_build_object(
                    'id', u.id::text,
                    'email', u.email,
                    'verified', u.verified,
                    'suspended', u.suspended,
                    'preferred_locale', u.preferred_locale,
                    'created_at', u.created_at,
                    'mfa_enabled', COALESCE(mf.verified, false),
                    'google_linked', (gi.user_id IS NOT NULL),
                    'sessions', COALESCE((
                        SELECT jsonb_agg(jsonb_build_object(
                            'id', s.id::text,
                            'mfa', s.mfa,
                            'last_seen_at', s.last_seen_at,
                            'expires_at', s.expires_at,
                            'revoked_at', s.revoked_at,
                            'active', (s.revoked_at IS NULL AND s.expires_at > now())
                        ) ORDER BY s.last_seen_at DESC)
                        FROM app.sessions s
                        WHERE s.user_id = u.id
                    ), '[]'::jsonb),
                    'login_events', COALESCE((
                        SELECT jsonb_agg(jsonb_build_object(
                            'id', e.id::text,
                            'auth_method', e.auth_method,
                            'ip_address', e.ip_address,
                            'user_agent', e.user_agent,
                            'created_at', e.created_at
                        ) ORDER BY e.created_at DESC)
                        FROM (
                            SELECT * FROM app.user_login_events
                            WHERE user_id = u.id
                            ORDER BY created_at DESC
                            LIMIT 30
                        ) e
                    ), '[]'::jsonb),
                    'workspaces', COALESCE((
                        SELECT jsonb_agg(jsonb_build_object(
                            'business_id', b.id::text,
                            'name', b.name,
                            'currency', b.currency,
                            'jurisdiction', b.jurisdiction,
                            'role', m.role,
                            'active', m.active,
                            'plan', COALESCE(
                                CASE WHEN ov.status = 'active' AND (ov.expires_at IS NULL OR ov.expires_at > now()) THEN ov.plan END,
                                pc.details->'snapshot'->>'plan',
                                pc.details->>'plan',
                                ob.plan,
                                'free'
                            ),
                            'plan_status', CASE
                                WHEN ov.status = 'active' AND (ov.expires_at IS NULL OR ov.expires_at > now()) THEN 'comped'
                                WHEN COALESCE(pc.details->'snapshot'->>'status', '') IN ('active', 'trialing') THEN pc.details->'snapshot'->>'status'
                                WHEN ob.status IN ('paid', 'claimed') THEN 'active'
                                ELSE 'unpaid'
                            END
                        ) ORDER BY b.created_at DESC)
                        FROM app.memberships m
                        JOIN app.businesses b ON b.id = m.business_id
                        LEFT JOIN app.platform_plan_overrides ov ON ov.business_id = b.id
                        LEFT JOIN app.provider_connections pc ON pc.business_id = b.id AND pc.provider = 'stripe'
                        LEFT JOIN LATERAL (
                            SELECT plan, status FROM app.onboarding_subscriptions os
                            WHERE os.business_id = b.id AND os.status IN ('paid', 'claimed')
                            ORDER BY os.created_at DESC LIMIT 1
                        ) ob ON true
                        WHERE m.user_id = u.id
                    ), '[]'::jsonb)
                )
                FROM app.users u
                LEFT JOIN app.mfa_factors mf ON mf.user_id = u.id
                LEFT JOIN app.google_identities gi ON gi.user_id = u.id
                WHERE u.id = p_user_id;
            $$;

            CREATE OR REPLACE FUNCTION app.admin_set_user_suspended(p_user_id uuid, p_suspended boolean)
            RETURNS boolean
                LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
            DECLARE
                affected int;
            BEGIN
                UPDATE app.users
                SET suspended = p_suspended,
                    password_version = CASE WHEN p_suspended THEN password_version + 1 ELSE password_version END
                WHERE id = p_user_id;
                GET DIAGNOSTICS affected = ROW_COUNT;
                IF p_suspended AND affected > 0 THEN
                    UPDATE app.sessions
                    SET revoked_at = COALESCE(revoked_at, now())
                    WHERE user_id = p_user_id AND revoked_at IS NULL;
                END IF;
                RETURN affected > 0;
            END;
            $$;

            CREATE OR REPLACE FUNCTION app.admin_revoke_user_sessions(p_user_id uuid)
            RETURNS int
                LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
            DECLARE
                affected int;
            BEGIN
                UPDATE app.sessions
                SET revoked_at = now()
                WHERE user_id = p_user_id AND revoked_at IS NULL;
                GET DIAGNOSTICS affected = ROW_COUNT;
                RETURN affected;
            END;
            $$;

            CREATE OR REPLACE FUNCTION app.admin_verify_user_email(p_user_id uuid)
            RETURNS boolean
                LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
            DECLARE
                affected int;
            BEGIN
                UPDATE app.users
                SET verified = true, verification_blocked_until = NULL
                WHERE id = p_user_id;
                GET DIAGNOSTICS affected = ROW_COUNT;
                RETURN affected > 0;
            END;
            $$;

            CREATE OR REPLACE FUNCTION app.admin_list_workspaces(
                p_search text DEFAULT '',
                p_plan text DEFAULT 'all',
                p_limit int DEFAULT 50,
                p_offset int DEFAULT 0
            ) RETURNS jsonb
                LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
                WITH base AS (
                    SELECT
                        b.id,
                        b.name,
                        b.currency,
                        b.timezone,
                        b.basis,
                        b.jurisdiction,
                        b.created_at,
                        COALESCE(ow.owner_email, '') AS owner_email,
                        COALESCE(mc.member_count, 0)::int AS member_count,
                        COALESCE(
                            CASE WHEN ov.status = 'active' AND (ov.expires_at IS NULL OR ov.expires_at > now()) THEN ov.plan END,
                            pc.details->'snapshot'->>'plan',
                            pc.details->>'plan',
                            ob.plan,
                            'free'
                        ) AS plan,
                        CASE
                            WHEN ov.status = 'active' AND (ov.expires_at IS NULL OR ov.expires_at > now()) THEN 'comped'
                            WHEN COALESCE(pc.details->'snapshot'->>'status', '') IN ('active', 'trialing', 'past_due', 'canceled') THEN pc.details->'snapshot'->>'status'
                            WHEN ob.status IN ('paid', 'claimed') THEN 'active'
                            ELSE 'unpaid'
                        END AS plan_status,
                        ob.amount_paid AS last_amount_paid,
                        COALESCE(ob.currency, pc.details->'snapshot'->>'currency', 'usd') AS billing_currency,
                        COALESCE(q.ai_spend_mtd_usd, 0)::numeric(14,4) AS ai_spend_mtd_usd,
                        COALESCE(q.monthly_ai_budget_usd, 500)::numeric(14,4) AS monthly_ai_budget_usd
                    FROM app.businesses b
                    LEFT JOIN LATERAL (
                        SELECT u.email AS owner_email
                        FROM app.memberships m
                        JOIN app.users u ON u.id = m.user_id
                        WHERE m.business_id = b.id AND m.role = 'owner' AND m.active
                        ORDER BY u.created_at ASC
                        LIMIT 1
                    ) ow ON true
                    LEFT JOIN LATERAL (
                        SELECT count(*) AS member_count
                        FROM app.memberships m
                        WHERE m.business_id = b.id AND m.active
                    ) mc ON true
                    LEFT JOIN app.platform_plan_overrides ov ON ov.business_id = b.id
                    LEFT JOIN app.provider_connections pc ON pc.business_id = b.id AND pc.provider = 'stripe'
                    LEFT JOIN LATERAL (
                        SELECT plan, status, amount_paid, currency
                        FROM app.onboarding_subscriptions os
                        WHERE os.business_id = b.id AND os.status IN ('paid', 'claimed')
                        ORDER BY os.created_at DESC
                        LIMIT 1
                    ) ob ON true
                    LEFT JOIN app.p4_enterprise_tenant_quotas q ON q.business_id = b.id
                    WHERE (
                        COALESCE(p_search, '') = ''
                        OR b.name ILIKE '%' || p_search || '%'
                        OR COALESCE(ow.owner_email, '') ILIKE '%' || p_search || '%'
                    )
                ),
                filtered AS (
                    SELECT * FROM base
                    WHERE COALESCE(p_plan, 'all') = 'all'
                       OR (p_plan = 'paid' AND plan_status IN ('active', 'trialing', 'comped'))
                       OR (p_plan = 'unpaid' AND plan_status = 'unpaid')
                       OR (plan = p_plan)
                ),
                paged AS (
                    SELECT * FROM filtered
                    ORDER BY created_at DESC
                    LIMIT GREATEST(1, LEAST(p_limit, 200))
                    OFFSET GREATEST(0, p_offset)
                )
                SELECT jsonb_build_object(
                    'total', (SELECT count(*)::int FROM filtered),
                    'items', COALESCE((SELECT jsonb_agg(to_jsonb(paged)) FROM paged), '[]'::jsonb)
                );
            $$;

            CREATE OR REPLACE FUNCTION app.admin_workspace_detail(p_business_id uuid)
            RETURNS jsonb
                LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
                SELECT jsonb_build_object(
                    'id', b.id::text,
                    'name', b.name,
                    'currency', b.currency,
                    'timezone', b.timezone,
                    'basis', b.basis,
                    'fiscal_month', b.fiscal_month,
                    'jurisdiction', b.jurisdiction,
                    'created_at', b.created_at,
                    'members', COALESCE((
                        SELECT jsonb_agg(jsonb_build_object(
                            'user_id', u.id::text,
                            'email', u.email,
                            'role', m.role,
                            'can_post', m.can_post,
                            'can_invite', m.can_invite,
                            'active', m.active,
                            'verified', u.verified,
                            'suspended', u.suspended
                        ) ORDER BY m.role, u.email)
                        FROM app.memberships m
                        JOIN app.users u ON u.id = m.user_id
                        WHERE m.business_id = b.id
                    ), '[]'::jsonb),
                    'stripe_billing', CASE
                        WHEN pc.business_id IS NULL THEN NULL
                        ELSE jsonb_build_object(
                            'plan', COALESCE(pc.details->'snapshot'->>'plan', pc.details->>'plan'),
                            'status', pc.details->'snapshot'->>'status',
                            'paid_access', COALESCE((pc.details->'snapshot'->>'paid_access')::boolean, false),
                            'subscription_id', COALESCE(pc.details->'snapshot'->>'subscription_id', pc.details->>'subscription_id'),
                            'current_period_end', pc.details->'snapshot'->>'current_period_end',
                            'latest_invoice_url', pc.details->'snapshot'->>'latest_invoice_url',
                            'latest_invoice_pdf', pc.details->'snapshot'->>'latest_invoice_pdf'
                        )
                    END,
                    'plan_override', CASE
                        WHEN ov.business_id IS NULL THEN NULL
                        ELSE jsonb_build_object(
                            'plan', ov.plan,
                            'status', ov.status,
                            'expires_at', ov.expires_at,
                            'reason', ov.reason,
                            'updated_at', ov.updated_at
                        )
                    END,
                    'onboarding_subscriptions', COALESCE((
                        SELECT jsonb_agg(jsonb_build_object(
                            'checkout_session_id', os.checkout_session_id,
                            'plan', os.plan,
                            'status', os.status,
                            'amount_paid', os.amount_paid,
                            'currency', os.currency,
                            'invoice_url', os.invoice_url,
                            'invoice_pdf', os.invoice_pdf,
                            'created_at', os.created_at
                        ) ORDER BY os.created_at DESC)
                        FROM app.onboarding_subscriptions os
                        WHERE os.business_id = b.id
                    ), '[]'::jsonb),
                    'quotas', CASE
                        WHEN q.business_id IS NULL THEN jsonb_build_object(
                            'service_tier', 'starter',
                            'daily_page_quota', 50000,
                            'monthly_ai_budget_usd', 500.0,
                            'storage_quota_gb', 250,
                            'ai_spend_mtd_usd', 0.0,
                            'storage_used_mb', 0.0,
                            'pages_ingested_today', 0,
                            'incident_state', 'healthy'
                        )
                        ELSE jsonb_build_object(
                            'service_tier', q.service_tier,
                            'daily_page_quota', q.daily_page_quota,
                            'monthly_ai_budget_usd', q.monthly_ai_budget_usd,
                            'storage_quota_gb', q.storage_quota_gb,
                            'ai_spend_mtd_usd', q.ai_spend_mtd_usd,
                            'storage_used_mb', q.storage_used_mb,
                            'pages_ingested_today', q.pages_ingested_today,
                            'incident_state', q.incident_state
                        )
                    END,
                    'activity_counts', jsonb_build_object(
                        'accounts', (SELECT count(*)::int FROM app.accounts a WHERE a.business_id = b.id),
                        'journals', (SELECT count(*)::int FROM app.journals j WHERE j.business_id = b.id),
                        'documents', (SELECT count(*)::int FROM app.trade_documents td WHERE td.business_id = b.id),
                        'ai_runs', (SELECT count(*)::int FROM app.ai_runs ar WHERE ar.business_id = b.id)
                    )
                )
                FROM app.businesses b
                LEFT JOIN app.provider_connections pc ON pc.business_id = b.id AND pc.provider = 'stripe'
                LEFT JOIN app.platform_plan_overrides ov ON ov.business_id = b.id
                LEFT JOIN app.p4_enterprise_tenant_quotas q ON q.business_id = b.id
                WHERE b.id = p_business_id;
            $$;

            CREATE OR REPLACE FUNCTION app.admin_upsert_plan_override(
                p_business_id uuid,
                p_plan text,
                p_status text,
                p_expires_at timestamptz,
                p_reason text,
                p_admin_id uuid
            ) RETURNS jsonb
                LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
            DECLARE
                exists_biz boolean;
            BEGIN
                SELECT EXISTS(SELECT 1 FROM app.businesses WHERE id = p_business_id) INTO exists_biz;
                IF NOT exists_biz THEN
                    RETURN NULL;
                END IF;
                INSERT INTO app.platform_plan_overrides (
                    business_id, plan, status, expires_at, reason, granted_by, updated_at
                )
                VALUES (
                    p_business_id, p_plan, p_status, p_expires_at, p_reason, p_admin_id, now()
                )
                ON CONFLICT (business_id) DO UPDATE SET
                    plan = EXCLUDED.plan,
                    status = EXCLUDED.status,
                    expires_at = EXCLUDED.expires_at,
                    reason = EXCLUDED.reason,
                    granted_by = EXCLUDED.granted_by,
                    updated_at = now();
                RETURN jsonb_build_object(
                    'business_id', p_business_id::text,
                    'plan', p_plan,
                    'status', p_status,
                    'expires_at', p_expires_at,
                    'reason', p_reason
                );
            END;
            $$;

            CREATE OR REPLACE FUNCTION app.admin_update_workspace_quotas(
                p_business_id uuid,
                p_daily_pages int,
                p_monthly_ai numeric,
                p_storage_gb int,
                p_service_tier text
            ) RETURNS jsonb
                LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
            DECLARE
                owner_uid uuid;
            BEGIN
                SELECT m.user_id INTO owner_uid
                FROM app.memberships m
                WHERE m.business_id = p_business_id AND m.active
                ORDER BY (m.role = 'owner') DESC
                LIMIT 1;

                IF owner_uid IS NULL THEN
                    SELECT id INTO owner_uid FROM app.users ORDER BY created_at ASC LIMIT 1;
                END IF;
                IF owner_uid IS NULL THEN
                    RETURN NULL;
                END IF;

                INSERT INTO app.p4_enterprise_tenant_quotas (
                    business_id, service_tier, daily_page_quota, monthly_ai_budget_usd,
                    storage_quota_gb, actor, updated_at
                )
                VALUES (
                    p_business_id, p_service_tier, p_daily_pages, p_monthly_ai,
                    p_storage_gb, owner_uid, now()
                )
                ON CONFLICT (business_id) DO UPDATE SET
                    service_tier = EXCLUDED.service_tier,
                    daily_page_quota = EXCLUDED.daily_page_quota,
                    monthly_ai_budget_usd = EXCLUDED.monthly_ai_budget_usd,
                    storage_quota_gb = EXCLUDED.storage_quota_gb,
                    updated_at = now();

                RETURN jsonb_build_object(
                    'business_id', p_business_id::text,
                    'service_tier', p_service_tier,
                    'daily_page_quota', p_daily_pages,
                    'monthly_ai_budget_usd', p_monthly_ai,
                    'storage_quota_gb', p_storage_gb
                );
            END;
            $$;

            CREATE OR REPLACE FUNCTION app.admin_list_subscriptions(
                p_plan text DEFAULT 'all',
                p_status text DEFAULT 'all',
                p_limit int DEFAULT 50,
                p_offset int DEFAULT 0
            ) RETURNS jsonb
                LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
                WITH unified AS (
                    SELECT
                        os.checkout_session_id AS id,
                        'stripe_checkout'::text AS source,
                        os.user_id::text AS user_id,
                        u.email AS user_email,
                        os.business_id::text AS business_id,
                        COALESCE(b.name, '(Pending workspace)') AS workspace_name,
                        os.plan AS plan,
                        os.status AS status,
                        COALESCE(os.amount_paid, 0)::bigint AS amount_paid_cents,
                        COALESCE(os.currency, 'usd') AS currency,
                        os.stripe_subscription_id AS subscription_id,
                        os.invoice_url AS invoice_url,
                        os.invoice_pdf AS invoice_pdf,
                        os.created_at AS created_at
                    FROM app.onboarding_subscriptions os
                    JOIN app.users u ON u.id = os.user_id
                    LEFT JOIN app.businesses b ON b.id = os.business_id
                    UNION ALL
                    SELECT
                        'override:' || ov.business_id::text AS id,
                        'admin_override'::text AS source,
                        NULL::text AS user_id,
                        COALESCE((
                            SELECT u2.email
                            FROM app.memberships m2
                            JOIN app.users u2 ON u2.id = m2.user_id
                            WHERE m2.business_id = ov.business_id AND m2.role = 'owner' AND m2.active
                            LIMIT 1
                        ), '') AS user_email,
                        ov.business_id::text AS business_id,
                        b.name AS workspace_name,
                        ov.plan AS plan,
                        CASE WHEN ov.status = 'active' THEN 'comped' ELSE 'canceled' END AS status,
                        0::bigint AS amount_paid_cents,
                        'usd'::text AS currency,
                        NULL::text AS subscription_id,
                        NULL::text AS invoice_url,
                        NULL::text AS invoice_pdf,
                        ov.updated_at AS created_at
                    FROM app.platform_plan_overrides ov
                    JOIN app.businesses b ON b.id = ov.business_id
                ),
                filtered AS (
                    SELECT * FROM unified
                    WHERE (COALESCE(p_plan, 'all') = 'all' OR plan = p_plan)
                      AND (COALESCE(p_status, 'all') = 'all' OR status = p_status)
                ),
                paged AS (
                    SELECT * FROM filtered
                    ORDER BY created_at DESC
                    LIMIT GREATEST(1, LEAST(p_limit, 200))
                    OFFSET GREATEST(0, p_offset)
                ),
                summary AS (
                    SELECT
                        COALESCE(sum(amount_paid_cents) FILTER (WHERE status IN ('paid', 'claimed')), 0)::bigint AS total_collected_cents,
                        count(*) FILTER (WHERE status IN ('paid', 'claimed', 'active'))::int AS active_paid_count,
                        count(*) FILTER (WHERE status = 'comped')::int AS comped_count,
                        count(*) FILTER (WHERE status = 'pending')::int AS pending_count,
                        count(*) FILTER (WHERE status IN ('canceled', 'expired'))::int AS canceled_count
                    FROM unified
                )
                SELECT jsonb_build_object(
                    'total', (SELECT count(*)::int FROM filtered),
                    'summary', (SELECT to_jsonb(summary) FROM summary),
                    'items', COALESCE((SELECT jsonb_agg(to_jsonb(paged)) FROM paged), '[]'::jsonb)
                );
            $$;

            CREATE OR REPLACE FUNCTION app.admin_system_health()
            RETURNS jsonb
                LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
                WITH jobs AS (
                    SELECT
                        count(*) FILTER (WHERE state = 'queued')::int AS queued,
                        count(*) FILTER (WHERE state = 'running')::int AS running,
                        count(*) FILTER (WHERE state = 'succeeded')::int AS succeeded,
                        count(*) FILTER (WHERE state = 'failed')::int AS failed,
                        count(*) FILTER (WHERE state = 'dead_letter')::int AS dead_letter
                    FROM app.background_jobs
                ),
                recent_failed_jobs AS (
                    SELECT
                        j.id::text AS id,
                        b.name AS workspace_name,
                        j.kind AS kind,
                        j.state AS state,
                        j.attempts AS attempts,
                        COALESCE(j.error_detail->>'code', j.error_detail->>'type', 'error') AS error_code,
                        j.updated_at AS updated_at
                    FROM app.background_jobs j
                    LEFT JOIN app.businesses b ON b.id = j.business_id
                    WHERE j.state IN ('failed', 'dead_letter')
                    ORDER BY j.updated_at DESC
                    LIMIT 15
                ),
                emails AS (
                    SELECT
                        count(*) FILTER (WHERE state = 'queued')::int AS queued,
                        count(*) FILTER (WHERE state = 'sent')::int AS sent,
                        count(*) FILTER (WHERE state = 'failed')::int AS failed,
                        count(*) FILTER (WHERE state = 'suppressed')::int AS suppressed
                    FROM app.business_email_jobs
                ),
                channels AS (
                    SELECT
                        count(*)::int AS configured_workspaces,
                        count(*) FILTER (WHERE COALESCE(default_whatsapp_recipient, '') <> '')::int AS whatsapp_configured,
                        count(*) FILTER (WHERE COALESCE(default_slack_channel, '') <> '')::int AS slack_configured
                    FROM app.workspace_channel_connections
                ),
                ai_leaders AS (
                    SELECT
                        b.id::text AS business_id,
                        b.name AS workspace_name,
                        q.service_tier AS service_tier,
                        q.ai_spend_mtd_usd AS ai_spend_mtd_usd,
                        q.monthly_ai_budget_usd AS monthly_ai_budget_usd,
                        q.pages_ingested_today AS pages_ingested_today,
                        q.daily_page_quota AS daily_page_quota,
                        q.incident_state AS incident_state
                    FROM app.p4_enterprise_tenant_quotas q
                    JOIN app.businesses b ON b.id = q.business_id
                    ORDER BY q.ai_spend_mtd_usd DESC, q.pages_ingested_today DESC
                    LIMIT 15
                )
                SELECT jsonb_build_object(
                    'background_jobs', to_jsonb(jobs),
                    'recent_failed_jobs', COALESCE((SELECT jsonb_agg(to_jsonb(recent_failed_jobs)) FROM recent_failed_jobs), '[]'::jsonb),
                    'email_outbox', to_jsonb(emails),
                    'channels', to_jsonb(channels),
                    'ai_usage_leaders', COALESCE((SELECT jsonb_agg(to_jsonb(ai_leaders)) FROM ai_leaders), '[]'::jsonb),
                    'total_ai_runs_30d', (SELECT count(*)::int FROM app.ai_runs WHERE created_at >= now() - interval '30 days')
                )
                FROM jobs, emails, channels;
            $$;

            GRANT EXECUTE ON FUNCTION app.record_user_login_event(uuid, uuid, text, text, text) TO {runtime};
            GRANT EXECUTE ON FUNCTION app.active_plan_override(uuid) TO {runtime};
            GRANT EXECUTE ON FUNCTION app.admin_dashboard_snapshot() TO {runtime};
            GRANT EXECUTE ON FUNCTION app.admin_list_users(text, text, int, int) TO {runtime};
            GRANT EXECUTE ON FUNCTION app.admin_user_detail(uuid) TO {runtime};
            GRANT EXECUTE ON FUNCTION app.admin_set_user_suspended(uuid, boolean) TO {runtime};
            GRANT EXECUTE ON FUNCTION app.admin_revoke_user_sessions(uuid) TO {runtime};
            GRANT EXECUTE ON FUNCTION app.admin_verify_user_email(uuid) TO {runtime};
            GRANT EXECUTE ON FUNCTION app.admin_list_workspaces(text, text, int, int) TO {runtime};
            GRANT EXECUTE ON FUNCTION app.admin_workspace_detail(uuid) TO {runtime};
            GRANT EXECUTE ON FUNCTION app.admin_upsert_plan_override(uuid, text, text, timestamptz, text, uuid) TO {runtime};
            GRANT EXECUTE ON FUNCTION app.admin_update_workspace_quotas(uuid, int, numeric, int, text) TO {runtime};
            GRANT EXECUTE ON FUNCTION app.admin_list_subscriptions(text, text, int, int) TO {runtime};
            GRANT EXECUTE ON FUNCTION app.admin_system_health() TO {runtime};
            """
        )
    )


def downgrade() -> None:
    op.execute(
        text(
            """
            DROP FUNCTION IF EXISTS app.admin_system_health();
            DROP FUNCTION IF EXISTS app.admin_list_subscriptions(text, text, int, int);
            DROP FUNCTION IF EXISTS app.admin_update_workspace_quotas(uuid, int, numeric, int, text);
            DROP FUNCTION IF EXISTS app.admin_upsert_plan_override(uuid, text, text, timestamptz, text, uuid);
            DROP FUNCTION IF EXISTS app.admin_workspace_detail(uuid);
            DROP FUNCTION IF EXISTS app.admin_list_workspaces(text, text, int, int);
            DROP FUNCTION IF EXISTS app.admin_verify_user_email(uuid);
            DROP FUNCTION IF EXISTS app.admin_revoke_user_sessions(uuid);
            DROP FUNCTION IF EXISTS app.admin_set_user_suspended(uuid, boolean);
            DROP FUNCTION IF EXISTS app.admin_user_detail(uuid);
            DROP FUNCTION IF EXISTS app.admin_list_users(text, text, int, int);
            DROP FUNCTION IF EXISTS app.admin_dashboard_snapshot();
            DROP FUNCTION IF EXISTS app.active_plan_override(uuid);
            DROP FUNCTION IF EXISTS app.record_user_login_event(uuid, uuid, text, text, text);

            DROP POLICY IF EXISTS admin_definer_trade_docs_cnt ON app.trade_documents;
            DROP POLICY IF EXISTS admin_definer_journals_cnt ON app.journals;
            DROP POLICY IF EXISTS admin_definer_accounts_cnt ON app.accounts;
            DROP POLICY IF EXISTS admin_definer_ai_runs ON app.ai_runs;
            DROP POLICY IF EXISTS admin_definer_channel_conns ON app.workspace_channel_connections;
            DROP POLICY IF EXISTS admin_definer_email_jobs ON app.business_email_jobs;
            DROP POLICY IF EXISTS admin_definer_quotas ON app.p4_enterprise_tenant_quotas;
            DROP POLICY IF EXISTS admin_definer_provider_connections ON app.provider_connections;
            DROP POLICY IF EXISTS admin_definer_memberships ON app.memberships;
            DROP POLICY IF EXISTS admin_definer_businesses ON app.businesses;
            DROP POLICY IF EXISTS admin_definer_google_identities ON app.google_identities;
            DROP POLICY IF EXISTS admin_definer_mfa_factors ON app.mfa_factors;
            DROP POLICY IF EXISTS admin_definer_sessions ON app.sessions;
            DROP POLICY IF EXISTS admin_definer_users ON app.users;

            DROP TABLE IF EXISTS app.user_login_events;
            DROP TABLE IF EXISTS app.platform_plan_overrides;
            DROP TABLE IF EXISTS app.platform_admin_audit_logs;
            DROP TABLE IF EXISTS app.platform_admin_challenges;
            DROP TABLE IF EXISTS app.platform_admin_sessions;
            DROP TABLE IF EXISTS app.platform_admins;
            """
        )
    )
