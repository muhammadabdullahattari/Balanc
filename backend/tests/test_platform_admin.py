"""Security, stealth, 2FA, RBAC, and audit tests for the Platform Admin Panel."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pyotp
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from ledgerpilot.config import Settings
from ledgerpilot.identity.dependencies import db_session
from ledgerpilot.identity.security import encode_access
from ledgerpilot.platform_admin import router as admin_router
from ledgerpilot.platform_admin import service as admin_service
from ledgerpilot.platform_admin.bootstrap import bootstrap_initial_admin
from ledgerpilot.platform_admin.models import (
    PlatformAdmin,
    PlatformAdminAuditLog,
    PlatformAdminChallenge,
    PlatformAdminSession,
)
from ledgerpilot.platform_admin.security import (
    ADMIN_CSRF_HEADER,
    decode_admin_access,
    now,
)
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.middleware import FoundationMiddleware


class _InMemoryAdminDB:
    """In-memory session substitute for testing Platform Admin auth, RBAC, and audits."""

    def __init__(self) -> None:
        self.admins: dict[UUID, PlatformAdmin] = {}
        self.sessions: dict[UUID, PlatformAdminSession] = {}
        self.challenges: dict[str, PlatformAdminChallenge] = {}
        self.audit_logs: list[PlatformAdminAuditLog] = []

    def add(self, obj: Any) -> None:
        if isinstance(obj, PlatformAdmin):
            if obj.created_at is None:
                obj.created_at = now()
            if obj.password_version is None:
                obj.password_version = 0
            if obj.mfa_last_counter is None:
                obj.mfa_last_counter = -1
            self.admins[obj.id] = obj
        elif isinstance(obj, PlatformAdminSession):
            if obj.created_at is None:
                obj.created_at = now()
            self.sessions[obj.id] = obj
        elif isinstance(obj, PlatformAdminChallenge):
            if obj.created_at is None:
                obj.created_at = now()
            self.challenges[obj.token_hash] = obj
        elif isinstance(obj, PlatformAdminAuditLog):
            if obj.created_at is None:
                obj.created_at = now()
            self.audit_logs.append(obj)

    def flush(self) -> None:
        return None

    def get(self, model: type[Any], key: Any) -> Any:
        if model is PlatformAdmin:
            return self.admins.get(key)
        if model is PlatformAdminSession:
            return self.sessions.get(key)
        if model is PlatformAdminChallenge:
            return self.challenges.get(key)
        return None

    def scalar(self, stmt: Any) -> Any:
        sql = str(stmt)
        params = stmt.compile().params
        if "count(" in sql.lower() and "platform_admins" in sql:
            return len(self.admins)
        if "count(" in sql.lower() and "platform_admin_audit_logs" in sql:
            return len(self.audit_logs)
        if "platform_admins" in sql and "email" in sql:
            target = next(iter(params.values()), None)
            for adm in self.admins.values():
                if adm.email == target:
                    return adm
            return None
        return None

    def scalars(self, stmt: Any) -> list[Any]:
        sql = str(stmt)
        if "platform_admin_audit_logs" in sql:
            return sorted(self.audit_logs, key=lambda x: x.created_at, reverse=True)
        if "platform_admins" in sql:
            return sorted(self.admins.values(), key=lambda x: x.created_at)
        return []

    def execute(self, stmt: Any, *_args: Any, **_kwargs: Any) -> Any:
        sql = str(stmt)
        if "UPDATE" in sql.upper() and "platform_admin_sessions" in sql:
            for s in self.sessions.values():
                if s.revoked_at is None:
                    s.revoked_at = now()
        return None


def _make_admin_app(
    db: _InMemoryAdminDB,
    *,
    app_env: str = "test",
    admin_origins: str = "https://admin-balanc.example",
) -> FastAPI:
    app = FastAPI()
    app.state.settings = Settings(
        _env_file=None,
        app_env=app_env,
        frontend_origins="https://balanc-amber.vercel.app",
        admin_origins=admin_origins,
        admin_api_prefix="/_platform/v1",
    )
    app.state.rate_sessions = None
    app.add_middleware(FoundationMiddleware)

    @app.exception_handler(DomainError)
    async def _on_domain_error(_request: Request, exc: DomainError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status,
            content={"error": {"code": exc.code, "message": exc.message}},
        )

    app.include_router(admin_router.router, prefix="/_platform/v1", include_in_schema=False)
    app.dependency_overrides[db_session] = lambda: db
    return app


def _sign_in_admin(
    client: TestClient,
    *,
    email: str,
    password: str,
    origin: str = "https://admin-balanc.example",
) -> tuple[str, str]:
    csrf_res = client.get("/_platform/v1/auth/csrf", headers={"Origin": origin})
    assert csrf_res.status_code == 200
    csrf_token = csrf_res.json()["csrf_token"]
    headers = {"Origin": origin, ADMIN_CSRF_HEADER: csrf_token}

    login_res = client.post(
        "/_platform/v1/auth/login",
        json={"email": email, "password": password},
        headers=headers,
    )
    assert login_res.status_code == 200
    body = login_res.json()
    assert body["status"] == "mfa_setup_required"
    secret = body["manual_secret"]
    code = pyotp.TOTP(secret).now()

    enroll_res = client.post(
        "/_platform/v1/auth/mfa/enroll-verify",
        json={"challenge_token": body["challenge_token"], "code": code},
        headers=headers,
    )
    assert enroll_res.status_code == 200
    return csrf_token, secret


def test_stealth_404_and_jwt_domain_isolation() -> None:
    db = _InMemoryAdminDB()
    app = _make_admin_app(db)

    # Customer JWT must NEVER decode as an Admin JWT.
    settings = app.state.settings
    customer_jwt = encode_access(settings, uuid4(), uuid4())
    assert decode_admin_access(settings, customer_jwt) is None

    # Public OpenAPI schema contains ZERO admin routes.
    openapi_paths = list(app.openapi()["paths"].keys())
    assert not any("_platform" in p for p in openapi_paths)

    with TestClient(app, base_url="https://testserver") as client:
        # Unauthenticated request returns 404 (not 401/403).
        r1 = client.get("/_platform/v1/dashboard")
        assert r1.status_code == 404

        # Request coming from the customer frontend origin returns 404.
        r2 = client.get(
            "/_platform/v1/auth/csrf",
            headers={"Origin": "https://balanc-amber.vercel.app"},
        )
        assert r2.status_code == 404


def test_bootstrap_first_login_2fa_enrollment_and_replay_protection() -> None:
    db = _InMemoryAdminDB()
    pwd = "FounderStrong#Password2026"
    created = bootstrap_initial_admin(
        db,  # type: ignore[arg-type]
        email="founder@balanc.example",
        password=pwd,
        name="Founder",
    )
    assert created is not None and created.role == "super_admin" and not created.mfa_verified

    # Second bootstrap call must be an idempotent no-op.
    assert (
        bootstrap_initial_admin(
            db,  # type: ignore[arg-type]
            email="attacker@balanc.example",
            password="AnotherStrong#Password2026",
        )
        is None
    )

    app = _make_admin_app(db)
    with TestClient(app, base_url="https://testserver") as client:
        csrf_token, secret = _sign_in_admin(
            client, email="founder@balanc.example", password=pwd
        )
        headers = {"Origin": "https://admin-balanc.example", ADMIN_CSRF_HEADER: csrf_token}

        me = client.get("/_platform/v1/auth/me", headers={"Origin": "https://admin-balanc.example"})
        assert me.status_code == 200
        assert me.json()["role"] == "super_admin"
        assert me.json()["mfa_verified"] is True

        # Sign out, then attempt login again: must require returning 2FA (no QR) & block replay.
        out = client.post("/_platform/v1/auth/logout", headers=headers)
        assert out.status_code == 200

        csrf2 = client.get(
            "/_platform/v1/auth/csrf", headers={"Origin": "https://admin-balanc.example"}
        ).json()["csrf_token"]
        headers2 = {"Origin": "https://admin-balanc.example", ADMIN_CSRF_HEADER: csrf2}
        login2 = client.post(
            "/_platform/v1/auth/login",
            json={"email": "founder@balanc.example", "password": pwd},
            headers=headers2,
        )
        assert login2.status_code == 200
        assert login2.json()["status"] == "mfa_required"
        assert login2.json()["otpauth_uri"] is None

        # Replaying the exact same TOTP code used seconds earlier must fail.
        replay = client.post(
            "/_platform/v1/auth/mfa/verify",
            json={
                "challenge_token": login2.json()["challenge_token"],
                "code": pyotp.TOTP(secret).now(),
            },
            headers=headers2,
        )
        assert replay.status_code == 401


def test_rbac_audit_reasons_and_csv_formula_sanitization() -> None:
    db = _InMemoryAdminDB()
    super_pwd = "FounderStrong#Password2026"
    viewer_pwd = "ViewerStrong#Password2026"
    bootstrap_initial_admin(
        db,  # type: ignore[arg-type]
        email="founder@balanc.example",
        password=super_pwd,
        name="Founder",
    )

    app = _make_admin_app(db)
    origin = "https://admin-balanc.example"

    with TestClient(app, base_url="https://testserver") as client:
        csrf_super, _ = _sign_in_admin(
            client, email="founder@balanc.example", password=super_pwd, origin=origin
        )
        h_super = {"Origin": origin, ADMIN_CSRF_HEADER: csrf_super}

        # Super admin creates a billing_viewer admin (requires valid reason >= 5 chars).
        bad_reason = client.post(
            "/_platform/v1/admins",
            json={
                "email": "finance@balanc.example",
                "name": "Finance",
                "role": "billing_viewer",
                "password": viewer_pwd,
                "reason": "no",
            },
            headers=h_super,
        )
        assert bad_reason.status_code == 422

        created_viewer = client.post(
            "/_platform/v1/admins",
            json={
                "email": "finance@balanc.example",
                "name": "Finance",
                "role": "billing_viewer",
                "password": viewer_pwd,
                "reason": "Onboarding finance reviewer",
            },
            headers=h_super,
        )
        assert created_viewer.status_code == 201
        assert any(log.action == "admin_team.create" for log in db.audit_logs)

        # Logout super admin, sign in as billing_viewer.
        client.post("/_platform/v1/auth/logout", headers=h_super)
        csrf_viewer, _ = _sign_in_admin(
            client, email="finance@balanc.example", password=viewer_pwd, origin=origin
        )
        h_viewer = {"Origin": origin, ADMIN_CSRF_HEADER: csrf_viewer}

        # billing_viewer can read dashboard & subscriptions CSV, but is blocked (403) from
        # user ops, plan overrides, and Admin Team management.
        with patch.object(
            admin_service,
            "get_dashboard_snapshot",
            return_value={"users": {"total_users": 3}},
        ):
            dash = client.get("/_platform/v1/dashboard", headers={"Origin": origin})
            assert dash.status_code == 200

        with patch.object(
            admin_service,
            "list_subscriptions",
            return_value={
                "total": 1,
                "summary": {},
                "items": [
                    {
                        "id": "cs_1",
                        "source": "stripe_checkout",
                        "user_email": "=CMD|' /C calc'!A0",
                        "workspace_name": "+Evil Co",
                        "plan": "growth",
                        "status": "claimed",
                        "amount_paid_cents": 49900,
                        "currency": "usd",
                        "created_at": now().isoformat(),
                    }
                ],
            },
        ):
            csv_res = client.get(
                "/_platform/v1/subscriptions/export.csv", headers={"Origin": origin}
            )
            assert csv_res.status_code == 200
            assert "'=CMD|" in csv_res.text
            assert "'+Evil Co" in csv_res.text

        assert client.get("/_platform/v1/users", headers={"Origin": origin}).status_code == 403
        assert client.get("/_platform/v1/admins", headers={"Origin": origin}).status_code == 403
        assert (
            client.post(
                f"/_platform/v1/workspaces/{uuid4()}/plan-override",
                json={"plan": "enterprise", "status": "active", "reason": "Unauthorized override"},
                headers=h_viewer,
            ).status_code
            == 403
        )


def test_error_capture_location_feature_and_secret_scrubbing() -> None:
    from ledgerpilot.platform_admin.error_capture import (
        extract_error_location,
        infer_feature,
        scrub_text,
    )

    assert infer_feature("/api/v1/businesses/abc/supplier-portals/123/sync") == "Supplier Portals"
    assert infer_feature("/api/v1/businesses/abc/refunds") == "Payments & Refunds"
    assert infer_feature("/api/v1/businesses/abc/helper/ask") == "Pilo Helper"
    assert infer_feature("/api/v1/auth/login") == "Authentication"

    scrubbed = scrub_text(
        "Failed calling Stripe with sk_test_supersecretkey12345 and "
        "Authorization: Bearer eyJhbGciOi.secret.sig password=mysecret"
    )
    assert "sk_test_supersecretkey12345" not in scrubbed
    assert "eyJhbGciOi" not in scrubbed
    assert "mysecret" not in scrubbed

    try:
        raise ValueError("Sample broken refund calculation")
    except ValueError as exc:
        sfile, sline, sfn, cline, tb = extract_error_location(exc)
        assert sfile is not None and "test_platform_admin.py" in sfile
        assert sline is not None and sline > 0
        assert sfn == "test_error_capture_location_feature_and_secret_scrubbing"
        assert cline is not None and "Sample broken refund calculation" in cline
        assert tb is not None and "ValueError: Sample broken refund calculation" in tb


def test_error_logs_endpoints_rbac_and_detail() -> None:
    db = _InMemoryAdminDB()
    super_pwd = "FounderStrong#Password2026"
    bootstrap_initial_admin(
        db,  # type: ignore[arg-type]
        email="founder@balanc.example",
        password=super_pwd,
        name="Founder",
    )
    app = _make_admin_app(db)
    origin = "https://admin-balanc.example"
    err_id = uuid4()

    with TestClient(app, base_url="https://testserver") as client:
        csrf_super, _ = _sign_in_admin(
            client, email="founder@balanc.example", password=super_pwd, origin=origin
        )
        h_super = {"Origin": origin, ADMIN_CSRF_HEADER: csrf_super}

        sample_list = {
            "total": 1,
            "summary": {
                "open_count": 1,
                "errors_24h": 1,
                "critical_5xx_24h": 1,
                "affected_users_24h": 1,
            },
            "features": ["Payments & Refunds"],
            "items": [
                {
                    "id": str(err_id),
                    "request_id": "req-12345",
                    "severity": "error",
                    "status_code": 500,
                    "error_code": "ERR_INTERNAL",
                    "error_type": "KeyError",
                    "message": "KeyError: 'credit_note_id'",
                    "feature": "Payments & Refunds",
                    "method": "POST",
                    "path": "/api/v1/businesses/b1/refunds",
                    "user_email": "owner@carshop.pk",
                    "workspace_name": "The car shop",
                    "source_file": "ledgerpilot/trade/router.py",
                    "source_line": 412,
                    "source_function": "record_refund",
                    "code_line": "cid = payload['credit_note_id']",
                    "resolved": False,
                    "created_at": now().isoformat(),
                }
            ],
        }
        sample_detail = {
            **sample_list["items"][0],
            "traceback_text": "Traceback (most recent call last):\n  KeyError: 'credit_note_id'",
            "details": {"ip_address": "10.0.0.5"},
            "resolved_by_email": None,
        }

        with (
            patch.object(admin_service, "list_error_logs", return_value=sample_list),
            patch.object(admin_service, "get_error_log_detail", return_value=sample_detail),
            patch.object(
                admin_service,
                "set_error_log_resolved",
                return_value={"error_id": str(err_id), "resolved": True},
            ),
        ):
            r_list = client.get("/_platform/v1/error-logs", headers={"Origin": origin})
            assert r_list.status_code == 200
            assert r_list.json()["items"][0]["user_email"] == "owner@carshop.pk"
            assert r_list.json()["items"][0]["source_line"] == 412

            r_det = client.get(f"/_platform/v1/error-logs/{err_id}", headers={"Origin": origin})
            assert r_det.status_code == 200
            assert "traceback_text" in r_det.json()

            r_res = client.post(
                f"/_platform/v1/error-logs/{err_id}/resolve",
                json={"reason": "Fixed in commit abc1234"},
                headers=h_super,
            )
            assert r_res.status_code == 200
            assert r_res.json()["resolved"] is True


def test_has_paid_subscription_isolates_plan_override_errors_in_savepoint() -> None:
    """If app.active_plan_override fails (e.g. missing grant), the outer PG tx must stay healthy."""
    from contextlib import contextmanager
    from types import SimpleNamespace

    from ledgerpilot.tenancy.service import has_paid_subscription

    class FakePostgresSession:
        def __init__(self) -> None:
            self.aborted = False
            self.in_savepoint = False
            self.savepoints_used = 0

        @contextmanager
        def begin_nested(self):
            self.savepoints_used += 1
            prev_aborted = self.aborted
            self.in_savepoint = True
            try:
                yield self
            except Exception:
                # PostgreSQL ROLLBACK TO SAVEPOINT clears the sub-transaction failure
                self.aborted = prev_aborted
                raise
            finally:
                self.in_savepoint = False

        def execute(self, stmt, params=None):
            if self.aborted:
                raise RuntimeError("InFailedSqlTransaction (25P02)")
            sql = str(stmt)
            if "active_plan_override" in sql:
                self.aborted = True
                raise PermissionError("permission denied for function active_plan_override")
            if "stripe_entitlement" in sql:
                return SimpleNamespace(scalar_one_or_none=lambda: {"status": "active"})
            return SimpleNamespace(scalar_one_or_none=lambda: None)

    db = FakePostgresSession()
    assert has_paid_subscription(db, uuid4()) is True  # type: ignore[arg-type]
    assert db.savepoints_used == 1
    assert db.aborted is False
