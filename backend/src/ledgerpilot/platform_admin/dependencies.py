"""Stealth FastAPI dependencies for Platform Admin authentication and RBAC."""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated

from fastapi import Depends, Request

from ledgerpilot.identity.dependencies import DB
from ledgerpilot.platform_admin.models import PlatformAdmin, PlatformAdminSession
from ledgerpilot.platform_admin.schemas import AdminRole
from ledgerpilot.platform_admin.security import (
    ADMIN_ACCESS_COOKIE,
    ADMIN_CSRF_HEADER,
    decode_admin_access,
    digest,
    now,
)
from ledgerpilot.shared.errors import DomainError


@dataclass
class AdminPrincipal:
    admin: PlatformAdmin
    session: PlatformAdminSession


def _stealth_not_found() -> DomainError:
    """Unauthenticated hits to admin APIs return generic 404 so probes discover nothing."""
    return DomainError("ERR_NOT_FOUND", "Record not found.", 404)


def verify_admin_origin(request: Request) -> None:
    """Enforce explicit ADMIN_ORIGINS allowlist; return 404 to unauthorized origins."""
    settings = request.app.state.settings
    origin = request.headers.get("origin")
    if settings.app_env not in {"local", "test"} and not settings.admin_allowed_origins:
        raise _stealth_not_found()
    if origin and origin not in settings.admin_allowed_origins:
        raise _stealth_not_found()


def current_admin(request: Request, db: DB) -> AdminPrincipal:
    verify_admin_origin(request)
    settings = request.app.state.settings
    token = request.cookies.get(ADMIN_ACCESS_COOKIE, "")
    decoded = decode_admin_access(settings, token)
    if decoded is None:
        raise _stealth_not_found()
    admin_id, session_id = decoded
    session = db.get(PlatformAdminSession, session_id)
    if session is None or session.admin_id != admin_id:
        raise _stealth_not_found()
    admin = db.get(PlatformAdmin, admin_id)
    if admin is None or not admin.active or not admin.mfa_verified:
        raise _stealth_not_found()
    current_time = now()
    if session.revoked_at is not None or session.expires_at <= current_time:
        raise _stealth_not_found()
    if session.password_version != admin.password_version:
        raise _stealth_not_found()
    idle_limit = timedelta(seconds=settings.admin_idle_timeout_seconds)
    if session.last_seen_at < current_time - idle_limit:
        session.revoked_at = current_time
        raise _stealth_not_found()

    # Bind non-GET requests to this exact session's CSRF hash.
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        csrf = request.headers.get(ADMIN_CSRF_HEADER, "")
        if not csrf or not secrets.compare_digest(session.csrf_hash, digest(csrf)):
            raise DomainError("ERR_CSRF", "CSRF check failed.", 403)

    if session.last_seen_at <= current_time - timedelta(seconds=30):
        session.last_seen_at = current_time
    return AdminPrincipal(admin=admin, session=session)


AdminIdentity = Annotated[AdminPrincipal, Depends(current_admin)]


def require_admin_roles(*allowed: AdminRole) -> Callable[[AdminIdentity], AdminPrincipal]:
    allowed_set = set(allowed)

    def _checker(identity: AdminIdentity) -> AdminPrincipal:
        if identity.admin.role not in allowed_set:
            raise DomainError("ERR_FORBIDDEN", "Insufficient admin permissions.", 403)
        return identity

    return _checker
