"""Foundations hardening: nullable system jobs, multi-tenant worker leases, outbox suppression,
worker heartbeats, and amortization installment-to-journal linkage.
"""

from alembic import op
from sqlalchemy import text

revision = "0053"
down_revision = "0052"
branch_labels = None
depends_on = None

# Narrow owner-only SELECT policies so SECURITY DEFINER multi-tenant worker/webhook
# functions owned by the restricted migration role can discover due work under FORCE RLS.
_OWNER_POLICIES: tuple[tuple[str, str, str], ...] = (
    ("memberships", "memberships_definer_select", "SELECT"),
    ("scheduled_jobs", "scheduled_jobs_definer", "ALL"),
    ("evidence_jobs", "evidence_jobs_definer_select", "SELECT"),
    ("ingestion_queue_jobs", "ingestion_queue_jobs_definer", "ALL"),
    ("business_email_jobs", "business_email_jobs_definer_select", "SELECT"),
    ("document_chase_events", "document_chase_events_definer", "ALL"),
    ("bank_rows", "bank_rows_definer_select", "SELECT"),
)


def upgrade() -> None:
    conn = op.get_bind()
    quote = conn.dialect.identifier_preparer.quote
    runtime_attr = op.get_context().config.attributes.get("runtime_role")
    runtime = quote(runtime_attr) if runtime_attr else "CURRENT_USER"
    owner = quote(conn.execute(text("SELECT current_user")).scalar_one())

    for table, policy, command in _OWNER_POLICIES:
        check = "" if command == "SELECT" else " WITH CHECK (true)"
        op.execute(
            text(
                f"""
                DO $$
                BEGIN
                  IF NOT EXISTS (
                    SELECT 1 FROM pg_policies
                    WHERE schemaname = 'app' AND tablename = '{table}'
                      AND policyname = '{policy}'
                  ) THEN
                    EXECUTE 'CREATE POLICY {policy} ON app.{table} FOR {command} '
                      'TO {owner} USING (true){check}';
                  END IF;
                END $$;
                """
            )
        )

    op.execute(
        text(
            f"""
            -- 1. Support system/identity background jobs without business_id (e.g. signup/reset mail)
            ALTER TABLE app.background_jobs
              ALTER COLUMN business_id DROP NOT NULL,
              ALTER COLUMN created_by DROP NOT NULL;

            DROP INDEX IF EXISTS app.background_jobs_idempotency;
            CREATE UNIQUE INDEX IF NOT EXISTS background_jobs_idempotency_tenant
              ON app.background_jobs (business_id, kind, idempotency_key)
              WHERE business_id IS NOT NULL AND idempotency_key IS NOT NULL;
            CREATE UNIQUE INDEX IF NOT EXISTS background_jobs_idempotency_system
              ON app.background_jobs (kind, idempotency_key)
              WHERE business_id IS NULL AND idempotency_key IS NOT NULL;

            CREATE OR REPLACE FUNCTION app.enqueue_system_background_job(
                p_queue text,
                p_kind text,
                p_idempotency_key text,
                p_payload jsonb,
                p_max_attempts integer DEFAULT 5,
                p_timeout_seconds integer DEFAULT 60
            ) RETURNS uuid
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = pg_catalog
            AS $$
            DECLARE
                existing_id uuid;
                new_id uuid;
            BEGIN
                IF p_kind NOT IN ('identity_smtp', 'rate_limit_janitor') THEN
                    RAISE insufficient_privilege
                        USING MESSAGE = 'Unsupported system background job kind';
                END IF;
                IF p_idempotency_key IS NOT NULL THEN
                    SELECT id INTO existing_id
                    FROM app.background_jobs
                    WHERE business_id IS NULL
                      AND kind = p_kind
                      AND idempotency_key = p_idempotency_key
                    LIMIT 1;
                    IF FOUND THEN
                        RETURN existing_id;
                    END IF;
                END IF;
                new_id := gen_random_uuid();
                INSERT INTO app.background_jobs (
                    id, business_id, created_by, queue, kind, idempotency_key,
                    payload, state, attempts, max_attempts, backoff_base_seconds,
                    timeout_seconds
                ) VALUES (
                    new_id, NULL, NULL, p_queue, p_kind, p_idempotency_key,
                    coalesce(p_payload, '{{}}'::jsonb), 'queued', 0,
                    greatest(1, least(p_max_attempts, 20)), 2.0,
                    greatest(5, least(p_timeout_seconds, 3600))
                );
                RETURN new_id;
            END;
            $$;

            CREATE OR REPLACE FUNCTION app.finish_background_job_scrub(
                p_id uuid,
                p_worker_token uuid,
                p_result jsonb,
                p_scrub_payload boolean DEFAULT false
            ) RETURNS boolean
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = pg_catalog
            AS $$
            DECLARE
                updated_rows integer;
            BEGIN
                UPDATE app.background_jobs
                SET state = 'succeeded',
                    finished_at = now(),
                    lease_token = NULL,
                    lease_until = NULL,
                    result = p_result,
                    payload = CASE WHEN p_scrub_payload THEN '{{}}'::jsonb ELSE payload END,
                    updated_at = now()
                WHERE id = p_id AND lease_token = p_worker_token AND state = 'running';
                GET DIAGNOSTICS updated_rows = ROW_COUNT;
                RETURN updated_rows > 0;
            END;
            $$;

            CREATE OR REPLACE FUNCTION app.background_job_queue_metrics()
            RETURNS TABLE(
                queue varchar(64),
                active_depth bigint,
                dead_letters bigint,
                oldest_age double precision
            )
            LANGUAGE sql
            SECURITY DEFINER
            STABLE
            SET search_path = pg_catalog
            AS $$
                SELECT
                    j.queue,
                    count(*) FILTER (WHERE j.state IN ('queued', 'running'))::bigint AS active_depth,
                    count(*) FILTER (WHERE j.state = 'dead_letter')::bigint AS dead_letters,
                    coalesce(
                        extract(epoch FROM (now() - min(j.created_at) FILTER (WHERE j.state IN ('queued', 'running')))),
                        0.0
                    )::double precision AS oldest_age
                FROM app.background_jobs j
                GROUP BY j.queue;
            $$;

            -- 2. Multi-tenant SECURITY DEFINER leases for unified worker + scheduler
            CREATE OR REPLACE FUNCTION app.claim_due_scheduled_job(
                p_lease_token text,
                p_lease_seconds integer DEFAULT 180
            ) RETURNS TABLE(
                id uuid,
                business_id uuid,
                actor_id uuid,
                job_kind text,
                cron_expr text,
                timezone text,
                lease_token text
            )
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = pg_catalog
            AS $$
            DECLARE
                chosen app.scheduled_jobs;
                resolved_actor uuid;
            BEGIN
                SELECT * INTO chosen
                FROM app.scheduled_jobs sj
                WHERE sj.enabled = true
                  AND sj.next_run_at <= now()
                  AND (sj.lease_expires_at IS NULL OR sj.lease_expires_at <= now())
                ORDER BY sj.next_run_at ASC, sj.id ASC
                FOR UPDATE SKIP LOCKED
                LIMIT 1;

                IF NOT FOUND THEN
                    RETURN;
                END IF;

                -- Prefer created_by if still an active owner/accountant; fallback to active owner/accountant.
                SELECT m.user_id INTO resolved_actor
                FROM app.memberships m
                JOIN app.users u ON u.id = m.user_id
                WHERE m.business_id = chosen.business_id
                  AND m.active = true
                  AND NOT u.suspended
                  AND m.role IN ('owner', 'accountant')
                ORDER BY (m.user_id = chosen.created_by) DESC, (m.role = 'owner') DESC, m.user_id ASC
                LIMIT 1;

                IF resolved_actor IS NULL THEN
                    -- Defer briefly instead of tight-looping when workspace has no active posting role.
                    UPDATE app.scheduled_jobs
                    SET lease_token = '',
                        lease_expires_at = NULL,
                        next_run_at = now() + interval '1 hour'
                    WHERE app.scheduled_jobs.id = chosen.id;
                    RETURN;
                END IF;

                UPDATE app.scheduled_jobs sj
                SET lease_token = p_lease_token,
                    lease_expires_at = now() + (greatest(30, least(p_lease_seconds, 900)) || ' seconds')::interval
                WHERE sj.id = chosen.id
                RETURNING sj.* INTO chosen;

                RETURN QUERY SELECT
                    chosen.id,
                    chosen.business_id,
                    resolved_actor,
                    chosen.job_kind,
                    chosen.cron_expr,
                    chosen.timezone,
                    chosen.lease_token;
            END;
            $$;

            CREATE OR REPLACE FUNCTION app.peek_next_evidence_target()
            RETURNS TABLE(
                business_id uuid,
                actor_id uuid
            )
            LANGUAGE sql
            SECURITY DEFINER
            STABLE
            SET search_path = pg_catalog
            AS $$
                SELECT ej.business_id, ej.created_by AS actor_id
                FROM app.evidence_jobs ej
                WHERE ej.attempts < 3
                  AND (
                    (ej.state = 'queued' AND ej.available_at <= now())
                    OR (ej.state = 'running' AND ej.lease_until < now())
                  )
                ORDER BY ej.available_at ASC, ej.id ASC
                LIMIT 1;
            $$;

            CREATE OR REPLACE FUNCTION app.peek_next_business_email_target()
            RETURNS TABLE(
                business_id uuid,
                actor_id uuid
            )
            LANGUAGE sql
            SECURITY DEFINER
            STABLE
            SET search_path = pg_catalog
            AS $$
                SELECT j.business_id, j.recipient_id AS actor_id
                FROM app.business_email_jobs j
                WHERE (j.state = 'queued' AND j.available_at <= now())
                   OR (j.state = 'sending' AND j.updated_at <= now() - interval '2 minutes')
                ORDER BY j.available_at ASC, j.id ASC
                LIMIT 1;
            $$;

            CREATE OR REPLACE FUNCTION app.claim_next_ingestion_job(
                p_max_bulk_per_tenant integer DEFAULT 8,
                p_lease_seconds integer DEFAULT 60,
                p_worker_id text DEFAULT ''
            ) RETURNS TABLE(
                id uuid,
                business_id uuid,
                batch_id uuid,
                lane text,
                filename text,
                page_count integer,
                actor_id uuid
            )
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = pg_catalog
            AS $$
            DECLARE
                chosen app.ingestion_queue_jobs;
                resolved_actor uuid;
            BEGIN
                -- Always prioritize live lane first, then fair-share bulk capped per tenant.
                SELECT * INTO chosen
                FROM app.ingestion_queue_jobs q
                WHERE q.lane = 'live'
                  AND (
                    q.state = 'queued'
                    OR (q.state = 'leased' AND q.lease_until <= now())
                  )
                ORDER BY q.created_at ASC, q.id ASC
                FOR UPDATE SKIP LOCKED
                LIMIT 1;

                IF NOT FOUND THEN
                    SELECT * INTO chosen
                    FROM app.ingestion_queue_jobs q
                    WHERE q.lane = 'bulk'
                      AND (
                        q.state = 'queued'
                        OR (q.state = 'leased' AND q.lease_until <= now())
                      )
                      AND (
                        SELECT count(*)
                        FROM app.ingestion_queue_jobs inflight
                        WHERE inflight.business_id = q.business_id
                          AND inflight.lane = 'bulk'
                          AND inflight.state = 'leased'
                          AND inflight.lease_until > now()
                      ) < greatest(1, p_max_bulk_per_tenant)
                    ORDER BY q.created_at ASC, q.id ASC
                    FOR UPDATE SKIP LOCKED
                    LIMIT 1;
                END IF;

                IF NOT FOUND THEN
                    RETURN;
                END IF;

                SELECT m.user_id INTO resolved_actor
                FROM app.memberships m
                JOIN app.users u ON u.id = m.user_id
                WHERE m.business_id = chosen.business_id
                  AND m.active = true
                  AND NOT u.suspended
                  AND m.role IN ('owner', 'accountant', 'bookkeeper')
                ORDER BY (m.role = 'owner') DESC, m.user_id ASC
                LIMIT 1;

                IF resolved_actor IS NULL THEN
                    UPDATE app.ingestion_queue_jobs
                    SET state = 'failed',
                        error_message = 'No active workspace member available to process batch',
                        lease_until = NULL
                    WHERE app.ingestion_queue_jobs.id = chosen.id;
                    RETURN;
                END IF;

                UPDATE app.ingestion_queue_jobs iq
                SET state = 'leased',
                    worker_id = left(coalesce(p_worker_id, ''), 80),
                    lease_until = now() + (greatest(15, least(p_lease_seconds, 600)) || ' seconds')::interval
                WHERE iq.id = chosen.id
                RETURNING iq.* INTO chosen;

                RETURN QUERY SELECT
                    chosen.id,
                    chosen.business_id,
                    chosen.batch_id,
                    chosen.lane,
                    chosen.filename,
                    chosen.page_count,
                    resolved_actor;
            END;
            $$;

            CREATE OR REPLACE FUNCTION app.resolve_inbound_email_target(p_slug text)
            RETURNS TABLE(
                business_id uuid,
                actor_id uuid
            )
            LANGUAGE sql
            SECURITY DEFINER
            STABLE
            SET search_path = pg_catalog
            AS $$
                WITH matched AS (
                    SELECT b.id
                    FROM app.businesses b
                    WHERE lower(b.id::text) LIKE lower(p_slug) || '%'
                    ORDER BY b.id ASC
                    LIMIT 1
                )
                SELECT
                    matched.id AS business_id,
                    (
                        SELECT m.user_id
                        FROM app.memberships m
                        JOIN app.users u ON u.id = m.user_id
                        WHERE m.business_id = matched.id
                          AND m.active = true
                          AND NOT u.suspended
                          AND m.role IN ('owner', 'accountant', 'bookkeeper')
                        ORDER BY (m.role = 'owner') DESC, m.user_id ASC
                        LIMIT 1
                    ) AS actor_id
                FROM matched;
            $$;

            CREATE OR REPLACE FUNCTION app.claim_public_chase_upload(
                p_business_id uuid,
                p_chase_id uuid,
                p_token_sha256 text
            ) RETURNS TABLE(
                bank_transaction_id uuid,
                actor_id uuid,
                expected_amount numeric(24,6),
                expected_description text
            )
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = pg_catalog
            AS $$
            DECLARE
                ev app.document_chase_events;
                resolved_actor uuid;
                row_amt numeric(24,6);
                row_desc text;
            BEGIN
                SELECT * INTO ev
                FROM app.document_chase_events e
                WHERE e.business_id = p_business_id
                  AND e.id = p_chase_id
                  AND e.status IN ('PENDING', 'SENT')
                  AND e.responded_at IS NULL
                  AND e.upload_token_sha256 <> ''
                  AND e.upload_token_sha256 = p_token_sha256
                  AND (e.upload_token_expires_at IS NULL OR e.upload_token_expires_at > now())
                FOR UPDATE;

                IF NOT FOUND THEN
                    RETURN;
                END IF;

                SELECT m.user_id INTO resolved_actor
                FROM app.memberships m
                JOIN app.users u ON u.id = m.user_id
                WHERE m.business_id = p_business_id
                  AND m.active = true
                  AND NOT u.suspended
                  AND m.role IN ('owner', 'accountant', 'bookkeeper')
                ORDER BY (m.role = 'owner') DESC, m.user_id ASC
                LIMIT 1;

                IF resolved_actor IS NULL THEN
                    RETURN;
                END IF;

                SELECT br.amount, br.description INTO row_amt, row_desc
                FROM app.bank_rows br
                WHERE br.business_id = p_business_id
                  AND br.id = ev.bank_transaction_id;

                UPDATE app.document_chase_events
                SET status = 'RESPONDED',
                    responded_at = now(),
                    upload_token_sha256 = ''
                WHERE id = ev.id;

                RETURN QUERY SELECT
                    ev.bank_transaction_id,
                    resolved_actor,
                    coalesce(row_amt, 0::numeric(24,6)),
                    coalesce(row_desc, '');
            END;
            $$;

            -- 3. Operational worker heartbeats (no tenant data)
            CREATE TABLE IF NOT EXISTS app.worker_heartbeats (
                worker_id text PRIMARY KEY,
                queues text[] NOT NULL DEFAULT ARRAY[]::text[],
                last_heartbeat_at timestamptz NOT NULL DEFAULT now(),
                jobs_processed bigint NOT NULL DEFAULT 0,
                last_error text NOT NULL DEFAULT '',
                status text NOT NULL DEFAULT 'running'
                    CHECK (status IN ('running', 'stopping', 'stopped'))
            );
            GRANT SELECT, INSERT, UPDATE ON app.worker_heartbeats TO {runtime};

            -- 4. Email suppression list for hard bounces and spam complaints (hashed email only)
            CREATE TABLE IF NOT EXISTS app.email_suppressions (
                email_hash text PRIMARY KEY,
                reason text NOT NULL CHECK (reason IN ('hard_bounce', 'complaint', 'manual')),
                provider text NOT NULL DEFAULT '',
                created_at timestamptz NOT NULL DEFAULT now()
            );
            GRANT SELECT, INSERT, UPDATE ON app.email_suppressions TO {runtime};

            -- 5. Amortization installments linked 1:1 to real immutable ledger journals
            CREATE TABLE IF NOT EXISTS app.amortization_installments (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                business_id uuid NOT NULL REFERENCES app.businesses(id),
                schedule_id uuid NOT NULL REFERENCES app.amortization_schedules(id) ON DELETE CASCADE,
                period_number integer NOT NULL CHECK (period_number >= 1),
                recognition_date date NOT NULL,
                amount numeric(24,6) NOT NULL CHECK (amount > 0),
                journal_id uuid REFERENCES app.journals(id),
                posted_at timestamptz,
                created_at timestamptz NOT NULL DEFAULT now(),
                UNIQUE (business_id, schedule_id, period_number)
            );
            CREATE INDEX IF NOT EXISTS amortization_installments_due_idx
                ON app.amortization_installments (business_id, recognition_date)
                WHERE journal_id IS NULL;
            ALTER TABLE app.amortization_installments ENABLE ROW LEVEL SECURITY;
            ALTER TABLE app.amortization_installments FORCE ROW LEVEL SECURITY;
            DROP POLICY IF EXISTS tenant ON app.amortization_installments;
            CREATE POLICY tenant ON app.amortization_installments
                USING (business_id = app.scope() AND app.has_access(business_id))
                WITH CHECK (business_id = app.scope() AND app.has_access(business_id));
            GRANT SELECT, INSERT, UPDATE ON app.amortization_installments TO {runtime};

            -- 6. Strict function execute grants (never PUBLIC)
            REVOKE ALL ON FUNCTION
                app.enqueue_system_background_job(text, text, text, jsonb, integer, integer),
                app.finish_background_job_scrub(uuid, uuid, jsonb, boolean),
                app.background_job_queue_metrics(),
                app.claim_due_scheduled_job(text, integer),
                app.peek_next_evidence_target(),
                app.peek_next_business_email_target(),
                app.claim_next_ingestion_job(integer, integer, text),
                app.resolve_inbound_email_target(text),
                app.claim_public_chase_upload(uuid, uuid, text)
            FROM PUBLIC;

            GRANT EXECUTE ON FUNCTION
                app.enqueue_system_background_job(text, text, text, jsonb, integer, integer),
                app.finish_background_job_scrub(uuid, uuid, jsonb, boolean),
                app.background_job_queue_metrics(),
                app.claim_due_scheduled_job(text, integer),
                app.peek_next_evidence_target(),
                app.peek_next_business_email_target(),
                app.claim_next_ingestion_job(integer, integer, text),
                app.resolve_inbound_email_target(text),
                app.claim_public_chase_upload(uuid, uuid, text)
            TO {runtime};
            """
        )
    )


