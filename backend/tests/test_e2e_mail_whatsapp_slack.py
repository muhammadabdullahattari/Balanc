"""E2E unit tests verifying synchronous email, PDF attachments, WhatsApp, and Slack delivery."""

from __future__ import annotations

import base64
import io
import json
import urllib.request
from datetime import date
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr

from ledgerpilot.audit import router as audit_router
from ledgerpilot.config import Settings
from ledgerpilot.identity import mail as mail_mod
from ledgerpilot.reports import router as reports_router
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.workspace import chasing as chasing_mod


def _live_settings(*, async_outbox: bool = True) -> Settings:
    return Settings(
        _env_file=None,
        app_env="local",
        auth_delivery_enabled=True,
        email_async_outbox=async_outbox,
        mfa_encryption_key=SecretStr(Fernet.generate_key().decode()),
        evidence_encryption_key=SecretStr(Fernet.generate_key().decode()),
        export_signing_private_key=SecretStr("a" * 64),
        smtp_host="smtp.gmail.com",
        smtp_port=587,
        smtp_from="sender@example.com",
        smtp_username="sender@example.com",
        smtp_password=SecretStr("app-password"),
        frontend_origins="https://balanc-amber.vercel.app",
    )


def test_mail_prefers_brevo_over_resend_sandbox_and_sends_pdf_attachment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RESEND_API_KEY", "re_sandbox_key")
    monkeypatch.delenv("RESEND_FROM", raising=False)
    monkeypatch.setenv("BREVO_API_KEY", "xkeysib_test_key")
    monkeypatch.delenv("SENDGRID_API_KEY", raising=False)

    sent_requests: list[tuple[str, dict[str, Any]]] = []

    class _FakeResp(io.BytesIO):
        status = 201

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_a: object) -> None:
            pass

    def fake_urlopen(req: urllib.request.Request, timeout: float = 15) -> _FakeResp:
        sent_requests.append((req.full_url, json.loads((req.data or b"{}").decode("utf-8"))))
        return _FakeResp(b'{"messageId":"brevo-1"}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    pdf_bytes = b"%PDF-1.4 sample chart report"
    ok, provider, errors = mail_mod.deliver_workspace_email(
        _live_settings(),
        "gamehalludba@gmail.com",
        "The car shop — Visual Profit Loss",
        "See attached PDF report.",
        tag="visual_report",
        html_body="<h1>Profit & Loss</h1>",
        attachments=[("profit-loss-2026-12-08.pdf", pdf_bytes, "application/pdf")],
    )
    assert ok is True
    assert provider == "brevo"
    assert errors == []
    assert len(sent_requests) == 1
    url, body = sent_requests[0]
    assert url == "https://api.brevo.com/v3/smtp/email"
    assert body["to"] == [{"email": "gamehalludba@gmail.com"}]
    assert body["attachment"] == [
        {
            "name": "profit-loss-2026-12-08.pdf",
            "content": base64.b64encode(pdf_bytes).decode("ascii"),
        }
    ]


def test_visual_financial_and_audit_email_deliver_synchronously_with_pdf_even_when_async_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bid, uid, aid = uuid4(), uuid4(), uuid4()
    settings = _live_settings(async_outbox=True)
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))
    identity = SimpleNamespace(user=SimpleNamespace(id=uid, email="owner@example.com"))
    db = MagicMock()
    biz = SimpleNamespace(id=bid, name="The car shop", currency="PKR")

    # 1. Financial Visual Report email
    monkeypatch.setattr(reports_router, "authorize", lambda *_a, **_k: None)
    monkeypatch.setattr(reports_router, "get_business", lambda *_a, **_k: biz)
    monkeypatch.setattr(reports_router, "is_email_suppressed", lambda *_a, **_k: False)
    monkeypatch.setattr(
        reports_router.visuals,
        "build_financial_visual_export",
        lambda *_a, fmt="html", **_k: (
            {
                "bytes": b"<html><body>Charts</body></html>",
                "filename": "report.html",
                "visual_source": "matplotlib_server_fallback",
            }
            if fmt == "html"
            else {
                "bytes": b"%PDF-1.4-financial",
                "filename": "profit-loss-2026-12-08.pdf",
                "visual_source": "matplotlib_server_fallback",
            }
        ),
    )
    captured_fin: list[dict[str, Any]] = []

    def fake_deliver_fin(
        _s: Settings, to: str, subj: str, body: str, **kw: Any
    ) -> tuple[bool, str, list[str]]:
        captured_fin.append({"to": to, "subj": subj, "kw": kw})
        return True, "brevo", []

    monkeypatch.setattr(reports_router, "deliver_workspace_email", fake_deliver_fin)

    out_fin = reports_router.email_visual_report(
        bid,
        reports_router.VisualEmailRequest(
            recipient_email="gamehalludba@gmail.com",
            report_type="profit-loss",
            start=date(2026, 1, 1),
            end=date(2026, 12, 8),
        ),
        req,  # type: ignore[arg-type]
        identity,  # type: ignore[arg-type]
        db,
    )
    assert out_fin["status"] == "sent"
    assert out_fin["provider"] == "brevo"
    assert out_fin["pdf_attached"] is True
    assert len(captured_fin) == 1
    assert captured_fin[0]["kw"]["attachments"][0][0] == "profit-loss-2026-12-08.pdf"

    # 2. Audit Visual Report email
    monkeypatch.setattr(audit_router, "authorize", lambda *_a, **_k: None)
    monkeypatch.setattr(audit_router, "get_business", lambda *_a, **_k: biz)
    monkeypatch.setattr(audit_router, "is_email_suppressed", lambda *_a, **_k: False)
    monkeypatch.setattr(
        audit_router.report_visuals,
        "build_audit_visual_export",
        lambda *_a, fmt="html", **_k: (
            {
                "bytes": b"<html><body>Audit</body></html>",
                "filename": "audit.html",
                "visual_source": "matplotlib_server_fallback",
            }
            if fmt == "html"
            else {
                "bytes": b"%PDF-1.4-audit",
                "filename": "audit-report.pdf",
                "visual_source": "matplotlib_server_fallback",
            }
        ),
    )
    captured_aud: list[dict[str, Any]] = []

    def fake_deliver_aud(
        _s: Settings, to: str, subj: str, body: str, **kw: Any
    ) -> tuple[bool, str, list[str]]:
        captured_aud.append({"to": to, "subj": subj, "kw": kw})
        return True, "brevo", []

    monkeypatch.setattr(audit_router, "deliver_workspace_email", fake_deliver_aud)

    out_aud = audit_router.email_audit_report(
        bid,
        aid,
        audit_router.AuditEmailRequest(recipient_email="gamehalludba@gmail.com"),
        req,  # type: ignore[arg-type]
        identity,  # type: ignore[arg-type]
        db,
    )
    assert out_aud["status"] == "sent"
    assert out_aud["pdf_attached"] is True
    assert captured_aud[0]["kw"]["attachments"][0][0] == "audit-report.pdf"


