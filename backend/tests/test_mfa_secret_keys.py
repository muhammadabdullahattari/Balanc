"""Authenticator secrets saved under an older key still verify, and move to the current key.

Earlier versions encrypted secrets with keys derived from the session signing key when
MFA_ENCRYPTION_KEY was not set. Setting the variable later must not lock those people out.
"""

import base64
import hashlib
from types import SimpleNamespace
from uuid import uuid4

import pyotp
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr

from ledgerpilot.config import Settings
from ledgerpilot.identity import service
from ledgerpilot.identity.security import mfa_secret
from ledgerpilot.shared.errors import DomainError

SESSION_KEY = "s" * 64


def settings() -> Settings:
    return Settings(
        _env_file=None,
        app_env="local",
        session_signing_key=SecretStr(SESSION_KEY),
        mfa_encryption_key=SecretStr(Fernet.generate_key().decode()),
    )


def derived(seed: str) -> Fernet:
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(seed.encode()).digest()))


OLDER_KEYS = [derived(SESSION_KEY + ":mfa"), derived(SESSION_KEY)]


@pytest.mark.parametrize("older", OLDER_KEYS)
def test_a_secret_under_an_older_key_is_read_and_moved_to_the_current_key(older: Fernet) -> None:
    current = settings()
    secret = pyotp.random_base32()
    factor = SimpleNamespace(encrypted_secret=older.encrypt(secret.encode()).decode())
    assert mfa_secret(current, factor) == secret
    cipher = Fernet(current.mfa_encryption_key.get_secret_value().encode())
    assert cipher.decrypt(factor.encrypted_secret.encode()).decode() == secret


def test_a_secret_under_the_current_key_is_left_alone() -> None:
    current = settings()
    secret = pyotp.random_base32()
    stored = Fernet(current.mfa_encryption_key.get_secret_value().encode()).encrypt(secret.encode())
    factor = SimpleNamespace(encrypted_secret=stored.decode())
    assert mfa_secret(current, factor) == secret
    assert factor.encrypted_secret == stored.decode()


def test_an_unreadable_secret_is_a_clear_error_not_a_crash() -> None:
    factor = SimpleNamespace(
        encrypted_secret=Fernet(Fernet.generate_key()).encrypt(b"lost").decode()
    )
    with pytest.raises(DomainError) as error:
        mfa_secret(settings(), factor)
    assert error.value.code == "ERR_MFA_UNREADABLE"
    assert error.value.status == 409


def test_sign_in_accepts_a_code_for_a_secret_under_an_older_key() -> None:
    current = settings()
    secret = pyotp.random_base32()
    factor = SimpleNamespace(
        verified=True,
        last_counter=0,
        encrypted_secret=OLDER_KEYS[0].encrypt(secret.encode()).decode(),
    )
    db = SimpleNamespace(scalar=lambda *_a, **_k: factor)
    code = pyotp.TOTP(secret).now()
    assert service.consume_mfa(db, current, uuid4(), code, None) is True  # type: ignore[arg-type]
    assert factor.last_counter > 0
