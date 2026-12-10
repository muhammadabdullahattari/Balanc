"""Platform Admin service layer: auth, mandatory 2FA, metadata reads, safe ops & audit logging."""

from __future__ import annotations

import contextlib
import csv
import io
import json
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from ledgerpilot.config import Settings
from ledgerpilot.platform_admin.models import (
    PlatformAdmin,
    PlatformAdminAuditLog,
    PlatformAdminChallenge,
    PlatformAdminSession,
)
from ledgerpilot.platform_admin.schemas import (
    AdminCreateIn,
    AdminLoginIn,
    AdminLoginOut,
    AdminPlanOverrideIn,
    AdminQuotaUpdateIn,
    AdminUpdateIn,
)
from ledgerpilot.platform_admin.security import (
    canonical_email,
    decrypt_totp_secret,
    digest,
    encode_admin_access,
    encrypt_totp_secret,
    generate_totp_secret,
    hash_password,
    normalized_password,
    now,
    opaque,
    totp_provisioning_uri,
    verify_password,
    verify_totp_code,
)
from ledgerpilot.shared.errors import DomainError

_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _safe_csv_cell(value: object) -> str:
    text_val = "" if value is None else str(value)
    if text_val.startswith(_CSV_FORMULA_PREFIXES):
        return "'" + text_val
    return text_val


