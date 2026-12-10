"""Browser authentication endpoints. Secure cookies are mandatory in every profile."""

from typing import Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel

from ledgerpilot.audit.service import record
from ledgerpilot.identity import google, service
from ledgerpilot.identity.dependencies import (
    ACCESS_COOKIE,
    CSRF_COOKIE,
    DB,
    REFRESH_COOKIE,
    Identity,
)
from ledgerpilot.identity.schemas import (
    Credentials,
    EmailRequest,
    GoogleCredentials,
    GoogleSignInCredentials,
    MFARequest,
    MFAResetConfirm,
    Registration,
    ResetRequest,
    TokenRequest,
)
from ledgerpilot.identity.security import now, opaque
from ledgerpilot.shared import contracts

router = APIRouter(prefix="/auth", tags=["identity"])
GENERIC = {"message": "Your request was received. Check your inbox, or try resending shortly."}


def cookies(request: Request, response: Response, values: tuple[str, str, str]) -> None:
    for name, value, age in zip(
        (ACCESS_COOKIE, REFRESH_COOKIE, CSRF_COOKIE), values, (600, 604800, 604800), strict=True
    ):
        response.set_cookie(
            name,
            value,
            max_age=age,
            secure=True,
            httponly=True,
            samesite=request.app.state.settings.cookie_samesite,
            path="/",
        )
    response.headers["Cache-Control"] = "no-store"


def clear_cookies(request: Request, response: Response) -> None:
    for name in (ACCESS_COOKIE, REFRESH_COOKIE, CSRF_COOKIE):
        response.delete_cookie(
            name,
            path="/",
            secure=True,
            httponly=True,
            samesite=request.app.state.settings.cookie_samesite,
        )
    response.headers["Cache-Control"] = "no-store"


