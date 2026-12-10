# ruff: noqa: E501
"""Add platform_error_logs table and RLS-safe admin error capture/query functions."""

from alembic import op
from sqlalchemy import text

revision = "0067"
down_revision = "0066"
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
            CREATE TABLE IF NOT EXISTS app.platform_error_logs (
                id uuid PRIMARY KEY,
                request_id text,
                severity text NOT NULL CHECK (severity IN ('error', 'warning')),
                status_code integer NOT NULL,
                error_code text NOT NULL,
                error_type text NOT NULL,
                message text NOT NULL,
                feature text NOT NULL,
                method text NOT NULL,
                path text NOT NULL,
                user_id uuid,
                user_email text,
                business_id uuid,
                workspace_name text,
                source_file text,
                source_line integer,
                source_function text,
                code_line text,
                traceback_text text,
                details jsonb NOT NULL DEFAULT '{{}}'::jsonb,
                resolved boolean NOT NULL DEFAULT false,
                resolved_at timestamptz,
                resolved_by uuid REFERENCES app.platform_admins(id),
                created_at timestamptz NOT NULL DEFAULT now()
            );

            CREATE INDEX IF NOT EXISTS ix_platform_error_logs_created
                ON app.platform_error_logs (created_at DESC);
            CREATE INDEX IF NOT EXISTS ix_platform_error_logs_open
                ON app.platform_error_logs (resolved, severity, created_at DESC);
            CREATE INDEX IF NOT EXISTS ix_platform_error_logs_request_id
                ON app.platform_error_logs (request_id)
                WHERE request_id IS NOT NULL;
            CREATE INDEX IF NOT EXISTS ix_platform_error_logs_feature
                ON app.platform_error_logs (feature, created_at DESC);

            ALTER TABLE app.platform_error_logs ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.platform_error_logs FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS platform_error_logs_definer ON app.platform_error_logs;
            CREATE POLICY platform_error_logs_definer ON app.platform_error_logs
                FOR ALL TO {owner} USING (true) WITH CHECK (true);

            CREATE OR REPLACE FUNCTION app.record_platform_error(
                p_id uuid,
                p_request_id text,
                p_severity text,
                p_status_code integer,
                p_error_code text,
                p_error_type text,
                p_message text,
                p_feature text,
                p_method text,
                p_path text,
                p_user_id uuid,
                p_user_email text,
                p_business_id uuid,
                p_source_file text,
                p_source_line integer,
                p_source_function text,
                p_code_line text,
                p_traceback_text text,
                p_details jsonb
            ) RETURNS void
                LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
            DECLARE
                resolved_email text := NULLIF(trim(COALESCE(p_user_email, '')), '');
                resolved_ws text := NULL;
            BEGIN
                IF resolved_email IS NULL AND p_user_id IS NOT NULL THEN
                    SELECT u.email INTO resolved_email
                    FROM app.users u
                    WHERE u.id = p_user_id
                    LIMIT 1;
                END IF;
                IF p_business_id IS NOT NULL THEN
                    SELECT b.name INTO resolved_ws
                    FROM app.businesses b
                    WHERE b.id = p_business_id
                    LIMIT 1;
                END IF;
                INSERT INTO app.platform_error_logs (
                    id, request_id, severity, status_code, error_code, error_type,
                    message, feature, method, path, user_id, user_email,
                    business_id, workspace_name, source_file, source_line,
                    source_function, code_line, traceback_text, details
                )
                VALUES (
                    p_id,
                    left(COALESCE(p_request_id, ''), 64),
                    CASE WHEN p_severity = 'warning' THEN 'warning' ELSE 'error' END,
                    p_status_code,
                    left(COALESCE(p_error_code, 'ERR_INTERNAL'), 80),
                    left(COALESCE(p_error_type, 'Exception'), 120),
                    left(COALESCE(p_message, 'Unexpected error'), 1200),
                    left(COALESCE(p_feature, 'General'), 80),
                    left(COALESCE(p_method, 'GET'), 16),
                    left(COALESCE(p_path, '/'), 320),
                    p_user_id,
                    left(resolved_email, 254),
                    p_business_id,
                    left(resolved_ws, 160),
                    left(p_source_file, 260),
                    p_source_line,
                    left(p_source_function, 120),
                    left(p_code_line, 400),
                    left(p_traceback_text, 12000),
                    COALESCE(p_details, '{{}}'::jsonb)
                );
            END;
            $$;

            CREATE OR REPLACE FUNCTION app.admin_list_error_logs(
                p_search text DEFAULT '',
                p_severity text DEFAULT 'all',
                p_feature text DEFAULT 'all',
                p_resolved text DEFAULT 'open',
                p_limit int DEFAULT 60,
                p_offset int DEFAULT 0
            ) RETURNS jsonb
                LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
                WITH filtered AS (
                    SELECT
                        e.id,
                        e.request_id,
                        e.severity,
                        e.status_code,
                        e.error_code,
                        e.error_type,
                        e.message,
                        e.feature,
                        e.method,
                        e.path,
                        e.user_id,
                        e.user_email,
                        e.business_id,
                        e.workspace_name,
                        e.source_file,
                        e.source_line,
                        e.source_function,
                        e.code_line,
                        e.resolved,
                        e.resolved_at,
                        e.created_at
                    FROM app.platform_error_logs e
                    WHERE (
                        COALESCE(p_search, '') = ''
                        OR e.message ILIKE '%' || p_search || '%'
                        OR e.error_code ILIKE '%' || p_search || '%'
                        OR e.error_type ILIKE '%' || p_search || '%'
                        OR COALESCE(e.user_email, '') ILIKE '%' || p_search || '%'
                        OR COALESCE(e.workspace_name, '') ILIKE '%' || p_search || '%'
                        OR COALESCE(e.request_id, '') ILIKE '%' || p_search || '%'
                        OR COALESCE(e.source_file, '') ILIKE '%' || p_search || '%'
                        OR e.path ILIKE '%' || p_search || '%'
                    )
                      AND (COALESCE(p_severity, 'all') = 'all' OR e.severity = p_severity)
                      AND (COALESCE(p_feature, 'all') = 'all' OR e.feature = p_feature)
                      AND (
                          COALESCE(p_resolved, 'all') = 'all'
                          OR (p_resolved = 'open' AND NOT e.resolved)
                          OR (p_resolved = 'resolved' AND e.resolved)
                      )
                ),
                paged AS (
                    SELECT *
                    FROM filtered
                    ORDER BY created_at DESC
                    LIMIT GREATEST(1, LEAST(p_limit, 200))
                    OFFSET GREATEST(0, p_offset)
                ),
                summary AS (
                    SELECT
                        count(*) FILTER (WHERE NOT resolved)::int AS open_count,
                        count(*) FILTER (WHERE created_at >= now() - interval '24 hours')::int AS errors_24h,
                        count(*) FILTER (WHERE status_code >= 500 AND created_at >= now() - interval '24 hours')::int AS critical_5xx_24h,
                        count(DISTINCT user_email) FILTER (WHERE user_email IS NOT NULL AND created_at >= now() - interval '24 hours')::int AS affected_users_24h
                    FROM app.platform_error_logs
                ),
                features AS (
                    SELECT DISTINCT feature
                    FROM app.platform_error_logs
                    ORDER BY feature ASC
                )
                SELECT jsonb_build_object(
                    'total', (SELECT count(*)::int FROM filtered),
                    'summary', (SELECT to_jsonb(summary.*) FROM summary),
                    'features', COALESCE((SELECT jsonb_agg(feature) FROM features), '[]'::jsonb),
                    'items', COALESCE((SELECT jsonb_agg(to_jsonb(paged.*)) FROM paged), '[]'::jsonb)
                );
            $$;

            CREATE OR REPLACE FUNCTION app.admin_error_log_detail(p_error_id uuid)
            RETURNS jsonb
                LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
                SELECT jsonb_build_object(
                    'id', e.id::text,
                    'request_id', e.request_id,
                    'severity', e.severity,
                    'status_code', e.status_code,
                    'error_code', e.error_code,
                    'error_type', e.error_type,
                    'message', e.message,
                    'feature', e.feature,
                    'method', e.method,
                    'path', e.path,
                    'user_id', e.user_id::text,
                    'user_email', e.user_email,
                    'business_id', e.business_id::text,
                    'workspace_name', e.workspace_name,
                    'source_file', e.source_file,
                    'source_line', e.source_line,
                    'source_function', e.source_function,
                    'code_line', e.code_line,
                    'traceback_text', e.traceback_text,
                    'details', e.details,
                    'resolved', e.resolved,
                    'resolved_at', e.resolved_at,
                    'resolved_by_email', pa.email,
                    'created_at', e.created_at
                )
                FROM app.platform_error_logs e
                LEFT JOIN app.platform_admins pa ON pa.id = e.resolved_by
                WHERE e.id = p_error_id;
            $$;

            CREATE OR REPLACE FUNCTION app.admin_resolve_error_log(
                p_error_id uuid,
                p_resolved boolean,
                p_admin_id uuid
            ) RETURNS boolean
                LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
            DECLARE
                affected int;
            BEGIN
                UPDATE app.platform_error_logs
                SET resolved = p_resolved,
                    resolved_at = CASE WHEN p_resolved THEN now() ELSE NULL END,
                    resolved_by = CASE WHEN p_resolved THEN p_admin_id ELSE NULL END
                WHERE id = p_error_id;
                GET DIAGNOSTICS affected = ROW_COUNT;
                RETURN affected > 0;
            END;
            $$;

            GRANT EXECUTE ON FUNCTION app.record_platform_error(
                uuid, text, text, integer, text, text, text, text, text, text,
                uuid, text, uuid, text, integer, text, text, text, jsonb
            ) TO {runtime};
            GRANT EXECUTE ON FUNCTION app.admin_list_error_logs(text, text, text, text, int, int) TO {runtime};
            GRANT EXECUTE ON FUNCTION app.admin_error_log_detail(uuid) TO {runtime};
            GRANT EXECUTE ON FUNCTION app.admin_resolve_error_log(uuid, boolean, uuid) TO {runtime};
            """
        )
    )


def downgrade() -> None:
    op.execute(
        text(
            """
            DROP FUNCTION IF EXISTS app.admin_resolve_error_log(uuid, boolean, uuid);
            DROP FUNCTION IF EXISTS app.admin_error_log_detail(uuid);
            DROP FUNCTION IF EXISTS app.admin_list_error_logs(text, text, text, text, int, int);
            DROP FUNCTION IF EXISTS app.record_platform_error(
                uuid, text, text, integer, text, text, text, text, text, text,
                uuid, text, uuid, text, integer, text, text, text, jsonb
            );
            DROP TABLE IF EXISTS app.platform_error_logs;
            """
        )
    )
