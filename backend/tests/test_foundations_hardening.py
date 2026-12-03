"""Unit and contract tests verifying all 4 Foundations fixes end-to-end."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from ledgerpilot.autonomous import router as autonomous_mod
from ledgerpilot.config import Settings
from ledgerpilot.connectors import router as connectors_mod
from ledgerpilot.identity import mail as mail_mod
from ledgerpilot.identity.dependencies import db_session
from ledgerpilot.jobs import handlers as job_handlers
from ledgerpilot.jobs import scheduler as scheduler_mod
from ledgerpilot.main import startup_migrations_enabled
from ledgerpilot.notifications import worker as notif_worker
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.workspace import chasing as chasing_mod
from ledgerpilot.workspace import p3_automation as p3_mod


def _hosted_settings(**overrides: Any) -> Settings:
    fernet1 = Fernet.generate_key().decode()
    fernet2 = Fernet.generate_key().decode()
    defaults: dict[str, Any] = {
        "app_env": "test",
        "mfa_encryption_key": SecretStr(fernet1),
        "evidence_encryption_key": SecretStr(fernet2),
        "export_signing_private_key": SecretStr("a" * 64),
        "auth_delivery_enabled": True,
        "email_async_outbox": True,
        "inbound_email_webhook_secret": SecretStr("inbound-secret-32-chars-minimum-ok"),
        "email_webhook_secret": SecretStr("email-events-secret-32-chars-ok"),
    }
    defaults.update(overrides)
    return Settings(**defaults)


# ---------------------------------------------------------------------------
# Foundation 1: Restricted Database Role & Startup Guardrails
# ---------------------------------------------------------------------------


def test_require_restricted_db_role_rejects_postgres_even_on_railway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RAILWAY_ENVIRONMENT", "production")
    with pytest.raises(ValidationError, match="restricted application database role"):
        Settings(
            app_env="production",
            app_db_user="postgres",
            database_url=SecretStr(
                "postgresql+psycopg://postgres:secret@db.railway.internal:5432/railway"
            ),
            require_restricted_db_role=True,
            mfa_encryption_key=SecretStr(Fernet.generate_key().decode()),
            evidence_encryption_key=SecretStr(Fernet.generate_key().decode()),
            export_signing_private_key=SecretStr("b" * 64),
            frontend_origins="https://balanc.example.com",
        )


def test_startup_migrations_disabled_for_restricted_runtime_role() -> None:
    restricted = _hosted_settings(
        app_db_user="ledgerpilot_app",
        database_url=SecretStr(
            "postgresql+psycopg://ledgerpilot_app:pw@db.railway.internal:5432/ledgerpilot"
        ),
    )
    assert startup_migrations_enabled({"RAILWAY_ENVIRONMENT": "production"}, restricted) is False
    assert (
        startup_migrations_enabled(
            {"RAILWAY_ENVIRONMENT": "production", "AUTO_MIGRATE": "0"}, restricted
        )
        is False
    )
    assert (
        startup_migrations_enabled(
            {"RAILWAY_ENVIRONMENT": "production"},
            _hosted_settings(require_restricted_db_role=True),
        )
        is False
    )


# ---------------------------------------------------------------------------
# Foundation 2: Timezone Scheduler & Real Domain Dispatch
# ---------------------------------------------------------------------------


def test_compute_next_run_honors_workspace_timezone() -> None:
    anchor = datetime(2026, 3, 15, 10, 0, tzinfo=UTC)
    nxt = scheduler_mod.compute_next_run(
        "amortization_monthly", from_dt=anchor, timezone="Asia/Karachi"
    )
    # 2026-04-01 00:01 PKT (UTC+5) == 2026-03-31 19:01 UTC
    assert nxt == datetime(2026, 3, 31, 19, 1, tzinfo=UTC)


def test_scheduler_dispatches_real_domain_handlers_and_enforces_auto_post_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = MagicMock()
    bid, actor = uuid4(), uuid4()
    settings = _hosted_settings()
    monkeypatch.setattr(scheduler_mod, "set_context", lambda *_a, **_k: None)

    # 1. accrual_month_end_scan calls scan_month_end_accruals
    called: list[str] = []
    monkeypatch.setattr(
        "ledgerpilot.workspace.accruals.scan_month_end_accruals",
        lambda _db, _b, _pe, _u: called.append("scan") or [{"id": "1"}],
    )
    status, cnt, summary = scheduler_mod.dispatch_scheduled_job(
        db,
        settings,
        business_id=bid,
        actor_id=actor,
        job_kind="accrual_month_end_scan",
        as_of=date(2026, 10, 31),
    )
    assert status == "completed" and cnt == 1 and called == ["scan"]
    assert summary["staged"] == 1

    # 2. amortization_monthly skips when auto-post policy is disabled (safe default)
    monkeypatch.setattr(
        "ledgerpilot.workspace.auto_post.should_auto_post",
        lambda *_a, **_k: (False, None),
    )
    status2, cnt2, summary2 = scheduler_mod.dispatch_scheduled_job(
        db,
        settings,
        business_id=bid,
        actor_id=actor,
        job_kind="amortization_monthly",
        as_of=date(2026, 11, 1),
    )
    assert status2 == "skipped" and cnt2 == 0
    assert summary2["reason"] == "auto_post_policy_disabled"


def test_p2_notification_worker_prefers_https_provider_over_raw_smtp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RESEND_API_KEY", "re_test_key")
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        mail_mod,
        "_deliver_raw",
        lambda _s, to, subj, _body, **_k: sent.append((to, subj)) or [],
    )
    delivery = notif_worker.Delivery(
        job_id=uuid4(),
        recipient="owner@example.com",
        kind="overdue_invoices",
        count=3,
    )
    outcome, code = notif_worker._send(_hosted_settings(), delivery)
    assert outcome == "sent" and code is None
    assert sent and sent[0][0] == "owner@example.com"


# ---------------------------------------------------------------------------
# Foundation 3: Encrypted Async Email Outbox & Bounce Suppression
# ---------------------------------------------------------------------------


def test_identity_mail_payload_is_encrypted_and_skips_expired_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _hosted_settings()
    secret_token = "raw-reset-token-never-plaintext-999"
    enc = mail_mod.encrypt_mail_payload(
        settings,
        {
            "recipient": "user@example.com",
            "purpose": "reset",
            "token": secret_token,
            "expires_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
        },
    )
    assert enc["encrypted"] is True
    assert secret_token not in json.dumps(enc)

    decrypted = mail_mod.decrypt_mail_payload(settings, enc)
    assert decrypted["token"] == secret_token

    delivered: list[str] = []
    monkeypatch.setattr(job_handlers, "get_settings", lambda: settings)
    monkeypatch.setattr(job_handlers, "deliver", lambda *_a: delivered.append("sent"))
    res = job_handlers.handle_identity_smtp(MagicMock(), None, None, enc)
    assert res == {"skipped": True, "reason": "token_expired"}
    assert delivered == []


def test_async_enqueue_mail_for_system_identity_does_not_double_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _hosted_settings(email_async_outbox=True)
    queued: list[dict[str, Any]] = []
    direct: list[str] = []

    class FakeSession:
        pass

    monkeypatch.setattr(
        "ledgerpilot.jobs.service.enqueue_system",
        lambda _db, **kw: queued.append(kw) or uuid4(),
    )
    monkeypatch.setattr(mail_mod, "deliver", lambda *_a: direct.append("direct"))

    mail_mod.enqueue_mail(
        FakeSession(),
        settings,
        "newuser@example.com",
        "verify",
        "opaque-verify-token-abc",
    )
    assert len(queued) == 1
    assert queued[0]["queue"] == "email"
    assert queued[0]["kind"] == "identity_smtp"
    assert queued[0]["payload"]["encrypted"] is True
    assert "opaque-verify-token-abc" not in json.dumps(queued[0]["payload"])
    assert direct == []


def test_production_email_rejects_resend_sandbox_sender(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RESEND_API_KEY", "re_live_123")
    monkeypatch.setenv("RESEND_FROM", "onboarding@resend.dev")
    monkeypatch.delenv("BREVO_API_KEY", raising=False)
    monkeypatch.delenv("SENDGRID_API_KEY", raising=False)
    with pytest.raises(ValidationError, match="verified RESEND_FROM domain"):
        Settings(
            app_env="production",
            app_db_user="ledgerpilot_app",
            database_url=SecretStr(
                "postgresql+psycopg://ledgerpilot_app:pw@db.railway.internal:5432/ledgerpilot"
            ),
            rate_redis_url=SecretStr("redis://redis.railway.internal:6379/0"),
            mfa_encryption_key=SecretStr(Fernet.generate_key().decode()),
            evidence_encryption_key=SecretStr(Fernet.generate_key().decode()),
            export_signing_private_key=SecretStr("c" * 64),
            frontend_origins="https://app.example.com",
            email_async_outbox=True,
        )


def test_email_events_webhook_verifies_hmac_and_records_suppression() -> None:
    secret = "email-events-secret-32-chars-ok"
    settings = _hosted_settings(email_webhook_secret=SecretStr(secret))
    db = MagicMock()

    app = FastAPI()
    app.state.settings = settings
    app.include_router(connectors_mod.router)
    app.dependency_overrides[db_session] = lambda: db

    @app.exception_handler(DomainError)
    async def on_err(request: Request, error: DomainError) -> JSONResponse:
        return JSONResponse({"error": {"code": error.code}}, status_code=error.status)

    client = TestClient(app, raise_server_exceptions=False)
    body = json.dumps(
        {
            "type": "email.bounced",
            "provider": "resend",
            "data": {"to": ["bounced@example.com"]},
        }
    ).encode()

    # Unsigned rejected
    assert client.post("/webhooks/email-events", content=body).status_code == 401

    # Valid HMAC accepted and writes suppression
    ts = int(time.time())
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    resp = client.post(
        "/webhooks/email-events",
        content=body,
        headers={"x-email-webhook-signature": f"t={ts},v1={sig}"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"accepted": True, "event": "email.bounced", "suppressed": 1}
    assert db.execute.called


# ---------------------------------------------------------------------------
# Foundation 4: Hardened Hosted Endpoints & Honest Defaults
# ---------------------------------------------------------------------------


def test_public_upload_unlocked_on_hosted_and_rejects_replayed_or_used_tokens() -> None:
    settings = _hosted_settings().model_copy(update={"app_env": "production"})
    db = MagicMock()
    # DB claim returns None -> token already consumed or expired
    db.execute.return_value.mappings.return_value.first.return_value = None

    app = FastAPI()
    app.state.settings = settings
    app.include_router(autonomous_mod.router)
    app.dependency_overrides[db_session] = lambda: db

    @app.exception_handler(DomainError)
    async def on_err(request: Request, error: DomainError) -> JSONResponse:
        return JSONResponse({"error": {"code": error.code, "message": error.message}}, error.status)

    client = TestClient(app, raise_server_exceptions=False)
    token, _ = chasing_mod.create_signed_upload_token(
        settings, business_id=uuid4(), chase_event_id=uuid4()
    )
    resp = client.post(
        f"/public-uploads/{token}",
        json={"filename": "receipt.pdf", "file_content_b64": "JVBERi0xLjQ="},
    )
    # Not 403 ERR_FEATURE_UNAVAILABLE — reaches real single-use DB token validation (410)
    assert resp.status_code == 410, resp.text
    assert resp.json()["error"]["code"] == "ERR_TOKEN_EXPIRED"


def test_supplier_payment_csv_cell_neutralizes_formula_injection() -> None:
    assert p3_mod._safe_csv_cell('=HYPERLINK("http://evil")').startswith("'=")
    assert p3_mod._safe_csv_cell("+SUM(A1:A2)").startswith("'+")
    assert p3_mod._safe_csv_cell("-100").startswith("'-")
    assert p3_mod._safe_csv_cell("@cmd").startswith("'@")
    assert p3_mod._safe_csv_cell("Acme Corp") == "Acme Corp"


def test_hosted_ecommerce_and_cloud_drive_refuse_synthetic_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hosted = _hosted_settings().model_copy(
        update={
            "app_env": "production",
            "unverified_operations": frozenset({"ecommerce_sync", "cloud_drive_sync"}),
        }
    )
    db = MagicMock()
    monkeypatch.setattr(connectors_mod, "authorize", lambda *_a, **_k: None)
    monkeypatch.setattr(connectors_mod, "get_business", lambda *_a, **_k: MagicMock(currency="USD"))

    req = MagicMock()
    req.app.state.settings = hosted
    ident = MagicMock()
    ident.user.id = uuid4()

    with pytest.raises(DomainError) as ecom_err:
        connectors_mod.sync_ecommerce_sales_connector(
            uuid4(),
            "shopify",
            connectors_mod.EcommerceSyncRequest(orders=[]),
            req,
            ident,
            db,
        )
    assert ecom_err.value.status == 422

    with pytest.raises(DomainError) as drive_err:
        connectors_mod.sync_cloud_drive_folder(
            uuid4(),
            "google_drive",
            connectors_mod.CloudDriveSyncRequest(files=[]),
            req,
            ident,
            db,
        )
    assert drive_err.value.status == 422


def test_bulk_ingestion_records_honest_zero_progress_and_queues_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = MagicMock()
    monkeypatch.setattr(p3_mod, "require_role", lambda *_a, **_k: None)
    monkeypatch.setattr(p3_mod, "_record_p3_audit", lambda *_a, **_k: None)
    monkeypatch.setattr(
        p3_mod, "_ensure_p4_tenant_quota_row", lambda *_a, **_k: {"max_concurrent_workers": 6}
    )
    enqueued_chunks: list[int] = []
    monkeypatch.setattr(
        "ledgerpilot.documents.fair_share_queue.enqueue_ingestion_job",
        lambda _db, **kw: enqueued_chunks.append(int(kw["page_count"])) or uuid4(),
    )
    user = MagicMock()
    user.user.id = uuid4()

    res = p3_mod.submit_p4_bulk_ingestion_batch(
        uuid4(),
        p3_mod.P4BulkIngestionSubmitInput(
            batch_reference="Q4-ARCHIVE",
            worker_lane="bulk_background",
            source_channel="archive_backfill_zip",
            total_pages=1000,
            tenant_concurrency_slots=4,
        ),
        user,
        db,
    )
    assert res["status"] == "draining"
    assert res["processed_pages"] == 0
    assert res["throughput_pages_per_sec"] == 0.0
    assert res["queued_chunks"] == 4
    assert sum(enqueued_chunks) == 1000


def test_ocr_allows_railway_private_hostname_and_rejects_public_hosts() -> None:
    token = "a" * 36
    valid = Settings(
        _env_file=None,
        app_env="production",
        database_url="postgresql+psycopg://ledgerpilot_app:pw@postgres-1i3l.railway.internal:5432/ledgerpilot",
        app_db_user="ledgerpilot_app",
        require_restricted_db_role=True,
        session_signing_key="x" * 40,
        mfa_encryption_key=Fernet.generate_key().decode(),
        evidence_encryption_key=Fernet.generate_key().decode(),
        export_signing_private_key=secrets.token_hex(32),
        ocr_enabled=True,
        ocr_service_url="http://balanc-ocr.railway.internal:8071/extract",
        ocr_service_token=token,
    )
    assert valid.ocr_enabled is True

    with pytest.raises(ValueError, match="local private extraction endpoint"):
        Settings(
            _env_file=None,
            app_env="production",
            database_url="postgresql+psycopg://ledgerpilot_app:pw@postgres-1i3l.railway.internal:5432/ledgerpilot",
            app_db_user="ledgerpilot_app",
            require_restricted_db_role=True,
            session_signing_key="x" * 40,
            mfa_encryption_key=Fernet.generate_key().decode(),
            evidence_encryption_key=Fernet.generate_key().decode(),
            export_signing_private_key=secrets.token_hex(32),
            ocr_enabled=True,
            ocr_service_url="http://evil.example.com:8071/extract",
            ocr_service_token=token,
        )


def test_fail_job_casts_backoff_delay_to_numeric() -> None:
    from decimal import Decimal

    from ledgerpilot.jobs import service as jobs_service

    db = MagicMock()
    db.execute.return_value.scalar.return_value = "queued"
    outcome = jobs_service.fail_job(
        db,
        uuid4(),
        uuid4(),
        "ERR_UNKNOWN_KIND",
        "Unknown kind",
        attempts=2,
    )
    assert outcome == "queued"
    sql_arg, params_arg = db.execute.call_args.args
    assert "CAST(:delay AS numeric)" in str(sql_arg)
    assert isinstance(params_arg["delay"], Decimal)


def test_cloudmersive_scanner_verdicts_and_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    import io
    import urllib.request

    from ledgerpilot.documents import storage as storage_mod

    cm_settings = Settings(
        _env_file=None,
        app_env="production",
        database_url="postgresql+psycopg://ledgerpilot_app:pw@postgres-1i3l.railway.internal:5432/ledgerpilot",
        app_db_user="ledgerpilot_app",
        require_restricted_db_role=True,
        session_signing_key="x" * 40,
        mfa_encryption_key=Fernet.generate_key().decode(),
        evidence_encryption_key=Fernet.generate_key().decode(),
        export_signing_private_key=secrets.token_hex(32),
        malware_scan_provider="cloudmersive",
        cloudmersive_api_key="test-cm-key-1234",
    )

    class FakeResp:
        def __init__(self, payload: bytes, status: int = 200) -> None:
            self._buf = io.BytesIO(payload)
            self.status = status

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def __enter__(self) -> FakeResp:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    def make_opener(payload: bytes, status: int = 200) -> Any:
        class FakeOpener:
            def open(self, req: urllib.request.Request, timeout: float = 10.0) -> FakeResp:
                assert req.full_url == "https://api.cloudmersive.com/virus/scan/file"
                assert req.get_header("Apikey") == "test-cm-key-1234"
                assert b'name="inputFile"' in (req.data or b"")
                return FakeResp(payload, status=status)

        return lambda *_handlers: FakeOpener()

    monkeypatch.setattr(
        urllib.request,
        "build_opener",
        make_opener(b'{"CleanResult": true, "FoundViruses": null}'),
    )
    assert storage_mod.scan(b"%PDF-1.4 clean", cm_settings) == "Cloudmersive VirusScan/v1"

    monkeypatch.setattr(
        urllib.request,
        "build_opener",
        make_opener(
            b'{"CleanResult": false, '
            b'"FoundViruses": [{"FileName": "upload.bin", "VirusName": "Eicar"}]}'
        ),
    )
    with pytest.raises(DomainError) as malware_err:
        storage_mod.scan(b"eicar-bytes", cm_settings)
    assert malware_err.value.code == "ERR_MALWARE"
    assert malware_err.value.status == 422

    monkeypatch.setattr(
        urllib.request,
        "build_opener",
        make_opener(b'{"Unexpected": true}'),
    )
    with pytest.raises(DomainError) as bad_err:
        storage_mod.scan(b"ambiguous", cm_settings)
    assert bad_err.value.code == "ERR_SCAN_UNAVAILABLE"
    assert bad_err.value.status == 503

    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            app_env="production",
            database_url="postgresql+psycopg://ledgerpilot_app:pw@postgres-1i3l.railway.internal:5432/ledgerpilot",
            app_db_user="ledgerpilot_app",
            require_restricted_db_role=True,
            session_signing_key="x" * 40,
            mfa_encryption_key=Fernet.generate_key().decode(),
            evidence_encryption_key=Fernet.generate_key().decode(),
            export_signing_private_key=secrets.token_hex(32),
            malware_scan_provider="cloudmersive",
            cloudmersive_api_key="test-cm-key-1234",
            cloudmersive_base_url="http://insecure.example.com",
        )