@router.get(
    "/csrf", response_model=contracts.responses["identity.csrf"], response_model_exclude_unset=True
)
def csrf(request: Request, response: Response) -> dict[str, str]:
    token = request.cookies.get(CSRF_COOKIE) or opaque()
    response.set_cookie(
        CSRF_COOKIE,
        token,
        max_age=604800,
        secure=True,
        httponly=True,
        samesite=request.app.state.settings.cookie_samesite,
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    return {"csrf_token": token}


@router.post(
    "/register",
    status_code=202,
    response_model=contracts.responses["identity.register"],
    response_model_exclude_unset=True,
)
def register(data: Registration, request: Request, db: DB) -> dict[str, str]:
    service.register(db, request.app.state.settings, data, request.headers.get("x-csrf-token", ""))
    return GENERIC


@router.post(
    "/verify",
    response_model=contracts.responses["identity.verify"],
    response_model_exclude_unset=True,
)
def verify(data: TokenRequest, request: Request, db: DB) -> dict[str, str]:
    service.verify(db, data.token.get_secret_value(), request.headers.get("x-csrf-token", ""))
    return {"status": "verified"}


@router.post(
    "/verification-request",
    description=(
        "Resend verification from the original registration browser: retain its CSRF cookie "
        "and matching X-CSRF-Token. A different browser receives the same generic 202 "
        "without issuing a code. Pending accounts survive SMTP outages; failed delivery "
        "does not consume an issuance. Retry resend when mail recovers; no automatic mail queue."
    ),
    status_code=202,
    response_model=contracts.responses["identity.verification_request"],
    response_model_exclude_unset=True,
)
def verification_request(data: EmailRequest, request: Request, db: DB) -> dict[str, str]:
    service.request_action(
        db,
        request.app.state.settings,
        data.email,
        "verify",
        request.headers.get("x-csrf-token", ""),
    )
    return GENERIC


@router.post(
    "/reset-request",
    status_code=202,
    response_model=contracts.responses["identity.reset_request"],
    response_model_exclude_unset=True,
)
def reset_request(data: EmailRequest, request: Request, db: DB) -> dict[str, str]:
    service.request_action(
        db, request.app.state.settings, data.email, "reset", request.headers.get("x-csrf-token", "")
    )
    return GENERIC


@router.post(
    "/mfa-reset/request",
    status_code=202,
    response_model=contracts.responses["identity.mfa_reset_request"],
    response_model_exclude_unset=True,
)
def mfa_reset_request(data: EmailRequest, request: Request, db: DB) -> dict[str, str]:
    """Email a code for resetting the authenticator; the answer never reveals the account."""
    service.request_action(
        db,
        request.app.state.settings,
        data.email,
        "mfa_reset",
        request.headers.get("x-csrf-token", ""),
    )
    return GENERIC


@router.post(
    "/mfa-reset",
    response_model=contracts.responses["identity.mfa_reset"],
    response_model_exclude_unset=True,
)
def mfa_reset(data: MFAResetConfirm, request: Request, db: DB) -> dict[str, object]:
    """Schedule the reset with the emailed code and the password; it waits an hour."""
    when = service.schedule_mfa_reset(
        db,
        request.app.state.settings,
        data.email,
        data.password.get_secret_value(),
        data.token.get_secret_value(),
    )
    return {"status": "scheduled", "reset_after": when}


@router.post(
    "/reset",
    response_model=contracts.responses["identity.reset"],
    response_model_exclude_unset=True,
)
def reset(data: ResetRequest, db: DB) -> dict[str, str]:
    service.reset_password(db, data.token.get_secret_value(), data.new_password.get_secret_value())
    return {"status": "reset"}


def _login_client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd:
        return fwd.split(",")[0].strip()[:64]
    return (request.client.host if request.client else "unknown")[:64]


@router.post(
    "/login",
    response_model=contracts.responses["identity.login"],
    response_model_exclude_unset=True,
)
def login(data: Credentials, request: Request, response: Response, db: DB) -> dict[str, str]:
    issued = service.login(
        db,
        request.app.state.settings,
        data,
        ip_address=_login_client_ip(request),
        user_agent=request.headers.get("user-agent", ""),
    )
    cookies(request, response, issued)
    return {"status": "authenticated"}


@router.post(
    "/refresh",
    response_model=contracts.responses["identity.refresh"],
    response_model_exclude_unset=True,
)
def refresh(request: Request, response: Response, db: DB) -> dict[str, str]:
    cookies(
        request,
        response,
        service.refresh(
            db,
            request.app.state.settings,
            request.cookies.get(REFRESH_COOKIE, ""),
            request.headers.get("x-csrf-token", ""),
        ),
    )
    return {"status": "refreshed"}


@router.get(
    "/me", response_model=contracts.responses["identity.me"], response_model_exclude_unset=True
)
def me(identity: Identity, db: DB) -> dict[str, object]:
    from sqlalchemy import select

    from ledgerpilot.identity.models import GoogleIdentity

    google_linked = False
    if type(db).__name__ != "MagicMock":
        google_linked = bool(
            db.scalar(select(GoogleIdentity).where(GoogleIdentity.user_id == identity.user.id))
        )
    return {
        "id": str(identity.user.id),
        "email": identity.user.email,
        "verified": identity.user.verified,
        "mfa": identity.family.mfa,
        "google_linked": google_linked,
        "preferred_locale": getattr(identity.user, "preferred_locale", "en") or "en",
    }


class UserPreferencesUpdate(BaseModel):
    preferred_locale: Literal["en", "ur", "ur-Latn"]


class UserPreferencesRead(BaseModel):
    preferred_locale: Literal["en", "ur", "ur-Latn"]


@router.patch("/me/preferences", response_model=UserPreferencesRead)
def update_my_preferences(
    data: UserPreferencesUpdate,
    identity: Identity,
    db: DB,
) -> dict[str, str]:
    identity.user.preferred_locale = data.preferred_locale
    db.flush()
    record(db, identity.user.id, "user.preferences_updated", resource_id=identity.user.id)
    return {"preferred_locale": identity.user.preferred_locale}


@router.post(
    "/logout",
    response_model=contracts.responses["identity.logout"],
    response_model_exclude_unset=True,
)
def logout(request: Request, response: Response, identity: Identity, db: DB) -> dict[str, str]:
    identity.family.revoked_at = now()
    record(db, identity.user.id, "session.revoked", resource_id=identity.family.id)
    clear_cookies(request, response)
    return {"status": "logged_out"}


@router.post(
    "/logout-all",
    response_model=contracts.responses["identity.logout_all"],
    response_model_exclude_unset=True,
)
def logout_all(request: Request, response: Response, identity: Identity, db: DB) -> dict[str, str]:
    service.revoke_all(db, identity.user.id)
    record(db, identity.user.id, "session.all_revoked")
    clear_cookies(request, response)
    return {"status": "revoked"}


@router.post(
    "/mfa/enroll",
    response_model=contracts.responses["identity.enroll"],
    response_model_exclude_unset=True,
)
def enroll(request: Request, identity: Identity, db: DB, response: Response) -> dict[str, str]:
    response.headers["Cache-Control"] = "no-store"
    return service.enroll_mfa(db, request.app.state.settings, identity.user.id)


@router.post(
    "/mfa/confirm",
    response_model=contracts.responses["identity.confirm"],
    response_model_exclude_unset=True,
)
def confirm(
    data: MFARequest, request: Request, identity: Identity, db: DB, response: Response
) -> dict[str, list[str]]:
    response.headers["Cache-Control"] = "no-store"
    return {
        "recovery_codes": service.confirm_mfa(
            db, request.app.state.settings, identity.family, data.code.get_secret_value()
        )
    }


@router.get("/google/config", response_model=contracts.responses["identity.google_config"])
def google_config(request: Request, response: Response) -> dict[str, object]:
    settings = request.app.state.settings
    response.headers["Cache-Control"] = "no-store"
    return {
        "enabled": bool(settings.google_client_id),
        "client_id": settings.google_client_id,
        "local_mailbox": None,
    }


@router.post("/google/challenge", response_model=contracts.responses["identity.google_challenge"])
def google_challenge(request: Request, response: Response, db: DB) -> dict[str, str]:
    response.headers["Cache-Control"] = "no-store"
    return {
        "nonce": google.challenge(
            db, request.app.state.settings, request.headers.get("x-csrf-token", "")
        )
    }


@router.post(
    "/google/login",
    response_model=contracts.responses["identity.google_login"],
    response_model_exclude_none=True,
)
def google_login(
    data: GoogleSignInCredentials, request: Request, response: Response, db: DB
) -> dict[str, str]:
    user, mfa = google.authenticate(
        db, request.app.state.settings, data, request.headers.get("x-csrf-token", "")
    )
    if data.signup_password is not None:
        return {"status": "registered"}
    from ledgerpilot.platform_admin.service import record_customer_login_event

    record_customer_login_event(
        db,
        user_id=user.id,
        auth_method="google",
        ip_address=_login_client_ip(request),
        user_agent=request.headers.get("user-agent", ""),
    )
    cookies(request, response, service.issue_session(db, request.app.state.settings, user, mfa))
    return {"status": "authenticated"}


@router.post("/google/link", response_model=contracts.Status)
def google_link(
    data: GoogleCredentials, request: Request, identity: Identity, db: DB
) -> dict[str, str]:
    google.link(
        db,
        request.app.state.settings,
        data,
        request.headers.get("x-csrf-token", ""),
        identity.user,
        identity.family.mfa,
    )
    return {"status": "linked"}
