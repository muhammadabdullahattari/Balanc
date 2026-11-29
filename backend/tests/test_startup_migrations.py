"""Whether the API migrates the schema itself at start-up."""

import pytest

from ledgerpilot.main import startup_migrations_enabled

RAILWAY = {"RAILWAY_SERVICE_ID": "svc"}


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({}, False),
        ({"AUTO_MIGRATE": "1"}, True),
        (RAILWAY, True),
        ({**RAILWAY, "AUTO_MIGRATE": "1"}, True),
        # A release step that migrates with the owner role turns it off explicitly.
        ({**RAILWAY, "AUTO_MIGRATE": "0"}, False),
        ({**RAILWAY, "AUTO_MIGRATE": "false"}, False),
        ({**RAILWAY, "AUTO_MIGRATE": "off"}, False),
        ({"AUTO_MIGRATE": "0"}, False),
    ],
)
def test_startup_migrations_follow_auto_migrate(environ: dict[str, str], expected: bool) -> None:
    assert startup_migrations_enabled(environ) is expected
