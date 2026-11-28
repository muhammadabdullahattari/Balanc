"""QuickBooks import never fills a hosted business with sample data, and posts only with rights."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from ledgerpilot import provider_integrations as qb
from ledgerpilot.config import Settings
from ledgerpilot.shared.errors import DomainError


@pytest.fixture(autouse=True)
def no_railway(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("RAILWAY_PROJECT_ID", "RAILWAY_ENVIRONMENT", "RAILWAY_SERVICE_ID"):
        monkeypatch.delenv(name, raising=False)


def run(app_env: str, *enabled: str, dry_run: bool = False) -> tuple[MagicMock, MagicMock]:
    settings = Settings(app_env="test").model_copy(
        update={"app_env": app_env, "unverified_operations": frozenset(enabled)}
    )
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))
    identity = SimpleNamespace(user=SimpleNamespace(id=uuid4()))
    with (
        patch.object(qb, "authorize") as authorize,
        patch.object(qb, "load", return_value={}),
        patch.object(qb, "_execute_builtin_sandbox_quickbooks_import") as samples,
    ):
        qb.import_quickbooks(uuid4(), request, identity, MagicMock(), dry_run=dry_run)  # type: ignore[arg-type]
    return authorize, samples


def test_hosted_import_without_a_connection_writes_nothing() -> None:
    with pytest.raises(DomainError) as refused:
        run("production")
    assert refused.value.code == "ERR_PROVIDER_NOT_CONNECTED"


def test_sample_import_stays_available_locally_or_when_named() -> None:
    assert run("local")[1].called
    assert run("production", "quickbooks_sample_import")[1].called


@pytest.mark.parametrize("dry_run", [False, True])
def test_a_real_import_needs_posting_rights(dry_run: bool) -> None:
    authorize, _ = run("local", dry_run=dry_run)
    assert authorize.call_args.kwargs["posting"] is (not dry_run)
