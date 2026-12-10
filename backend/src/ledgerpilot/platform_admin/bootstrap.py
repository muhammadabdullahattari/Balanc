"""Bootstrap helper & CLI to seed the initial Platform Super Admin safely."""

from __future__ import annotations

import argparse
import getpass
import logging
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from ledgerpilot.config import Settings, get_settings
from ledgerpilot.database import build_engine
from ledgerpilot.platform_admin.models import PlatformAdmin
from ledgerpilot.platform_admin.security import canonical_email, hash_password, normalized_password

logger = logging.getLogger("ledgerpilot.platform_admin")


def bootstrap_initial_admin(
    db: Session,
    *,
    email: str,
    password: str,
    name: str = "Platform Super Admin",
) -> PlatformAdmin | None:
    """Create the initial super_admin ONLY when zero platform admins exist."""
    existing_count = int(db.scalar(select(func.count()).select_from(PlatformAdmin)) or 0)
    if existing_count > 0:
        return None
    clean_email = canonical_email(email)
    valid_pwd = normalized_password(password, clean_email)
    admin = PlatformAdmin(
        id=uuid4(),
        email=clean_email,
        name=name.strip() or "Platform Super Admin",
        role="super_admin",
        password_hash=hash_password(valid_pwd),
        mfa_verified=False,
        active=True,
    )
    db.add(admin)
    db.flush()
    return admin


def bootstrap_initial_admin_if_configured(
    session_factory: sessionmaker[Session], settings: Settings
) -> bool:
    """Startup hook: seeds initial super_admin once when env vars are provided."""
    if not settings.admin_bootstrap_email.strip() or settings.admin_bootstrap_password is None:
        return False
    raw_pwd = settings.admin_bootstrap_password.get_secret_value().strip()
    if not raw_pwd:
        return False
    try:
        with session_factory.begin() as db:
            created = bootstrap_initial_admin(
                db,
                email=settings.admin_bootstrap_email,
                password=raw_pwd,
                name="Founder Super Admin",
            )
            if created is not None:
                logger.info("Initial Platform Super Admin bootstrapped for %s", created.email)
                return True
    except Exception as exc:
        logger.warning("Platform admin startup bootstrap skipped: %s", exc)
    return False


def main() -> None:
    parser = argparse.ArgumentParser(description="Bootstrap the first LedgerPilot Super Admin.")
    parser.add_argument("--email", required=True, help="Super admin email address")
    parser.add_argument("--name", default="Founder Super Admin", help="Display name")
    parser.add_argument(
        "--password",
        default="",
        help="Strong password (15+ chars with upper, lower, digit, symbol). Prompts if omitted.",
    )
    args = parser.parse_args()
    password = args.password or getpass.getpass("Super Admin password (15+ chars): ")

    settings = get_settings()
    engine = build_engine(settings)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        with sessions.begin() as db:
            created = bootstrap_initial_admin(
                db, email=args.email, password=password, name=args.name
            )
            if created is None:
                print("Platform admin already exists — no changes made.")
            else:
                print(
                    f"Created Super Admin {created.email} (id={created.id}). "
                    "Sign in on the Admin Console to finish 2FA QR enrollment."
                )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