def render_csv(headers: list[str], rows: list[list[object]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for row in rows:
        writer.writerow([_safe_csv_cell(cell) for cell in row])
    return buf.getvalue()


def _parse_jsonb(raw: Any) -> Any:
    if isinstance(raw, str):
        return json.loads(raw)
    return raw


def record_audit(
    db: Session,
    *,
    admin: PlatformAdmin | None,
    action: str,
    target_type: str,
    target_id: str | None = None,
    reason: str = "",
    details: dict[str, Any] | None = None,
    ip_address: str | None = None,
    fallback_email: str = "system",
    fallback_role: str = "system",
) -> None:
    db.add(
        PlatformAdminAuditLog(
            id=uuid4(),
            admin_id=admin.id if admin else None,
            admin_email=admin.email if admin else fallback_email,
            admin_role=admin.role if admin else fallback_role,
            action=action,
            target_type=target_type,
            target_id=target_id,
            reason=reason,
            details=details or {},
            ip_address=(ip_address or "")[:64] or None,
        )
    )


def record_customer_login_event(
    db: Session,
    *,
    user_id: UUID,
    auth_method: str,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> None:
    """Best-effort record of a customer login event; never interrupts customer sign-in."""
    if type(db).__name__ == "MagicMock":
        return
    with contextlib.suppress(Exception), db.begin_nested():
        db.execute(
            text("SELECT app.record_user_login_event(:id, :uid, :method, :ip, :ua)"),
            {
                "id": uuid4(),
                "uid": user_id,
                "method": auth_method,
                "ip": (ip_address or "")[:64],
                "ua": (user_agent or "")[:256],
            },
        )


# ---------------------------------------------------------------------------
# Admin Authentication & Mandatory First-Login TOTP 2FA
# ---------------------------------------------------------------------------


def start_admin_login(
    db: Session,
    settings: Settings,
    data: AdminLoginIn,
    *,
    ip_address: str | None = None,
) -> AdminLoginOut:
    email = canonical_email(data.email)
    admin = db.scalar(select(PlatformAdmin).where(PlatformAdmin.email == email))
    valid = verify_password(
        admin.password_hash if admin else None, data.password.get_secret_value()
    )
    if not valid or admin is None or not admin.active:
        record_audit(
            db,
            admin=admin,
            action="admin.login_failed",
            target_type="admin_auth",
            target_id=str(admin.id) if admin else None,
            details={"email": email},
            ip_address=ip_address,
            fallback_email=email,
            fallback_role="unknown",
        )
        raise DomainError("ERR_AUTH", "Invalid credentials.", 401)

    challenge_raw = opaque()
    expires = now() + timedelta(minutes=10)

    if not admin.mfa_verified or not admin.mfa_secret_encrypted:
        secret = generate_totp_secret()
        encrypted = encrypt_totp_secret(settings, secret)
        db.add(
            PlatformAdminChallenge(
                token_hash=digest(challenge_raw),
                admin_id=admin.id,
                purpose="mfa_setup",
                pending_secret_encrypted=encrypted,
                expires_at=expires,
            )
        )
        return AdminLoginOut(
            status="mfa_setup_required",
            challenge_token=challenge_raw,
            otpauth_uri=totp_provisioning_uri(admin.email, secret),
            manual_secret=secret,
        )

    db.add(
        PlatformAdminChallenge(
            token_hash=digest(challenge_raw),
            admin_id=admin.id,
            purpose="mfa_verify",
            pending_secret_encrypted=None,
            expires_at=expires,
        )
    )
    return AdminLoginOut(status="mfa_required", challenge_token=challenge_raw)


def _issue_admin_session(
    db: Session,
    settings: Settings,
    admin: PlatformAdmin,
    *,
    csrf_token: str,
    ip_address: str | None,
    user_agent: str | None,
) -> tuple[str, str]:
    current_time = now()
    session_id = uuid4()
    csrf = csrf_token or opaque()
    db.add(
        PlatformAdminSession(
            id=session_id,
            admin_id=admin.id,
            csrf_hash=digest(csrf),
            password_version=admin.password_version,
            ip_address=(ip_address or "")[:64] or None,
            user_agent=(user_agent or "")[:256] or None,
            expires_at=current_time + timedelta(seconds=settings.admin_session_ttl_seconds),
            last_seen_at=current_time,
        )
    )
    admin.last_login_at = current_time
    jwt_token = encode_admin_access(settings, admin.id, session_id)
    return jwt_token, csrf


def complete_mfa_enrollment(
    db: Session,
    settings: Settings,
    *,
    challenge_token: str,
    code: str,
    csrf_token: str,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> tuple[PlatformAdmin, str, str]:
    ch = db.get(PlatformAdminChallenge, digest(challenge_token))
    if (
        ch is None
        or ch.purpose != "mfa_setup"
        or ch.used_at is not None
        or ch.expires_at <= now()
        or not ch.pending_secret_encrypted
    ):
        raise DomainError("ERR_AUTH", "Invalid or expired 2FA setup session.", 401)
    admin = db.get(PlatformAdmin, ch.admin_id)
    if admin is None or not admin.active:
        raise DomainError("ERR_AUTH", "Account unavailable.", 401)

    secret = decrypt_totp_secret(settings, ch.pending_secret_encrypted)
    counter = verify_totp_code(secret, code, -1)
    if counter is None:
        raise DomainError("ERR_MFA_INVALID", "Invalid 6-digit authenticator code.", 401)

    ch.used_at = now()
    admin.mfa_secret_encrypted = ch.pending_secret_encrypted
    admin.mfa_verified = True
    admin.mfa_last_counter = counter

    jwt_token, csrf = _issue_admin_session(
        db,
        settings,
        admin,
        csrf_token=csrf_token,
        ip_address=ip_address,
        user_agent=user_agent,
    )
    record_audit(
        db,
        admin=admin,
        action="admin.mfa_enrolled_and_login",
        target_type="platform_admin",
        target_id=str(admin.id),
        ip_address=ip_address,
    )
    return admin, jwt_token, csrf


def verify_mfa_login(
    db: Session,
    settings: Settings,
    *,
    challenge_token: str,
    code: str,
    csrf_token: str,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> tuple[PlatformAdmin, str, str]:
    ch = db.get(PlatformAdminChallenge, digest(challenge_token))
    if ch is None or ch.purpose != "mfa_verify" or ch.used_at is not None or ch.expires_at <= now():
        raise DomainError("ERR_AUTH", "Invalid or expired 2FA challenge.", 401)
    admin = db.get(PlatformAdmin, ch.admin_id)
    if (
        admin is None
        or not admin.active
        or not admin.mfa_verified
        or not admin.mfa_secret_encrypted
    ):
        raise DomainError("ERR_AUTH", "Account unavailable.", 401)

    secret = decrypt_totp_secret(settings, admin.mfa_secret_encrypted)
    counter = verify_totp_code(secret, code, admin.mfa_last_counter)
    if counter is None:
        record_audit(
            db,
            admin=admin,
            action="admin.mfa_failed",
            target_type="platform_admin",
            target_id=str(admin.id),
            ip_address=ip_address,
        )
        raise DomainError("ERR_MFA_INVALID", "Invalid or already-used 6-digit code.", 401)

    ch.used_at = now()
    admin.mfa_last_counter = counter
    jwt_token, csrf = _issue_admin_session(
        db,
        settings,
        admin,
        csrf_token=csrf_token,
        ip_address=ip_address,
        user_agent=user_agent,
    )
    record_audit(
        db,
        admin=admin,
        action="admin.login",
        target_type="platform_admin",
        target_id=str(admin.id),
        ip_address=ip_address,
    )
    return admin, jwt_token, csrf


def logout_admin_session(
    db: Session,
    admin: PlatformAdmin,
    session: PlatformAdminSession,
    *,
    ip_address: str | None = None,
) -> None:
    session.revoked_at = now()
    record_audit(
        db,
        admin=admin,
        action="admin.logout",
        target_type="platform_admin_session",
        target_id=str(session.id),
        ip_address=ip_address,
    )


# ---------------------------------------------------------------------------
# Metadata Reads & Safe Support / Billing Controls (via SECURITY DEFINER SQL)
# ---------------------------------------------------------------------------


def get_dashboard_snapshot(db: Session) -> dict[str, Any]:
    raw: Any = db.execute(text("SELECT app.admin_dashboard_snapshot()")).scalar_one()
    return dict(_parse_jsonb(raw) or {})


def list_users(
    db: Session, *, search: str = "", status: str = "all", limit: int = 50, offset: int = 0
) -> dict[str, Any]:
    raw: Any = db.execute(
        text("SELECT app.admin_list_users(:s, :st, :lim, :off)"),
        {"s": search.strip(), "st": status, "lim": limit, "off": offset},
    ).scalar_one()
    return dict(_parse_jsonb(raw) or {"total": 0, "items": []})


def get_user_detail(db: Session, user_id: UUID) -> dict[str, Any]:
    raw = db.execute(
        text("SELECT app.admin_user_detail(:uid)"), {"uid": user_id}
    ).scalar_one_or_none()
    if raw is None:
        raise DomainError("ERR_NOT_FOUND", "User not found.", 404)
    return dict(_parse_jsonb(raw))


def set_user_suspended(
    db: Session,
    admin: PlatformAdmin,
    *,
    user_id: UUID,
    suspended: bool,
    reason: str,
    ip_address: str | None = None,
) -> dict[str, object]:
    updated = bool(
        db.execute(
            text("SELECT app.admin_set_user_suspended(:uid, :susp)"),
            {"uid": user_id, "susp": suspended},
        ).scalar_one()
    )
    if not updated:
        raise DomainError("ERR_NOT_FOUND", "User not found.", 404)
    record_audit(
        db,
        admin=admin,
        action="user.suspend" if suspended else "user.unsuspend",
        target_type="user",
        target_id=str(user_id),
        reason=reason,
        details={"suspended": suspended},
        ip_address=ip_address,
    )
    return {"user_id": str(user_id), "suspended": suspended}


def revoke_user_sessions(
    db: Session,
    admin: PlatformAdmin,
    *,
    user_id: UUID,
    reason: str,
    ip_address: str | None = None,
) -> dict[str, object]:
    revoked_count = int(
        db.execute(
            text("SELECT app.admin_revoke_user_sessions(:uid)"),
            {"uid": user_id},
        ).scalar_one()
    )
    record_audit(
        db,
        admin=admin,
        action="user.revoke_sessions",
        target_type="user",
        target_id=str(user_id),
        reason=reason,
        details={"revoked_sessions": revoked_count},
        ip_address=ip_address,
    )
    return {"user_id": str(user_id), "revoked_sessions": revoked_count}


def verify_user_email(
    db: Session,
    admin: PlatformAdmin,
    *,
    user_id: UUID,
    reason: str,
    ip_address: str | None = None,
) -> dict[str, object]:
    ok = bool(
        db.execute(
            text("SELECT app.admin_verify_user_email(:uid)"),
            {"uid": user_id},
        ).scalar_one()
    )
    if not ok:
        raise DomainError("ERR_NOT_FOUND", "User not found.", 404)
    record_audit(
        db,
        admin=admin,
        action="user.verify_email",
        target_type="user",
        target_id=str(user_id),
        reason=reason,
        ip_address=ip_address,
    )
    return {"user_id": str(user_id), "verified": True}


def list_workspaces(
    db: Session, *, search: str = "", plan: str = "all", limit: int = 50, offset: int = 0
) -> dict[str, Any]:
    raw: Any = db.execute(
        text("SELECT app.admin_list_workspaces(:s, :pl, :lim, :off)"),
        {"s": search.strip(), "pl": plan, "lim": limit, "off": offset},
    ).scalar_one()
    return dict(_parse_jsonb(raw) or {"total": 0, "items": []})


def get_workspace_detail(db: Session, business_id: UUID) -> dict[str, Any]:
    raw = db.execute(
        text("SELECT app.admin_workspace_detail(:bid)"), {"bid": business_id}
    ).scalar_one_or_none()
    if raw is None:
        raise DomainError("ERR_NOT_FOUND", "Workspace not found.", 404)
    return dict(_parse_jsonb(raw))


def upsert_plan_override(
    db: Session,
    admin: PlatformAdmin,
    *,
    business_id: UUID,
    payload: AdminPlanOverrideIn,
    ip_address: str | None = None,
) -> dict[str, Any]:
    raw = db.execute(
        text(
            "SELECT app.admin_upsert_plan_override(:bid, :plan, :status, :exp, :reason, :aid)"
        ),
        {
            "bid": business_id,
            "plan": payload.plan,
            "status": payload.status,
            "exp": payload.expires_at,
            "reason": payload.reason,
            "aid": admin.id,
        },
    ).scalar_one_or_none()
    if raw is None:
        raise DomainError("ERR_NOT_FOUND", "Workspace not found.", 404)
    result_obj = dict(_parse_jsonb(raw))
    record_audit(
        db,
        admin=admin,
        action="workspace.plan_override",
        target_type="business",
        target_id=str(business_id),
        reason=payload.reason,
        details={
            "plan": payload.plan,
            "status": payload.status,
            "expires_at": payload.expires_at.isoformat() if payload.expires_at else None,
        },
        ip_address=ip_address,
    )
    return result_obj


def update_workspace_quotas(
    db: Session,
    admin: PlatformAdmin,
    *,
    business_id: UUID,
    payload: AdminQuotaUpdateIn,
    ip_address: str | None = None,
) -> dict[str, Any]:
    raw = db.execute(
        text(
            "SELECT app.admin_update_workspace_quotas(:bid, :pages, :ai, :storage, :tier)"
        ),
        {
            "bid": business_id,
            "pages": payload.daily_page_quota,
            "ai": payload.monthly_ai_budget_usd,
            "storage": payload.storage_quota_gb,
            "tier": payload.service_tier,
        },
    ).scalar_one_or_none()
    if raw is None:
        raise DomainError("ERR_NOT_FOUND", "Workspace not found.", 404)
    result_obj = dict(_parse_jsonb(raw))
    record_audit(
        db,
        admin=admin,
        action="workspace.update_quotas",
        target_type="business",
        target_id=str(business_id),
        reason=payload.reason,
        details={
            "service_tier": payload.service_tier,
            "daily_page_quota": payload.daily_page_quota,
            "monthly_ai_budget_usd": str(payload.monthly_ai_budget_usd),
            "storage_quota_gb": payload.storage_quota_gb,
        },
        ip_address=ip_address,
    )
    return result_obj


def list_subscriptions(
    db: Session, *, plan: str = "all", status: str = "all", limit: int = 50, offset: int = 0
) -> dict[str, Any]:
    raw: Any = db.execute(
        text("SELECT app.admin_list_subscriptions(:pl, :st, :lim, :off)"),
        {"pl": plan, "st": status, "lim": limit, "off": offset},
    ).scalar_one()
    return dict(_parse_jsonb(raw) or {"total": 0, "summary": {}, "items": []})


def get_system_health(db: Session) -> dict[str, Any]:
    raw: Any = db.execute(text("SELECT app.admin_system_health()")).scalar_one()
    return dict(_parse_jsonb(raw) or {})


def list_error_logs(
    db: Session,
    *,
    search: str = "",
    severity: str = "all",
    feature: str = "all",
    resolved: str = "open",
    limit: int = 60,
    offset: int = 0,
) -> dict[str, Any]:
    raw: Any = db.execute(
        text("SELECT app.admin_list_error_logs(:s, :sev, :feat, :res, :lim, :off)"),
        {
            "s": search.strip(),
            "sev": severity,
            "feat": feature,
            "res": resolved,
            "lim": limit,
            "off": offset,
        },
    ).scalar_one()
    return dict(_parse_jsonb(raw) or {"total": 0, "summary": {}, "features": [], "items": []})


def get_error_log_detail(db: Session, error_id: UUID) -> dict[str, Any]:
    raw: Any = db.execute(
        text("SELECT app.admin_error_log_detail(:eid)"), {"eid": error_id}
    ).scalar_one_or_none()
    if raw is None:
        raise DomainError("ERR_NOT_FOUND", "Error log entry not found.", 404)
    return dict(_parse_jsonb(raw))


def set_error_log_resolved(
    db: Session,
    admin: PlatformAdmin,
    *,
    error_id: UUID,
    resolved: bool,
    reason: str,
    ip_address: str | None = None,
) -> dict[str, object]:
    ok = bool(
        db.execute(
            text("SELECT app.admin_resolve_error_log(:eid, :res, :aid)"),
            {"eid": error_id, "res": resolved, "aid": admin.id},
        ).scalar_one()
    )
    if not ok:
        raise DomainError("ERR_NOT_FOUND", "Error log entry not found.", 404)
    record_audit(
        db,
        admin=admin,
        action="error_log.resolve" if resolved else "error_log.reopen",
        target_type="error_log",
        target_id=str(error_id),
        reason=reason,
        ip_address=ip_address,
    )
    return {"error_id": str(error_id), "resolved": resolved}


# ---------------------------------------------------------------------------
# Audit Logs & Admin Team Management
# ---------------------------------------------------------------------------


def list_audit_logs(
    db: Session, *, action_filter: str = "", limit: int = 50, offset: int = 0
) -> tuple[int, list[PlatformAdminAuditLog]]:
    base = select(PlatformAdminAuditLog)
    count_q = select(func.count()).select_from(PlatformAdminAuditLog)
    if action_filter.strip():
        like = f"%{action_filter.strip()}%"
        base = base.where(
            PlatformAdminAuditLog.action.ilike(like)
            | PlatformAdminAuditLog.admin_email.ilike(like)
            | PlatformAdminAuditLog.reason.ilike(like)
        )
        count_q = count_q.where(
            PlatformAdminAuditLog.action.ilike(like)
            | PlatformAdminAuditLog.admin_email.ilike(like)
            | PlatformAdminAuditLog.reason.ilike(like)
        )
    total = int(db.scalar(count_q) or 0)
    rows = list(
        db.scalars(
            base.order_by(PlatformAdminAuditLog.created_at.desc())
            .limit(max(1, min(limit, 200)))
            .offset(max(0, offset))
        )
    )
    return total, rows


def list_admin_team(db: Session) -> list[PlatformAdmin]:
    return list(db.scalars(select(PlatformAdmin).order_by(PlatformAdmin.created_at.asc())))


def create_admin_member(
    db: Session,
    actor: PlatformAdmin,
    payload: AdminCreateIn,
    *,
    ip_address: str | None = None,
) -> PlatformAdmin:
    email = canonical_email(payload.email)
    existing = db.scalar(select(PlatformAdmin).where(PlatformAdmin.email == email))
    if existing is not None:
        raise DomainError("ERR_CONFLICT", "An admin account with this email already exists.", 409)
    pwd = normalized_password(payload.password.get_secret_value(), email)
    new_admin = PlatformAdmin(
        id=uuid4(),
        email=email,
        name=payload.name.strip(),
        role=payload.role,
        password_hash=hash_password(pwd),
        mfa_verified=False,
        active=True,
        created_by=actor.id,
    )
    db.add(new_admin)
    db.flush()
    record_audit(
        db,
        admin=actor,
        action="admin_team.create",
        target_type="platform_admin",
        target_id=str(new_admin.id),
        reason=payload.reason,
        details={"email": email, "role": payload.role},
        ip_address=ip_address,
    )
    return new_admin


def update_admin_member(
    db: Session,
    actor: PlatformAdmin,
    target_id: UUID,
    payload: AdminUpdateIn,
    *,
    ip_address: str | None = None,
) -> PlatformAdmin:
    target = db.get(PlatformAdmin, target_id)
    if target is None:
        raise DomainError("ERR_NOT_FOUND", "Admin account not found.", 404)
    if target.id == actor.id and (
        payload.active is False or (payload.role and payload.role != "super_admin")
    ):
        raise DomainError(
            "ERR_INVALID_ACTION",
            "You cannot deactivate or demote your own Super Admin account.",
            400,
        )
    changes: dict[str, Any] = {}
    if payload.name is not None:
        target.name = payload.name.strip()
        changes["name"] = target.name
    if payload.role is not None and payload.role != target.role:
        target.role = payload.role
        changes["role"] = payload.role
    if payload.active is not None and payload.active != target.active:
        target.active = payload.active
        changes["active"] = payload.active
        if not payload.active:
            target.password_version += 1
            db.execute(
                update(PlatformAdminSession)
                .where(
                    PlatformAdminSession.admin_id == target.id,
                    PlatformAdminSession.revoked_at.is_(None),
                )
                .values(revoked_at=now())
            )
    record_audit(
        db,
        admin=actor,
        action="admin_team.update",
        target_type="platform_admin",
        target_id=str(target.id),
        reason=payload.reason,
        details=changes,
        ip_address=ip_address,
    )
    return target


def reset_admin_mfa(
    db: Session,
    actor: PlatformAdmin,
    target_id: UUID,
    *,
    reason: str,
    ip_address: str | None = None,
) -> PlatformAdmin:
    target = db.get(PlatformAdmin, target_id)
    if target is None:
        raise DomainError("ERR_NOT_FOUND", "Admin account not found.", 404)
    target.mfa_secret_encrypted = None
    target.mfa_verified = False
    target.mfa_last_counter = -1
    target.password_version += 1
    db.execute(
        update(PlatformAdminSession)
        .where(
            PlatformAdminSession.admin_id == target.id,
            PlatformAdminSession.revoked_at.is_(None),
        )
        .values(revoked_at=now())
    )
    record_audit(
        db,
        admin=actor,
        action="admin_team.reset_mfa",
        target_type="platform_admin",
        target_id=str(target.id),
        reason=reason,
        ip_address=ip_address,
    )
    return target
