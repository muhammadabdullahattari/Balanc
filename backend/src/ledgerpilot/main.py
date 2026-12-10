"""Application lifecycle, probes and the single API registration point."""

import json
import logging
import os
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from importlib.metadata import version
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import Engine, make_url, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from starlette.exceptions import HTTPException

from ledgerpilot.accounting.router import router as accounting_router
from ledgerpilot.banking.router import router as banking_router
from ledgerpilot.config import Settings, get_settings
from ledgerpilot.database import build_engine
from ledgerpilot.documents.router import router as evidence_router
from ledgerpilot.identity.router import router as identity_router
from ledgerpilot.jobs.router import router as jobs_router
from ledgerpilot.observability.router import router as observability_router
from ledgerpilot.provider_integrations import router as provider_router
from ledgerpilot.reports.router import router as reports_router
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.middleware import FoundationMiddleware
from ledgerpilot.shared.responses import ErrorEnvelope, LivenessResponse, ReadinessResponse
from ledgerpilot.shared.security_headers import SecurityHeadersMiddleware, security_headers
from ledgerpilot.shared.telemetry import emit
from ledgerpilot.swagger import local_swagger
from ledgerpilot.tenancy.router import router as tenancy_router
from ledgerpilot.trade.router import router as trade_router
from ledgerpilot.workspace.audit_access import router as audit_access_router
from ledgerpilot.workspace.cleanup import router as cleanup_router
from ledgerpilot.workspace.close_packages import router as close_packages_router
from ledgerpilot.workspace.disposal import router as disposal_router
from ledgerpilot.workspace.retention import router as retention_router
from ledgerpilot.workspace.router import router as workspace_router


def validate_connection_budget(settings: Settings, engine: Engine) -> None:
    if not settings.enforce_connection_budget:
        return
    try:
        with engine.connect() as conn:
            if conn.dialect.name != "postgresql":
                return
            max_conn_str = conn.execute(text("SHOW max_connections")).scalar()
            if not max_conn_str:
                return
            max_connections = int(max_conn_str)
            reserved_str = conn.execute(text("SHOW superuser_reserved_connections")).scalar()
            reserved = int(reserved_str) if reserved_str else 3
            available = max_connections - reserved
            required = settings.total_db_connection_budget

            if required > available:
                url = make_url(settings.database_url.get_secret_value())
                is_railway = bool(
                    os.environ.get("RAILWAY_PROJECT_ID")
                    or os.environ.get("RAILWAY_ENVIRONMENT")
                    or os.environ.get("RAILWAY_SERVICE_ID")
                    or (
                        url.host
                        and any(
                            url.host.endswith(s)
                            for s in (
                                ".railway.internal",
                                ".internal",
                                ".rlwy.net",
                                ".railway.app",
                            )
                        )
                    )
                )
                if not is_railway:
                    raise RuntimeError(
                        f"FATAL: Database connection budget check failed. "
                        f"Configured deployment budget requires {required} connections, "
                        f"but PostgreSQL has only {available} available "
                        f"({max_connections} max - {reserved} superuser reserved). "
                        f"Increase PostgreSQL max_connections or reduce pod pool sizes."
                    )
    except RuntimeError:
        raise
    except Exception:
        pass


def startup_migrations_enabled(
    environ: Mapping[str, str],
    configured: Settings | None = None,
) -> bool:
    """Migrate at start-up when AUTO_MIGRATE says so, or on legacy Railway superuser setups.

    When running under a restricted application role (e.g. ledgerpilot_app) or when
    REQUIRE_RESTRICTED_DB_ROLE=1, startup migrations default to off because DDL must run
    through the separate migration identity (MIGRATION_DATABASE_URL / deploy.yml).
    """
    setting = environ.get("AUTO_MIGRATE", "").strip().lower()
    if setting in {"0", "false", "off", "no"}:
        return False
    if setting in {"1", "true", "on", "yes"}:
        return True
    if configured is not None:
        if configured.require_restricted_db_role:
            return False
        try:
            db_user = make_url(configured.database_url.get_secret_value()).username or ""
            if db_user and db_user.lower() != "postgres":
                return False
        except Exception:
            pass
    on_railway = any(
        environ.get(name)
        for name in ("RAILWAY_PROJECT_ID", "RAILWAY_ENVIRONMENT", "RAILWAY_SERVICE_ID")
    )
    return on_railway


