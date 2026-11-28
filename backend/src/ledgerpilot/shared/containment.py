"""Keep features that are not ready for hosted use switched off.

They stay available in local and test profiles. A hosted deployment must name an
operation in ``UNVERIFIED_OPERATIONS`` to run it.
"""

import os
from collections.abc import Callable
from typing import Any

from fastapi import Depends, Request

from ledgerpilot.config import Settings, UnverifiedOperation
from ledgerpilot.shared.errors import DomainError

_RAILWAY_MARKERS = ("RAILWAY_PROJECT_ID", "RAILWAY_ENVIRONMENT", "RAILWAY_SERVICE_ID")


def is_hosted(settings: Settings) -> bool:
    # APP_ENV defaults to "local", so a Railway service that never set it is still hosted.
    on_railway = any(os.environ.get(name) for name in _RAILWAY_MARKERS)
    return on_railway or settings.app_env not in {"local", "test"}


def operation_allowed(settings: Settings, operation: UnverifiedOperation) -> bool:
    return operation in settings.unverified_operations or not is_hosted(settings)


def guarded(operation: UnverifiedOperation) -> list[Any]:
    """Route dependencies that reject the request before its handler runs."""

    def check(request: Request) -> None:
        if not operation_allowed(request.app.state.settings, operation):
            raise DomainError(
                "ERR_FEATURE_UNAVAILABLE",
                "This feature is currently unavailable. No changes were made.",
                403,
            )

    dependency: Callable[[Request], None] = check
    return [Depends(dependency)]
