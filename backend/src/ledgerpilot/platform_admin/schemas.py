"""Strict Pydantic v2 schemas for the Platform Admin Panel API."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, SecretStr

AdminRole = Literal["super_admin", "support_ops", "billing_viewer"]
PlanTier = Literal["starter", "growth", "enterprise"]


class AdminCsrfOut(BaseModel):
    csrf_token: str


class AdminLoginIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: SecretStr


class AdminLoginOut(BaseModel):
    status: Literal["mfa_setup_required", "mfa_required"]
    challenge_token: str
    otpauth_uri: str | None = None
    manual_secret: str | None = None


class AdminMfaVerifyIn(BaseModel):
    challenge_token: str = Field(min_length=16, max_length=200)
    code: str = Field(min_length=6, max_length=12)


class AdminProfileOut(BaseModel):
    id: UUID
    email: str
    name: str
    role: AdminRole
    mfa_verified: bool
    active: bool
    last_login_at: datetime | None = None
    created_at: datetime


class AdminReasonIn(BaseModel):
    reason: str = Field(min_length=5, max_length=500)


class AdminPlanOverrideIn(BaseModel):
    plan: PlanTier
    status: Literal["active", "revoked"] = "active"
    expires_at: datetime | None = None
    reason: str = Field(min_length=5, max_length=500)


class AdminQuotaUpdateIn(BaseModel):
    service_tier: Literal["starter", "growth", "enterprise", "sovereign"] = "growth"
    daily_page_quota: int = Field(ge=100, le=10_000_000)
    monthly_ai_budget_usd: Decimal = Field(gt=Decimal("0"), le=Decimal("100000"))
    storage_quota_gb: int = Field(ge=1, le=100_000)
    reason: str = Field(min_length=5, max_length=500)


class AdminCreateIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    name: str = Field(min_length=2, max_length=120)
    role: AdminRole
    password: SecretStr
    reason: str = Field(min_length=5, max_length=500)


class AdminUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    role: AdminRole | None = None
    active: bool | None = None
    reason: str = Field(min_length=5, max_length=500)


class AdminAuditLogOut(BaseModel):
    id: UUID
    admin_id: UUID | None
    admin_email: str
    admin_role: str
    action: str
    target_type: str
    target_id: str | None
    reason: str
    details: dict[str, Any]
    ip_address: str | None
    created_at: datetime


class AdminAuditListOut(BaseModel):
    total: int
    items: list[AdminAuditLogOut]


class AdminTeamListOut(BaseModel):
    items: list[AdminProfileOut]
