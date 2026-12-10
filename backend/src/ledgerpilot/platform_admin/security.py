"""Domain-separated JWT, TOTP 2FA, and encryption primitives for Platform Admins."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import timedelta
from uuid import UUID

import jwt
import pyotp
from cryptography.fernet import Fernet, InvalidToken

from ledgerpilot.config import Settings
from ledgerpilot.identity.security import (
    canonical_email,
    digest,
    hash_password,
    normalized_password,
    now,
    opaque,
    verify_password,
)
from ledgerpilot.shared.errors import DomainError

ADMIN_JWT_ISSUER = "ledgerpilot-platform-console"
ADMIN_JWT_AUDIENCE = "lp_platform_admin"
ADMIN_ACCESS_COOKIE = "__Host-lp_admin_access"
ADMIN_CSRF_COOKIE = "__Host-lp_admin_csrf"
ADMIN_CSRF_HEADER = "x-admin-csrf-token"

__all__ = [
    "ADMIN_ACCESS_COOKIE",
    "ADMIN_CSRF_COOKIE",
    "ADMIN_CSRF_HEADER",
    "canonical_email",
    "decode_admin_access",
    "decrypt_totp_secret",
    "digest",
    "encode_admin_access",
    "encrypt_totp_secret",
    "generate_totp_secret",
    "hash_password",
    "normalized_password",
    "now",
    "opaque",
    "totp_provisioning_uri",
    "verify_password",
    "verify_totp_code",
]


def _derived_admin_jwt_key(settings: Settings) -> str:
    """Derive a distinct HMAC signing key so customer JWTs can never decode as admin JWTs."""
    base = settings.session_signing_key.get_secret_value().encode()
    return hmac.new(base, b"ledgerpilot:platform_admin:jwt:v1", hashlib.sha256).hexdigest()


def _admin_fernet(settings: Settings) -> Fernet:
    """Derive a distinct Fernet cipher for Platform Admin TOTP secrets."""
    seed = (
        settings.mfa_encryption_key.get_secret_value()
        if settings.mfa_encryption_key
        else settings.session_signing_key.get_secret_value()
    ).encode()
    raw = hmac.new(seed, b"ledgerpilot:platform_admin:totp:v1", hashlib.sha256).digest()
    return Fernet(base64.urlsafe_b64encode(raw))


def encode_admin_access(settings: Settings, admin_id: UUID, session_id: UUID) -> str:
    issued = now()
    payload = {
        "sub": str(admin_id),
        "sid": str(session_id),
        "iss": ADMIN_JWT_ISSUER,
        "aud": ADMIN_JWT_AUDIENCE,
        "iat": int(issued.timestamp()),
        "exp": int((issued + timedelta(seconds=settings.admin_session_ttl_seconds)).timestamp()),
    }
    return jwt.encode(payload, _derived_admin_jwt_key(settings), algorithm="HS256")


def decode_admin_access(settings: Settings, token: str) -> tuple[UUID, UUID] | None:
    if not token:
        return None
    try:
        payload = jwt.decode(
            token,
            _derived_admin_jwt_key(settings),
            algorithms=["HS256"],
            audience=ADMIN_JWT_AUDIENCE,
            issuer=ADMIN_JWT_ISSUER,
            options={"require": ["sub", "sid", "exp", "iat", "iss", "aud"]},
        )
        return UUID(str(payload["sub"])), UUID(str(payload["sid"]))
    except (jwt.PyJWTError, ValueError, KeyError):
        return None


def generate_totp_secret() -> str:
    return pyotp.random_base32()


def encrypt_totp_secret(settings: Settings, secret: str) -> str:
    return _admin_fernet(settings).encrypt(secret.encode()).decode()


def decrypt_totp_secret(settings: Settings, encrypted: str) -> str:
    try:
        return _admin_fernet(settings).decrypt(encrypted.encode()).decode()
    except InvalidToken:
        raise DomainError(
            "ERR_MFA_UNREADABLE", "Admin authenticator secret is unreadable.", 500
        ) from None


def totp_provisioning_uri(email: str, secret: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name="LedgerPilot Console")


def verify_totp_code(secret: str, code: str, last_counter: int) -> int | None:
    """Verify a 6-digit TOTP code with ±1 window and replay protection. Returns new counter."""
    cleaned = "".join(ch for ch in code.strip() if ch.isdigit())
    if len(cleaned) != 6:
        return None
    totp = pyotp.TOTP(secret)
    current_counter = int(now().timestamp() // totp.interval)
    for offset in (-1, 0, 1):
        counter = current_counter + offset
        if counter <= last_counter:
            continue
        expected = totp.at(counter * totp.interval)
        if secrets.compare_digest(expected, cleaned):
            return counter
    return None
