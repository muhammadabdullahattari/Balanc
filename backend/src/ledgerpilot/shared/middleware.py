"""Bounded bodies, request correlation, CSRF and distributed auth throttling."""

import json
import logging
import os
import secrets
import time
from uuid import UUID, uuid4

from anyio import fail_after
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ledgerpilot.identity.dependencies import CSRF_COOKIE
from ledgerpilot.identity.security import digest
from ledgerpilot.platform_admin.security import ADMIN_CSRF_COOKIE, ADMIN_CSRF_HEADER
from ledgerpilot.shared.admission import RedisAdmission
from ledgerpilot.shared.telemetry import emit

logger = logging.getLogger("ledgerpilot.requests")


class FoundationMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._active = 0
        self._heavy = 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            try:
                import asyncio

                from ledgerpilot.observability.metrics import record_event_loop_lag

                loop = asyncio.get_running_loop()
                t0 = loop.time()
                loop.call_soon(lambda: record_event_loop_lag(loop.time() - t0))
            except (RuntimeError, ImportError):
                pass

        if scope["type"] != "http" or scope["path"].startswith("/health/"):
            await self._handle(scope, receive, send)
            return
        settings = scope["app"].state.settings
        heavy = scope["path"].endswith(
            (
                "/evidence/upload",
                "/exports/snapshots",
                "/exports/evidence-pack.zip",
                "/quickbooks/import",
            )
        )
        if self._active >= settings.api_max_in_flight or (
            heavy and self._heavy >= settings.heavy_max_in_flight
        ):
            request_id = str(uuid4())
            emit("request.over_capacity", status=503, request_id=request_id)
            await JSONResponse(
                {
                    "error": {"code": "ERR_BUSY", "message": "Service busy. Retry shortly."},
                    "request_id": request_id,
                },
                status_code=503,
                headers={"Retry-After": "1", "X-Request-ID": request_id},
            )(scope, receive, send)
            return
        self._active += 1
        self._heavy += int(heavy)
        try:
            await self._handle(scope, receive, send)
        finally:
            self._active -= 1
            self._heavy -= int(heavy)

    async def _handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        try:
            request_id = str(UUID(request.headers.get("x-request-id", "")))
        except ValueError:
            request_id = str(uuid4())
        scope.setdefault("state", {})["request_id"] = request_id
        settings = scope["app"].state.settings
        started = time.monotonic()

        async def reject(code: str, message: str, status: int, retry_after: int = 0) -> None:
            emit(
                "request.rejected",
                level=logging.WARNING,
                code=code,
                status=status,
                request_id=request_id,
            )
            response = JSONResponse(
                {"error": {"code": code, "message": message}, "request_id": request_id},
                status_code=status,
                headers={
                    "X-Request-ID": request_id,
                    "Cache-Control": "no-store",
                    **({"Retry-After": str(retry_after)} if retry_after else {}),
                },
            )
            await response(scope, receive, send)

        signed_webhook = request.method == "POST" and (
            request.url.path == f"{settings.api_v1_prefix}/billing/stripe/webhook"
            or request.url.path == f"{settings.api_v1_prefix}/webhooks/inbound-email"
            or request.url.path == f"{settings.api_v1_prefix}/webhooks/email-events"
            or request.url.path == f"{settings.api_v1_prefix}/webhooks/whatsapp"
            or request.url.path == f"{settings.api_v1_prefix}/webhooks/payments/safepay"
            or request.url.path == f"{settings.api_v1_prefix}/webhooks/payments/payfast"
            or request.url.path.startswith(f"{settings.api_v1_prefix}/webhooks/ecommerce/")
            or request.url.path.startswith(f"{settings.api_v1_prefix}/public-uploads/")
            or request.url.path.startswith("/public/v1/")
        )
        admin_prefix = settings.admin_api_prefix.rstrip("/")
        is_admin_path = bool(admin_prefix) and (
            request.url.path == admin_prefix or request.url.path.startswith(admin_prefix + "/")
        )
        if is_admin_path:
            origin = request.headers.get("origin")
            if settings.app_env not in {"local", "test"} and not settings.admin_allowed_origins:
                await reject("ERR_NOT_FOUND", "Record not found.", 404)
                return
            if origin and origin not in settings.admin_allowed_origins:
                await reject("ERR_NOT_FOUND", "Record not found.", 404)
                return
            if request.method not in {"GET", "HEAD", "OPTIONS"}:
                admin_cookie = request.cookies.get(ADMIN_CSRF_COOKIE, "")
                admin_csrf = request.headers.get(ADMIN_CSRF_HEADER, "")
                if (
                    not admin_cookie
                    or not admin_cookie.isascii()
                    or not admin_csrf.isascii()
                    or not secrets.compare_digest(admin_cookie, admin_csrf)
                ):
                    await reject("ERR_CSRF", "Origin or CSRF check failed.", 403)
                    return

        if (
            request.method not in {"GET", "HEAD", "OPTIONS"}
            and not signed_webhook
            and not is_admin_path
        ):
            cookie = request.cookies.get(CSRF_COOKIE, "")
            csrf = request.headers.get("x-csrf-token", "")
            origin = request.headers.get("origin")
            is_railway = bool(
                os.environ.get("RAILWAY_PROJECT_ID") or os.environ.get("RAILWAY_ENVIRONMENT")
            )
            origin_allowed = origin in settings.allowed_origins or (
                is_railway
                and not settings.require_restricted_db_role
                and bool(
                    origin
                    and origin.startswith("https://balanc")
                    and origin.endswith((".vercel.app", ".railway.app"))
                )
            )
            if (
                not origin_allowed
                or not cookie
                or not cookie.isascii()
                or not csrf.isascii()
                or not secrets.compare_digest(cookie, csrf)
            ):
                await reject("ERR_CSRF", "Origin or CSRF check failed.", 403)
                return
        chunks: list[bytes] = []
        size = 0
        path = scope["path"]
        api_prefix = settings.api_v1_prefix
        upload = request.method == "POST" and path.endswith("/evidence/upload")
        public_upload = request.method == "POST" and path.startswith(
            f"{api_prefix}/public-uploads/"
        )
        ai_form_draft = (
            request.method == "POST"
            and path.startswith(f"{api_prefix}/businesses/")
            and path.endswith("/ai/form-drafts")
        )
        wa_simulate = (
            request.method == "POST"
            and path.startswith(f"{api_prefix}/businesses/")
            and path.endswith("/whatsapp/simulate-inbound")
        )
        # Receipt capture sends the photo or PDF base64-encoded inside JSON: a 4 MB
        # picture (the reader's cap) is about 5.5 MB once encoded.
        document_ingest = (
            request.method == "POST"
            and path.startswith(f"{api_prefix}/businesses/")
            and path.endswith("/documents/ingest")
        )
        if upload or public_upload:
            maximum = settings.evidence_max_bytes
        elif document_ingest:
            maximum = max(262144, 8 * 1024 * 1024)
        elif ai_form_draft:
            maximum = max(262144, 7 * 1024 * 1024)
        elif wa_simulate:
            maximum = max(262144, 4 * 1024 * 1024)
        else:
            maximum = 262144
        if upload:
            from ledgerpilot.identity.dependencies import upload_preflight
            from ledgerpilot.shared.errors import DomainError

            try:
                parts = scope["path"].removeprefix(settings.api_v1_prefix).split("/")
                if (
                    len(parts) != 5
                    or parts[1] != "businesses"
                    or parts[3:] != ["evidence", "upload"]
                ):
                    await reject("ERR_NOT_FOUND", "Record not found.", 404)
                    return
                business_id = UUID(parts[2])
            except ValueError:
                await reject("ERR_NOT_FOUND", "Record not found.", 404)
                return
            try:
                await run_in_threadpool(upload_preflight, request, business_id)
            except DomainError as exc:
                await reject(exc.code, exc.message, exc.status, exc.retry_after or 0)
                return
            except SQLAlchemyError:
                await reject("ERR_DEPENDENCY", "Upload authorization is unavailable.", 503)
                return
        try:
            with fail_after(settings.request_body_timeout_seconds):
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    body = message.get("body", b"")
                    size += len(body)
                    if size > maximum:
                        await reject(
                            "ERR_REQUEST_SIZE", "Request exceeds the configured size limit.", 413
                        )
                        return
                    chunks.append(body)
                    if not message.get("more_body", False):
                        break
        except TimeoutError:
            await reject("ERR_REQUEST_TIMEOUT", "The request body took too long to arrive.", 408)
            return
        body = b"".join(chunks)
        third_party_webhook = request.method == "POST" and (
            path == f"{api_prefix}/billing/stripe/webhook"
            or path.startswith(f"{api_prefix}/webhooks/")
        )
        depth_limit = 24 if third_party_webhook else 10
        if not upload and not public_upload and excessive_depth(body, max_depth=depth_limit):
            await reject("ERR_JSON_DEPTH", "JSON nesting exceeds ten levels.", 422)
            return
        rate_guarded_public = request.method == "POST" and (
            scope["path"].startswith(settings.api_v1_prefix + "/auth/")
            or (bool(admin_prefix) and scope["path"].startswith(admin_prefix + "/auth/"))
            or public_upload
            or scope["path"] == f"{settings.api_v1_prefix}/webhooks/inbound-email"
            or scope["path"] == f"{settings.api_v1_prefix}/webhooks/email-events"
            or scope["path"] == f"{settings.api_v1_prefix}/webhooks/whatsapp"
            or scope["path"] == f"{settings.api_v1_prefix}/webhooks/payments/safepay"
            or scope["path"] == f"{settings.api_v1_prefix}/webhooks/payments/payfast"
            or scope["path"].startswith(f"{settings.api_v1_prefix}/webhooks/ecommerce/")
        )
        if rate_guarded_public:
            # Counters commit independently so failed requests cannot roll them back.
            ip = request.client.host if request.client else "unknown"
            keys = [(digest("ip:" + ip), settings.rate_auth_ip_budget)]
            try:
                data = json.loads(body)
                if isinstance(data, dict) and isinstance(data.get("email"), str):
                    keys.append(
                        (
                            digest("identity:" + data["email"].strip().casefold()),
                            settings.rate_auth_identity_budget,
                        )
                    )
            except (ValueError, TypeError, RecursionError):
                pass
            limited = 0
            try:
                limited = await run_in_threadpool(
                    rate_limited,
                    scope["app"].state.rate_sessions,
                    keys,
                    window_seconds=settings.rate_window_seconds,
                    cooldown_max_seconds=settings.rate_cooldown_max_seconds,
                )
            except Exception as error:
                emit(
                    "rate_limiter.unavailable",
                    level=logging.ERROR,
                    error=error,
                    request_id=request_id,
                )
                is_railway = bool(
                    os.environ.get("RAILWAY_PROJECT_ID") or os.environ.get("RAILWAY_ENVIRONMENT")
                )
                if settings.app_env in {"local", "test"} or is_railway:
                    logger.warning(
                        "Rate limiter unavailable in %s (%s); fallback to memory",
                        settings.app_env,
                        error,
                    )
                    limited = in_memory_rate_limited(
                        keys,
                        window_seconds=settings.rate_window_seconds,
                        cooldown_max_seconds=settings.rate_cooldown_max_seconds,
                    )
                else:
                    await reject(
                        "ERR_DEPENDENCY",
                        "LedgerPilot is temporarily unavailable. Wait a moment and try again.",
                        503,
                    )
                    return
            if limited:
                await reject(
                    "ERR_RATE_LIMIT", "Too many attempts. Try again shortly.", 429, limited
                )
                return
        delivered = False

        async def replay() -> Message:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        async def correlated(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.extend(
                    [
                        (b"x-request-id", request_id.encode()),
                        (b"cache-control", b"no-store"),
                        (b"x-content-type-options", b"nosniff"),
                    ]
                )
                message["headers"] = headers
                logger.info(
                    json.dumps(
                        {
                            "event": "request",
                            "request_id": request_id,
                            "user_id": scope["state"].get("user_id"),
                            "business_id": scope["state"].get("business_id"),
                            "method": request.method,
                            "status": message["status"],
                            "duration_ms": round((time.monotonic() - started) * 1000, 2),
                        }
                    )
                )
            await send(message)

        await self.app(scope, replay, correlated)


def rate_limited(
    factory: sessionmaker[Session] | RedisAdmission,
    keys: list[tuple[str, int]],
    *,
    window_seconds: int = 60,
    cooldown_max_seconds: int = 60,
) -> int:
    if not 1 <= window_seconds <= 3600 or not 1 <= cooldown_max_seconds <= 3600:
        raise ValueError("Rate timing must be within the configured bounds")
    if isinstance(factory, RedisAdmission):
        return factory.check(keys, window_seconds, cooldown_max_seconds)
    delay = 0
    with factory.begin() as db:
        for key, limit in sorted(keys):
            row = (
                db.execute(
                    text("""
                INSERT INTO app.auth_rate_buckets(key,started_at,attempts,blocked_until)
                VALUES(:key,now(),1,NULL) ON CONFLICT(key) DO UPDATE SET
                attempts=CASE WHEN app.auth_rate_buckets.started_at <
                  now()-make_interval(secs=>:window)
                  THEN 1 ELSE least(app.auth_rate_buckets.attempts+1,1000) END,
                started_at=CASE WHEN app.auth_rate_buckets.started_at <
                  now()-make_interval(secs=>:window)
                  THEN now() ELSE app.auth_rate_buckets.started_at END,
                blocked_until=CASE
                  WHEN app.auth_rate_buckets.started_at < now()-make_interval(secs=>:window)
                    THEN CASE WHEN app.auth_rate_buckets.blocked_until>now()
                      THEN app.auth_rate_buckets.blocked_until ELSE NULL END
                  WHEN app.auth_rate_buckets.attempts>=:budget THEN greatest(
                    coalesce(app.auth_rate_buckets.blocked_until,now()),now()+
                    least(power(2,least(app.auth_rate_buckets.attempts-:budget,12)),:cooldown)::int
                    * interval '1 second')
                  ELSE app.auth_rate_buckets.blocked_until END
                RETURNING attempts, blocked_until>now() AS blocked, ceil(extract(epoch FROM
                    greatest(blocked_until,started_at+make_interval(secs=>:window))-now())) AS wait
            """),
                    {
                        "key": key,
                        "budget": limit,
                        "window": window_seconds,
                        "cooldown": cooldown_max_seconds,
                    },
                )
                .mappings()
                .one()
            )
            if row["attempts"] > limit or row["blocked"]:
                delay = max(delay, max(1, int(row["wait"])))
    if delay:
        emit(
            "rate_limiter.exceeded",
            level=logging.WARNING,
            code="ERR_RATE_LIMIT",
            count=len(keys),
            window_seconds=window_seconds,
        )
    return delay


_LOCAL_RATE_BUCKETS: dict[str, tuple[float, int, float]] = {}


def in_memory_rate_limited(
    keys: list[tuple[str, int]],
    *,
    window_seconds: int = 60,
    cooldown_max_seconds: int = 60,
) -> int:
    now_ts = time.time()
    delay = 0
    for key, limit in keys:
        started_at, count, blocked_until = _LOCAL_RATE_BUCKETS.get(key, (now_ts, 0, 0.0))
        if blocked_until > now_ts:
            delay = max(delay, max(1, int(blocked_until - now_ts)))
            continue
        if now_ts - started_at > window_seconds:
            started_at = now_ts
            count = 1
        else:
            count += 1
        if count > limit:
            cooldown = min(float(cooldown_max_seconds), 2.0 ** min(count - limit, 12))
            blocked_until = now_ts + cooldown
            delay = max(delay, max(1, int(cooldown)))
        _LOCAL_RATE_BUCKETS[key] = (started_at, count, blocked_until)
    return delay


def excessive_depth(body: bytes, max_depth: int = 10) -> bool:
    depth = 0
    quoted = escaped = False
    for byte in body:
        if quoted:
            if escaped:
                escaped = False
            elif byte == 92:
                escaped = True
            elif byte == 34:
                quoted = False
        elif byte == 34:
            quoted = True
        elif byte in (91, 123):
            depth += 1
            if depth > max_depth:
                return True
        elif byte in (93, 125):
            depth -= 1
    return False