def migration_head() -> int:
    """The newest migration this code ships with (revisions are zero-padded numbers)."""
    from alembic.script import ScriptDirectory

    for folder in (Path(__file__).resolve().parents[2] / "migrations", Path.cwd() / "migrations"):
        if folder.is_dir():
            head = ScriptDirectory(str(folder)).get_current_head()
            if head and head.isdigit():
                return int(head)
    raise RuntimeError("Migration scripts are missing; readiness cannot be checked.")


def create_app(settings: Settings | None = None) -> FastAPI:

    configured = settings or get_settings()
    logger = logging.getLogger("ledgerpilot")
    logger.disabled = False
    # Alembic fileConfig can disable existing loggers in an embedded invocation.
    for name in ("ledgerpilot.requests", "ledgerpilot.errors", "ledgerpilot.operations"):
        logging.getLogger(name).disabled = False
    logger.setLevel(configured.log_level)
    logger.propagate = False
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        engine = build_engine(configured)
        validate_connection_budget(configured, engine)
        from ledgerpilot.shared.admission import RedisAdmission

        admission = None
        rate_engine = None
        if configured.rate_redis_url is not None:
            admission = RedisAdmission(
                configured.rate_redis_url.get_secret_value(),
                configured.rate_redis_connections,
                configured.rate_redis_timeout_seconds,
            )
            rate_backend: RedisAdmission | sessionmaker[Session] = admission
        else:
            rate_engine = build_engine(configured, rate_limits=True)
            rate_backend = sessionmaker(rate_engine, expire_on_commit=False)
        application.state.engine = engine
        application.state.sessions = sessionmaker(engine, expire_on_commit=False)
        application.state.rate_sessions = rate_backend
        cache = None
        if configured.report_cache_redis_url is not None:
            cache = RedisAdmission(
                configured.report_cache_redis_url.get_secret_value(),
                configured.rate_redis_connections,
                configured.rate_redis_timeout_seconds,
            )
        application.state.report_cache = cache.client if cache is not None else None
        readiness_engine = build_engine(configured, rate_limits=True)
        application.state.readiness_engine = readiness_engine
        try:
            with application.state.sessions() as startup_db:
                from ledgerpilot.workspace.cleanup import reconcile_disposals

                reconcile_disposals(startup_db, configured)
        except Exception:
            logger.warning("Startup disposal reconciliation skipped.")

        try:
            from ledgerpilot.platform_admin.bootstrap import bootstrap_initial_admin_if_configured

            bootstrap_initial_admin_if_configured(application.state.sessions, configured)
        except Exception:
            logger.warning("Startup platform admin bootstrap skipped.")

        if startup_migrations_enabled(os.environ, configured):
            import threading

            def run_migrations() -> None:
                import time

                for attempt in range(10):
                    try:
                        from alembic import command
                        from alembic.config import Config

                        with application.state.readiness_engine.connect() as lock_conn:
                            acquired = bool(
                                lock_conn.execute(
                                    text("SELECT pg_try_advisory_lock(78291044)")
                                ).scalar()
                            )
                            if not acquired:
                                logger.info(
                                    "Another replica holds the migration advisory lock; waiting..."
                                )
                                time.sleep(3)
                                continue
                            try:
                                cfg = Config("alembic.ini")
                                db_url = configured.database_url.get_secret_value()
                                cfg.set_main_option("sqlalchemy.url", db_url)
                                command.upgrade(cfg, "head")
                                lock_conn.commit()
                                logger.info("Automatic database migrations completed successfully.")
                                try:
                                    from ledgerpilot.platform_admin.bootstrap import (
                                        bootstrap_initial_admin_if_configured,
                                    )

                                    bootstrap_initial_admin_if_configured(
                                        application.state.sessions, configured
                                    )
                                except Exception:
                                    logger.warning("Post-migration admin bootstrap skipped.")
                                break
                            finally:
                                lock_conn.execute(text("SELECT pg_advisory_unlock(78291044)"))
                    except Exception as exc:
                        logger.warning(
                            "Automatic database migration attempt %d failed: %s", attempt + 1, exc
                        )
                        time.sleep(3)

            threading.Thread(target=run_migrations, daemon=True, name="auto-migrate").start()

        smtp_dev_server = None
        if (
            configured.app_env in {"local", "test"}
            and configured.smtp_host in {"127.0.0.1", "localhost"}
            and configured.smtp_port == 1025
        ):
            try:
                from ledgerpilot.testing.smtp_server import ensure_test_smtp_server

                smtp_dev_server = ensure_test_smtp_server(
                    host=configured.smtp_host, smtp_port=configured.smtp_port
                )
                logger.info(
                    "Local background SMTP capture active on %s:%d (queries at http://127.0.0.1:8025/api/v1/messages)",
                    configured.smtp_host,
                    configured.smtp_port,
                )
            except Exception as exc:
                logger.warning("Could not start local background SMTP capture: %s", exc)

        try:
            yield
        finally:
            if smtp_dev_server is not None:
                smtp_dev_server.stop()
            if admission is not None:
                admission.close()
            if rate_engine is not None:
                rate_engine.dispose()
            if cache is not None:
                cache.close()
            readiness_engine.dispose()
            engine.dispose()

    local_docs = configured.app_env in {"local", "test"}
    error_contracts: dict[int | str, dict[str, Any]] = {
        code: {"model": ErrorEnvelope}
        for code in (400, 401, 403, 404, 405, 409, 410, 412, 413, 416, 422, 429, 500, 503)
    }
    application = FastAPI(
        title=configured.app_name,
        version=version("ledgerpilot-api"),
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url="/openapi.json" if local_docs else None,
        responses=error_contracts,
    )
    application.state.settings = configured
    if local_docs:

        @application.get("/docs", include_in_schema=False)
        def documentation() -> HTMLResponse:
            return local_swagger(
                "/openapi.json",
                f"{configured.app_name} - Swagger UI",
                f"{configured.api_v1_prefix}/auth/csrf",
            )

    is_railway = bool(
        os.environ.get("RAILWAY_PROJECT_ID")
        or os.environ.get("RAILWAY_ENVIRONMENT")
        or os.environ.get("RAILWAY_SERVICE_ID")
    )
    application.add_middleware(FoundationMiddleware)
    cors_origins = list(
        dict.fromkeys([*configured.allowed_origins, *configured.admin_allowed_origins])
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_origin_regex=(
            r"^https://balanc(-[a-z0-9-]+)?\.vercel\.app$"
            if is_railway and not configured.require_restricted_db_role
            else None
        ),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH"],
        allow_headers=[
            "Content-Type",
            "Authorization",
            "X-CSRF-Token",
            "X-Admin-CSRF-Token",
            "X-Request-ID",
            "Range",
            "If-Match",
        ],
        expose_headers=[
            "X-Request-ID",
            "Retry-After",
            "ETag",
            "Accept-Ranges",
            "Content-Range",
            "Content-Disposition",
        ],
    )
    application.add_middleware(SecurityHeadersMiddleware)

    @application.exception_handler(DomainError)
    async def domain_error(request: Request, error: DomainError) -> JSONResponse:
        emit(
            "request.rejected",
            level=logging.WARNING if error.status >= 400 else logging.INFO,
            code=error.code,
            status=error.status,
            request_id=getattr(request.state, "request_id", None),
            user_id=getattr(request.state, "user_id", None),
            business_id=getattr(request.state, "business_id", None),
        )
        from ledgerpilot.platform_admin.error_capture import capture_request_error

        capture_request_error(
            request,
            error=error,
            status_code=error.status,
            error_code=error.code,
            message=error.message,
        )
        return JSONResponse(
            {
                "error": {"code": error.code, "message": error.message},
                "request_id": getattr(request.state, "request_id", None),
            },
            status_code=error.status,
            headers={"Retry-After": str(error.retry_after)} if error.retry_after else None,
        )

    @application.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException) -> JSONResponse:
        from ledgerpilot.platform_admin.error_capture import capture_request_error

        capture_request_error(
            request,
            error=error,
            status_code=error.status_code,
            error_code="ERR_HTTP",
            message=str(error.detail or "Request cannot be handled."),
        )
        return JSONResponse(
            {
                "error": {"code": "ERR_HTTP", "message": "Request cannot be handled."},
                "request_id": getattr(request.state, "request_id", None),
            },
            status_code=error.status_code,
            headers=error.headers,
        )

    @application.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
        fields = [{"location": list(e["loc"]), "type": e["type"]} for e in error.errors()]
        from ledgerpilot.platform_admin.error_capture import capture_request_error

        summary = "; ".join(
            f"{'.'.join(str(p) for p in f['location'])}: {f['type']}" for f in fields[:5]
        )
        capture_request_error(
            request,
            error=error,
            status_code=422,
            error_code="ERR_VALIDATION",
            message=f"Validation failed ({summary})" if summary else "Invalid request.",
            extra_details={"validation_fields": fields[:12]},
        )
        return JSONResponse(
            {
                "error": {
                    "code": "ERR_VALIDATION",
                    "message": "Invalid request.",
                    "fields": fields,
                },
                "request_id": getattr(request.state, "request_id", None),
            },
            status_code=422,
        )

    @application.exception_handler(SQLAlchemyError)
    async def database_error(request: Request, error: SQLAlchemyError) -> JSONResponse:
        state = getattr(getattr(error, "orig", None), "sqlstate", "") or ""
        code = "ERR_CONFLICT" if state.startswith(("23", "40")) else "ERR_DEPENDENCY"
        message = "Operation could not complete."
        if getattr(
            getattr(getattr(error, "orig", None), "diag", None), "message_primary", None
        ) == ("ERR_PREPAID_PENDING"):
            code = "ERR_PREPAID_PENDING"
            message = "Approve due prepaid installments before locking this period."
        status = 503 if code == "ERR_DEPENDENCY" else 409
        orig = getattr(error, "orig", None)
        diag = getattr(orig, "diag", None)
        logging.getLogger("ledgerpilot.errors").warning(
            json.dumps(
                {
                    "event": "database_failure",
                    "code": code,
                    "sqlstate": state,
                    "error_type": type(error).__name__,
                    "orig_type": type(orig).__name__ if orig is not None else "",
                    "table": getattr(diag, "table_name", "") or "",
                    "constraint": getattr(diag, "constraint_name", "") or "",
                    "request_id": getattr(request.state, "request_id", None),
                }
            )
        )
        from ledgerpilot.platform_admin.error_capture import capture_request_error

        db_err_type = type(orig).__name__ if orig else type(error).__name__
        capture_request_error(
            request,
            error=error,
            status_code=status,
            error_code=code,
            message=f"{db_err_type}: {str(orig or error)[:400]}",
            extra_details={
                "sqlstate": state,
                "table": getattr(diag, "table_name", "") or "",
                "constraint": getattr(diag, "constraint_name", "") or "",
            },
        )
        return JSONResponse(
            {
                "error": {"code": code, "message": message},
                "request_id": getattr(request.state, "request_id", None),
            },
            status_code=status,
        )

    @application.exception_handler(Exception)
    async def unexpected_error(request: Request, error: Exception) -> JSONResponse:
        logging.getLogger("ledgerpilot.errors").error(
            json.dumps(
                {
                    "event": "unexpected_error",
                    "type": type(error).__name__,
                    "request_id": getattr(request.state, "request_id", None),
                }
            )
        )
        from ledgerpilot.platform_admin.error_capture import capture_request_error

        capture_request_error(
            request,
            error=error,
            status_code=500,
            error_code="ERR_INTERNAL",
            message=f"{type(error).__name__}: {str(error) or 'Unhandled server exception'}",
        )
        return JSONResponse(
            {
                "error": {"code": "ERR_INTERNAL", "message": "Operation could not complete."},
                "request_id": getattr(request.state, "request_id", None),
            },
            status_code=500,
            # Starlette's outer ServerErrorMiddleware creates this response
            # outside user middleware; attach the same protections explicitly.
            headers=security_headers(configured, request.url.scheme, request.url.path),
        )

    running_version = (
        os.environ.get("RAILWAY_GIT_COMMIT_SHA") or os.environ.get("GIT_COMMIT_SHA") or "unknown"
    )[:12]

    @application.get("/health/live", tags=["health"], response_model=LivenessResponse)
    def live() -> dict[str, str]:
        return {"status": "ok", "version": running_version}

    @application.get("/settings/billing", response_class=HTMLResponse, include_in_schema=False)
    @application.get("/billing/return", response_class=HTMLResponse, include_in_schema=False)
    def billing_return() -> HTMLResponse:
        content = (
            "<!doctype html><html><head><meta charset='utf-8'>"
            "<title>Billing Return</title></head><body><h1>Checkout Complete</h1>"
            "<p>Your subscription checkout was completed. You may return to the application.</p>"
            "</body></html>"
        )
        return HTMLResponse(content)

    expected_revision = migration_head()

    @application.get(
        "/health/ready",
        tags=["health"],
        response_model=ReadinessResponse,
        responses={503: {"model": ReadinessResponse}},
    )
    def ready(request: Request) -> JSONResponse:
        try:
            with request.app.state.readiness_engine.connect() as connection:
                version = connection.execute(
                    text("SELECT version_num FROM app.alembic_version")
                ).scalar_one_or_none()
                # Ready only when the schema is at least what this code expects. A newer
                # schema is fine: older instances keep serving during a rolling deploy.
                if not version or not version.isdigit() or int(version) < expected_revision:
                    raise ValueError
            return JSONResponse({"status": "ready"})
        except (SQLAlchemyError, ValueError):
            return JSONResponse({"status": "not_ready"}, status_code=503)

    application.include_router(identity_router, prefix=configured.api_v1_prefix)
    application.include_router(jobs_router, prefix=configured.api_v1_prefix)
    application.include_router(tenancy_router, prefix=configured.api_v1_prefix)
    application.include_router(accounting_router, prefix=configured.api_v1_prefix)
    application.include_router(trade_router, prefix=configured.api_v1_prefix)
    application.include_router(banking_router, prefix=configured.api_v1_prefix)
    from ledgerpilot.reports.accountant_tools import router as accountant_tools_router

    application.include_router(accountant_tools_router, prefix=configured.api_v1_prefix)
    application.include_router(reports_router, prefix=configured.api_v1_prefix)
    application.include_router(workspace_router, prefix=configured.api_v1_prefix)
    application.include_router(close_packages_router, prefix=configured.api_v1_prefix)
    application.include_router(cleanup_router, prefix=configured.api_v1_prefix)
    application.include_router(disposal_router, prefix=configured.api_v1_prefix)
    application.include_router(retention_router, prefix=configured.api_v1_prefix)
    application.include_router(audit_access_router, prefix=configured.api_v1_prefix)
    application.include_router(provider_router, prefix=configured.api_v1_prefix)
    application.include_router(evidence_router, prefix=configured.api_v1_prefix)
    from ledgerpilot.accounting.fx_router import router as fx_router
    from ledgerpilot.accounting.regional_tax_router import router as regional_tax_router
    from ledgerpilot.ai.form_drafts import router as ai_form_drafts_router
    from ledgerpilot.ai.router import router as ai_router
    from ledgerpilot.audit.router import router as financial_audit_router
    from ledgerpilot.autonomous.router import router as autonomous_router
    from ledgerpilot.connectors.ecommerce_webhooks import router as ecommerce_webhooks_router
    from ledgerpilot.connectors.router import router as connectors_router
    from ledgerpilot.helper.router import router as helper_router
    from ledgerpilot.inventory.router import router as trader_inventory_router
    from ledgerpilot.public_api.router import mgmt_router as public_api_mgmt_router
    from ledgerpilot.public_api.router import public_router
    from ledgerpilot.purchases.router import router as purchases_router
    from ledgerpilot.reports.builder import router as custom_reports_router
    from ledgerpilot.trade.payment_links_router import router as payment_links_router
    from ledgerpilot.trade.tier1_router import router as tier1_sprint2_router
    from ledgerpilot.workspace.budgets_and_tags import router as budgets_and_tags_router
    from ledgerpilot.workspace.comments import router as comments_router
    from ledgerpilot.workspace.firm_workspace import router as firm_workspace_router
    from ledgerpilot.workspace.p3_automation import router as p3_automation_router
    from ledgerpilot.workspace.whatsapp_router import router as whatsapp_two_way_router

    application.include_router(p3_automation_router, prefix=configured.api_v1_prefix)
    application.include_router(autonomous_router, prefix=configured.api_v1_prefix)
    application.include_router(purchases_router, prefix=configured.api_v1_prefix)
    application.include_router(connectors_router, prefix=configured.api_v1_prefix)
    application.include_router(ecommerce_webhooks_router, prefix=configured.api_v1_prefix)
    application.include_router(public_api_mgmt_router, prefix=configured.api_v1_prefix)
    application.include_router(public_router)
    application.include_router(ai_router, prefix=configured.api_v1_prefix)
    application.include_router(ai_form_drafts_router, prefix=configured.api_v1_prefix)
    application.include_router(financial_audit_router, prefix=configured.api_v1_prefix)
    application.include_router(tier1_sprint2_router, prefix=configured.api_v1_prefix)
    application.include_router(payment_links_router, prefix=configured.api_v1_prefix)
    application.include_router(regional_tax_router, prefix=configured.api_v1_prefix)
    application.include_router(comments_router, prefix=configured.api_v1_prefix)
    application.include_router(firm_workspace_router, prefix=configured.api_v1_prefix)
    application.include_router(budgets_and_tags_router, prefix=configured.api_v1_prefix)
    application.include_router(trader_inventory_router, prefix=configured.api_v1_prefix)
    application.include_router(custom_reports_router, prefix=configured.api_v1_prefix)
    application.include_router(fx_router, prefix=configured.api_v1_prefix)
    application.include_router(whatsapp_two_way_router, prefix=configured.api_v1_prefix)
    from ledgerpilot.platform_admin.router import router as platform_admin_router

    application.include_router(helper_router, prefix=configured.api_v1_prefix)
    application.include_router(
        platform_admin_router,
        prefix=configured.admin_api_prefix.rstrip("/"),
        include_in_schema=False,
    )
    application.include_router(observability_router)
    return application


app = create_app()