def test_document_chase_delivers_synchronously_across_email_whatsapp_and_slack(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bid, row_id, actor_id = uuid4(), uuid4(), uuid4()
    settings = _live_settings(async_outbox=True)

    def _make_db() -> MagicMock:
        db = MagicMock()
        db.execute.return_value.mappings.return_value.first.return_value = {
            "id": row_id,
            "description": "Office supplies charge",
        }
        db.execute.return_value.scalar_one.return_value = 0
        db.execute.return_value.scalar_one_or_none.return_value = "+923412685261"
        return db

    # 1. Email chase sends synchronously even with email_async_outbox=True
    monkeypatch.setattr(mail_mod, "is_email_suppressed", lambda *_a, **_k: False)
    monkeypatch.setattr(
        mail_mod,
        "deliver_workspace_email",
        lambda *_a, **_k: (True, "brevo", []),
    )
    res_email = chasing_mod.create_document_chase(
        _make_db(),
        settings,
        bid,
        recipient_email="gamehalludba@gmail.com",
        bank_transaction_id=row_id,
        channel="email",
        actor_id=actor_id,
    )
    assert res_email["status"] == "SENT"
    assert res_email["channel_used"] == "EMAIL"

    # 2. WhatsApp chase uses active workspace binding and sends via Cloud API
    from ledgerpilot.workspace import p3_automation as p3

    wa_calls: list[str] = []
    monkeypatch.setattr(p3, "_load_workspace_channel_config", lambda *_a, **_k: {})
    monkeypatch.setattr(
        p3,
        "_send_whatsapp_cloud_message",
        lambda _s, phone, body, **_k: (
            wa_calls.append(phone) or ("wamid.1", {"mode": "meta_cloud_text_live"})
        ),
    )
    res_wa = chasing_mod.create_document_chase(
        _make_db(),
        settings,
        bid,
        recipient_email="finance-team",
        bank_transaction_id=row_id,
        channel="whatsapp",
        actor_id=actor_id,
    )
    assert res_wa["status"] == "SENT"
    assert res_wa["channel_used"] == "WHATSAPP"
    assert wa_calls == ["+923412685261"]

    # 3. Slack chase sends via workspace webhook and rejects undelivered
    monkeypatch.setattr(
        p3,
        "_send_slack_reminder_message",
        lambda *_a, **_k: ("slack.1", {"mode": "slack_sandbox_fallback"}),
    )
    with pytest.raises(DomainError) as exc:
        chasing_mod.create_document_chase(
            _make_db(),
            settings,
            bid,
            recipient_email="#new-channel",
            bank_transaction_id=row_id,
            channel="slack",
            actor_id=actor_id,
        )
    assert exc.value.code == "ERR_REMINDER_NOT_DELIVERED"
