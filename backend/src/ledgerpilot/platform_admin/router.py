"""Stealth FastAPI router for the Platform Admin Panel (excluded from public OpenAPI)."""

from __future__ import annotations

from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import PlainTextResponse

from ledgerpilot.identity.dependencies import DB
from ledgerpilot.platform_admin import service
from ledgerpilot.platform_admin.dependencies import (
    AdminIdentity,
    AdminPrincipal,
    require_admin_roles,
    verify_admin_origin,
)
from ledgerpilot.platform_admin.models import PlatformAdmin
from ledgerpilot.platform_admin.schemas import (
    AdminAuditListOut,
    AdminAuditLogOut,
    AdminCreateIn,
    AdminCsrfOut,
    AdminLoginIn,
    AdminLoginOut,
    AdminMfaVerifyIn,
    AdminPlanOverrideIn,
    AdminProfileOut,
    AdminQuotaUpdateIn,
    AdminReasonIn,
    AdminRole,
    AdminTeamListOut,
    AdminUpdateIn,
)
from ledgerpilot.platform_admin.security import (
    ADMIN_ACCESS_COOKIE,
    ADMIN_CSRF_COOKIE,
    ADMIN_CSRF_HEADER,
    opaque,
)

router = APIRouter(tags=["platform-admin"], include_in_schema=False)

AnyAdmin = Annotated[
    AdminPrincipal, Depends(require_admin_roles("super_admin", "support_ops", "billing_viewer"))
]
OpsAdmin = Annotated[AdminPrincipal, Depends(require_admin_roles("super_admin", "support_ops"))]
SuperAdmin = Annotated[AdminPrincipal, Depends(require_admin_roles("super_admin"))]


def _client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd:
        return fwd.split(",")[0].strip()[:64]
    return (request.client.host if request.client else "unknown")[:64]


def _set_admin_cookies(
    request: Request, response: Response, *, access_token: str | None, csrf_token: str
) -> None:
    settings = request.app.state.settings
    samesite = settings.cookie_samesite
    response.set_cookie(
        ADMIN_CSRF_COOKIE,
        csrf_token,
        max_age=settings.admin_session_ttl_seconds,
        secure=True,
        httponly=True,
        samesite=samesite,
        path="/",
    )
    if access_token is not None:
        response.set_cookie(
            ADMIN_ACCESS_COOKIE,
            access_token,
            max_age=settings.admin_session_ttl_seconds,
            secure=True,
            httponly=True,
            samesite=samesite,
            path="/",
        )
    response.headers["Cache-Control"] = "no-store"


def _clear_admin_cookies(request: Request, response: Response) -> None:
    samesite = request.app.state.settings.cookie_samesite
    for name in (ADMIN_ACCESS_COOKIE, ADMIN_CSRF_COOKIE):
        response.delete_cookie(name, path="/", secure=True, httponly=True, samesite=samesite)
    response.headers["Cache-Control"] = "no-store"


def _profile(admin: PlatformAdmin) -> AdminProfileOut:
    return AdminProfileOut(
        id=admin.id,
        email=admin.email,
        name=admin.name,
        role=cast(AdminRole, admin.role),
        mfa_verified=admin.mfa_verified,
        active=admin.active,
        last_login_at=admin.last_login_at,
        created_at=admin.created_at,
    )


# ---------------------------------------------------------------------------
# Auth & 2FA
# ---------------------------------------------------------------------------


@router.get("/auth/csrf", response_model=AdminCsrfOut)
def admin_csrf(request: Request, response: Response) -> AdminCsrfOut:
    verify_admin_origin(request)
    token = request.cookies.get(ADMIN_CSRF_COOKIE) or opaque()
    _set_admin_cookies(request, response, access_token=None, csrf_token=token)
    return AdminCsrfOut(csrf_token=token)


@router.post("/auth/login", response_model=AdminLoginOut)
def admin_login(data: AdminLoginIn, request: Request, response: Response, db: DB) -> AdminLoginOut:
    verify_admin_origin(request)
    response.headers["Cache-Control"] = "no-store"
    return service.start_admin_login(
        db, request.app.state.settings, data, ip_address=_client_ip(request)
    )