def downgrade() -> None:
    op.execute(
        text(
            """
            DROP TABLE IF EXISTS app.amortization_installments;
            DROP TABLE IF EXISTS app.email_suppressions;
            DROP TABLE IF EXISTS app.worker_heartbeats;

            DROP FUNCTION IF EXISTS app.claim_public_chase_upload(uuid, uuid, text);
            DROP FUNCTION IF EXISTS app.resolve_inbound_email_target(text);
            DROP FUNCTION IF EXISTS app.claim_next_ingestion_job(integer, integer, text);
            DROP FUNCTION IF EXISTS app.peek_next_business_email_target();
            DROP FUNCTION IF EXISTS app.peek_next_evidence_target();
            DROP FUNCTION IF EXISTS app.claim_due_scheduled_job(text, integer);
            DROP FUNCTION IF EXISTS app.background_job_queue_metrics();
            DROP FUNCTION IF EXISTS app.finish_background_job_scrub(uuid, uuid, jsonb, boolean);
            DROP FUNCTION IF EXISTS app.enqueue_system_background_job(text, text, text, jsonb, integer, integer);

            DROP INDEX IF EXISTS app.background_jobs_idempotency_system;
            DROP INDEX IF EXISTS app.background_jobs_idempotency_tenant;
            DELETE FROM app.background_jobs WHERE business_id IS NULL OR created_by IS NULL;
            ALTER TABLE app.background_jobs
              ALTER COLUMN business_id SET NOT NULL,
              ALTER COLUMN created_by SET NOT NULL;
            CREATE UNIQUE INDEX IF NOT EXISTS background_jobs_idempotency
              ON app.background_jobs (business_id, kind, idempotency_key)
              WHERE idempotency_key IS NOT NULL;
            """
        )
    )
    for table, policy, _ in _OWNER_POLICIES:
        op.execute(text(f"DROP POLICY IF EXISTS {policy} ON app.{table}"))
