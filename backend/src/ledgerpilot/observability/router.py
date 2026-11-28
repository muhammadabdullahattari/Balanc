"""Prometheus metrics endpoint exposition router."""

import secrets

from fastapi import APIRouter, Request, Response

from ledgerpilot.observability.metrics import format_prometheus_metrics
from ledgerpilot.shared.containment import is_hosted
from ledgerpilot.shared.errors import DomainError

router = APIRouter(tags=["observability"])


def _allowed(request: Request) -> bool:
    """A configured token is always required; hosted without one, metrics are off."""
    settings = request.app.state.settings
    token = settings.metrics_token.get_secret_value() if settings.metrics_token else ""
    if not token:
        return not is_hosted(settings)
    sent = request.headers.get("authorization", "")
    return secrets.compare_digest(sent.encode(), f"Bearer {token}".encode())


@router.get(
    "/metrics",
    response_class=Response,
    responses={200: {"content": {"text/plain": {"schema": {"type": "string"}}}}},
)
def metrics(request: Request) -> Response:
    if not _allowed(request):
        raise DomainError("ERR_NOT_FOUND", "Not found.", 404)
    engine = getattr(request.app.state, "engine", None)
    content = format_prometheus_metrics(engine)
    return Response(content, media_type="text/plain; version=0.0.4; charset=utf-8")