@router.post("/auth/mfa/enroll-verify", response_model=AdminProfileOut)
def admin_mfa_enroll_verify(
    data: AdminMfaVerifyIn, request: Request, response: Response, db: DB
) -> AdminProfileOut:
    verify_admin_origin(request)
    csrf_in = request.headers.get(ADMIN_CSRF_HEADER, "") or request.cookies.get(
        ADMIN_CSRF_COOKIE, ""
    )
    admin, jwt_token, csrf = service.complete_mfa_enrollment(
        db,
        request.app.state.settings,
        challenge_token=data.challenge_token,
        code=data.code,
        csrf_token=csrf_in,
        ip_address=_client_ip(request),
        user_agent=request.headers.get("user-agent", ""),
    )
    _set_admin_cookies(request, response, access_token=jwt_token, csrf_token=csrf)
    return _profile(admin)


@router.post("/auth/mfa/verify", response_model=AdminProfileOut)
def admin_mfa_verify(
    data: AdminMfaVerifyIn, request: Request, response: Response, db: DB
) -> AdminProfileOut:
    verify_admin_origin(request)
    csrf_in = request.headers.get(ADMIN_CSRF_HEADER, "") or request.cookies.get(
        ADMIN_CSRF_COOKIE, ""
    )
    admin, jwt_token, csrf = service.verify_mfa_login(
        db,
        request.app.state.settings,
        challenge_token=data.challenge_token,
        code=data.code,
        csrf_token=csrf_in,
        ip_address=_client_ip(request),
        user_agent=request.headers.get("user-agent", ""),
    )
    _set_admin_cookies(request, response, access_token=jwt_token, csrf_token=csrf)
    return _profile(admin)


@router.get("/auth/me", response_model=AdminProfileOut)
def admin_me(identity: AdminIdentity, response: Response) -> AdminProfileOut:
    response.headers["Cache-Control"] = "no-store"
    return _profile(identity.admin)


@router.post("/auth/logout")
def admin_logout(
    identity: AdminIdentity, request: Request, response: Response, db: DB
) -> dict[str, str]:
    service.logout_admin_session(
        db, identity.admin, identity.session, ip_address=_client_ip(request)
    )
    _clear_admin_cookies(request, response)
    return {"status": "signed_out"}


# ---------------------------------------------------------------------------
# Module 1: Executive Dashboard
# ---------------------------------------------------------------------------


@router.get("/dashboard")
def admin_dashboard(_identity: AnyAdmin, db: DB) -> dict[str, Any]:
    return service.get_dashboard_snapshot(db)


# ---------------------------------------------------------------------------
# Module 2: Users & Login Activity
# ---------------------------------------------------------------------------


@router.get("/users")
def admin_list_users(
    _identity: OpsAdmin,
    db: DB,
    search: str = Query(default="", max_length=120),
    status: str = Query(default="all", max_length=24),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    return service.list_users(db, search=search, status=status, limit=limit, offset=offset)


@router.get("/users/export.csv")
def admin_export_users_csv(
    identity: OpsAdmin,
    request: Request,
    db: DB,
    search: str = Query(default="", max_length=120),
    status: str = Query(default="all", max_length=24),
) -> PlainTextResponse:
    data = service.list_users(db, search=search, status=status, limit=200, offset=0)
    rows = [
        [
            u.get("id"),
            u.get("email"),
            u.get("verified"),
            u.get("suspended"),
            u.get("mfa_enabled"),
            u.get("google_linked"),
            u.get("active_sessions"),
            u.get("login_count"),
            u.get("workspace_count"),
            u.get("last_login_at"),
            u.get("created_at"),
        ]
        for u in data.get("items", [])
    ]
    service.record_audit(
        db,
        admin=identity.admin,
        action="users.export_csv",
        target_type="export",
        details={"row_count": len(rows), "status": status},
        ip_address=_client_ip(request),
    )
    csv_body = service.render_csv(
        [
            "user_id",
            "email",
            "verified",
            "suspended",
            "mfa_enabled",
            "google_linked",
            "active_sessions",
            "login_count",
            "workspace_count",
            "last_login_at",
            "created_at",
        ],
        rows,
    )
    return PlainTextResponse(
        content=csv_body,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="platform-users.csv"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/users/{user_id}")
def admin_user_detail(user_id: UUID, _identity: OpsAdmin, db: DB) -> dict[str, Any]:
    return service.get_user_detail(db, user_id)


@router.post("/users/{user_id}/suspend")
def admin_suspend_user(
    user_id: UUID, body: AdminReasonIn, identity: OpsAdmin, request: Request, db: DB
) -> dict[str, object]:
    return service.set_user_suspended(
        db,
        identity.admin,
        user_id=user_id,
        suspended=True,
        reason=body.reason,
        ip_address=_client_ip(request),
    )


@router.post("/users/{user_id}/unsuspend")
def admin_unsuspend_user(
    user_id: UUID, body: AdminReasonIn, identity: OpsAdmin, request: Request, db: DB
) -> dict[str, object]:
    return service.set_user_suspended(
        db,
        identity.admin,
        user_id=user_id,
        suspended=False,
        reason=body.reason,
        ip_address=_client_ip(request),
    )


@router.post("/users/{user_id}/revoke-sessions")
def admin_revoke_user_sessions(
    user_id: UUID, body: AdminReasonIn, identity: OpsAdmin, request: Request, db: DB
) -> dict[str, object]:
    return service.revoke_user_sessions(
        db,
        identity.admin,
        user_id=user_id,
        reason=body.reason,
        ip_address=_client_ip(request),
    )


@router.post("/users/{user_id}/verify-email")
def admin_verify_user_email(
    user_id: UUID, body: AdminReasonIn, identity: OpsAdmin, request: Request, db: DB
) -> dict[str, object]:
    return service.verify_user_email(
        db,
        identity.admin,
        user_id=user_id,
        reason=body.reason,
        ip_address=_client_ip(request),
    )


# ---------------------------------------------------------------------------
# Module 3: Workspaces & Teams
# ---------------------------------------------------------------------------


@router.get("/workspaces")
def admin_list_workspaces(
    _identity: AnyAdmin,
    db: DB,
    search: str = Query(default="", max_length=120),
    plan: str = Query(default="all", max_length=24),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    return service.list_workspaces(db, search=search, plan=plan, limit=limit, offset=offset)


@router.get("/workspaces/export.csv")
def admin_export_workspaces_csv(
    identity: AnyAdmin,
    request: Request,
    db: DB,
    search: str = Query(default="", max_length=120),
    plan: str = Query(default="all", max_length=24),
) -> PlainTextResponse:
    data = service.list_workspaces(db, search=search, plan=plan, limit=200, offset=0)
    rows = [
        [
            w.get("id"),
            w.get("name"),
            w.get("owner_email"),
            w.get("currency"),
            w.get("jurisdiction"),
            w.get("basis"),
            w.get("member_count"),
            w.get("plan"),
            w.get("plan_status"),
            w.get("ai_spend_mtd_usd"),
            w.get("created_at"),
        ]
        for w in data.get("items", [])
    ]
    service.record_audit(
        db,
        admin=identity.admin,
        action="workspaces.export_csv",
        target_type="export",
        details={"row_count": len(rows), "plan": plan},
        ip_address=_client_ip(request),
    )
    csv_body = service.render_csv(
        [
            "business_id",
            "name",
            "owner_email",
            "currency",
            "jurisdiction",
            "basis",
            "member_count",
            "plan",
            "plan_status",
            "ai_spend_mtd_usd",
            "created_at",
        ],
        rows,
    )
    return PlainTextResponse(
        content=csv_body,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="platform-workspaces.csv"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/workspaces/{business_id}")
def admin_workspace_detail(business_id: UUID, _identity: AnyAdmin, db: DB) -> dict[str, Any]:
    return service.get_workspace_detail(db, business_id)


@router.post("/workspaces/{business_id}/plan-override")
def admin_plan_override(
    business_id: UUID,
    body: AdminPlanOverrideIn,
    identity: SuperAdmin,
    request: Request,
    db: DB,
) -> dict[str, Any]:
    return service.upsert_plan_override(
        db,
        identity.admin,
        business_id=business_id,
        payload=body,
        ip_address=_client_ip(request),
    )


@router.patch("/workspaces/{business_id}/quotas")
def admin_update_quotas(
    business_id: UUID,
    body: AdminQuotaUpdateIn,
    identity: OpsAdmin,
    request: Request,
    db: DB,
) -> dict[str, Any]:
    return service.update_workspace_quotas(
        db,
        identity.admin,
        business_id=business_id,
        payload=body,
        ip_address=_client_ip(request),
    )


# ---------------------------------------------------------------------------
# Module 4: Subscriptions, Plans & Revenue
# ---------------------------------------------------------------------------


@router.get("/subscriptions")
def admin_list_subscriptions(
    _identity: AnyAdmin,
    db: DB,
    plan: str = Query(default="all", max_length=24),
    status: str = Query(default="all", max_length=24),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    return service.list_subscriptions(db, plan=plan, status=status, limit=limit, offset=offset)


@router.get("/subscriptions/export.csv")
def admin_export_subscriptions_csv(
    identity: AnyAdmin,
    request: Request,
    db: DB,
    plan: str = Query(default="all", max_length=24),
    status: str = Query(default="all", max_length=24),
) -> PlainTextResponse:
    data = service.list_subscriptions(db, plan=plan, status=status, limit=200, offset=0)
    rows = [
        [
            s.get("id"),
            s.get("source"),
            s.get("user_email"),
            s.get("workspace_name"),
            s.get("plan"),
            s.get("status"),
            s.get("amount_paid_cents"),
            s.get("currency"),
            s.get("created_at"),
        ]
        for s in data.get("items", [])
    ]
    service.record_audit(
        db,
        admin=identity.admin,
        action="subscriptions.export_csv",
        target_type="export",
        details={"row_count": len(rows), "plan": plan, "status": status},
        ip_address=_client_ip(request),
    )
    csv_body = service.render_csv(
        [
            "id",
            "source",
            "user_email",
            "workspace_name",
            "plan",
            "status",
            "amount_paid_cents",
            "currency",
            "created_at",
        ],
        rows,
    )
    return PlainTextResponse(
        content=csv_body,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="platform-subscriptions.csv"',
            "Cache-Control": "no-store",
        },
    )


# ---------------------------------------------------------------------------
# Module 5: System Health & Usage Ops
# ---------------------------------------------------------------------------


@router.get("/system-health")
def admin_system_health(_identity: OpsAdmin, db: DB) -> dict[str, Any]:
    return service.get_system_health(db)


# ---------------------------------------------------------------------------
# Module 5b: Live Error Logs & Stack Traces
# ---------------------------------------------------------------------------


@router.get("/error-logs")
def admin_list_error_logs(
    _identity: OpsAdmin,
    db: DB,
    search: str = Query(default="", max_length=160),
    severity: str = Query(default="all", max_length=16),
    feature: str = Query(default="all", max_length=80),
    resolved: str = Query(default="open", max_length=16),
    limit: int = Query(default=60, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    return service.list_error_logs(
        db,
        search=search,
        severity=severity,
        feature=feature,
        resolved=resolved,
        limit=limit,
        offset=offset,
    )


@router.get("/error-logs/export.csv")
def admin_export_error_logs_csv(
    identity: OpsAdmin,
    request: Request,
    db: DB,
    search: str = Query(default="", max_length=160),
    severity: str = Query(default="all", max_length=16),
    feature: str = Query(default="all", max_length=80),
    resolved: str = Query(default="all", max_length=16),
) -> PlainTextResponse:
    data = service.list_error_logs(
        db,
        search=search,
        severity=severity,
        feature=feature,
        resolved=resolved,
        limit=200,
        offset=0,
    )
    rows = [
        [
            e.get("created_at"),
            e.get("severity"),
            e.get("status_code"),
            e.get("feature"),
            e.get("user_email"),
            e.get("workspace_name"),
            e.get("error_code"),
            e.get("error_type"),
            f"{e.get('source_file') or ''}:{e.get('source_line') or ''}",
            e.get("source_function"),
            e.get("method"),
            e.get("path"),
            e.get("message"),
            e.get("request_id"),
            e.get("resolved"),
        ]
        for e in data.get("items", [])
    ]
    service.record_audit(
        db,
        admin=identity.admin,
        action="error_logs.export_csv",
        target_type="export",
        details={"row_count": len(rows), "severity": severity, "feature": feature},
        ip_address=_client_ip(request),
    )
    csv_body = service.render_csv(
        [
            "timestamp",
            "severity",
            "status_code",
            "feature",
            "user_email",
            "workspace_name",
            "error_code",
            "error_type",
            "location",
            "function",
            "method",
            "path",
            "message",
            "support_reference",
            "resolved",
        ],
        rows,
    )
    return PlainTextResponse(
        content=csv_body,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="platform-error-logs.csv"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/error-logs/{error_id}")
def admin_error_log_detail(error_id: UUID, _identity: OpsAdmin, db: DB) -> dict[str, Any]:
    return service.get_error_log_detail(db, error_id)


@router.post("/error-logs/{error_id}/resolve")
def admin_resolve_error_log(
    error_id: UUID, body: AdminReasonIn, identity: OpsAdmin, request: Request, db: DB
) -> dict[str, object]:
    return service.set_error_log_resolved(
        db,
        identity.admin,
        error_id=error_id,
        resolved=True,
        reason=body.reason,
        ip_address=_client_ip(request),
    )


@router.post("/error-logs/{error_id}/reopen")
def admin_reopen_error_log(
    error_id: UUID, body: AdminReasonIn, identity: OpsAdmin, request: Request, db: DB
) -> dict[str, object]:
    return service.set_error_log_resolved(
        db,
        identity.admin,
        error_id=error_id,
        resolved=False,
        reason=body.reason,
        ip_address=_client_ip(request),
    )


# ---------------------------------------------------------------------------
# Module 6: Admin Audit Log & Admin Team
# ---------------------------------------------------------------------------


@router.get("/audit-logs", response_model=AdminAuditListOut)
def admin_audit_logs(
    _identity: OpsAdmin,
    db: DB,
    q: str = Query(default="", max_length=120),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> AdminAuditListOut:
    total, rows = service.list_audit_logs(db, action_filter=q, limit=limit, offset=offset)
    return AdminAuditListOut(
        total=total,
        items=[
            AdminAuditLogOut(
                id=r.id,
                admin_id=r.admin_id,
                admin_email=r.admin_email,
                admin_role=r.admin_role,
                action=r.action,
                target_type=r.target_type,
                target_id=r.target_id,
                reason=r.reason,
                details=r.details or {},
                ip_address=r.ip_address,
                created_at=r.created_at,
            )
            for r in rows
        ],
    )


@router.get("/admins", response_model=AdminTeamListOut)
def admin_list_team(_identity: SuperAdmin, db: DB) -> AdminTeamListOut:
    return AdminTeamListOut(items=[_profile(a) for a in service.list_admin_team(db)])


@router.post("/admins", response_model=AdminProfileOut, status_code=201)
def admin_create_team_member(
    body: AdminCreateIn, identity: SuperAdmin, request: Request, db: DB
) -> AdminProfileOut:
    created = service.create_admin_member(db, identity.admin, body, ip_address=_client_ip(request))
    return _profile(created)


@router.patch("/admins/{admin_id}", response_model=AdminProfileOut)
def admin_update_team_member(
    admin_id: UUID, body: AdminUpdateIn, identity: SuperAdmin, request: Request, db: DB
) -> AdminProfileOut:
    updated = service.update_admin_member(
        db, identity.admin, admin_id, body, ip_address=_client_ip(request)
    )
    return _profile(updated)


@router.post("/admins/{admin_id}/reset-mfa", response_model=AdminProfileOut)
def admin_reset_team_mfa(
    admin_id: UUID, body: AdminReasonIn, identity: SuperAdmin, request: Request, db: DB
) -> AdminProfileOut:
    updated = service.reset_admin_mfa(
        db, identity.admin, admin_id, reason=body.reason, ip_address=_client_ip(request)
    )
    return _profile(updated)
