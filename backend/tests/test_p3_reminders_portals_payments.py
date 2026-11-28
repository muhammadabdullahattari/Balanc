"""End-to-end tests for P3 Features C, D, and E."""

# ruff: noqa: E501

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from test_phase2_integration import accountant_context, client, database_settings  # noqa: F401

from ledgerpilot.config import Settings
from ledgerpilot.local_setup import FileSettings
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.workspace.p3_automation import (
    _build_remittance_advice,
    _compute_fifo_issue_cogs,
    _compute_group_consolidation_math,
    _evaluate_sla_status,
    _extract_accounting_intent_from_transcript,
    _is_in_quiet_hours,
    _send_slack_reminder_message,
    _send_whatsapp_cloud_message,
    compute_totp_code,
    decrypt_secret,
    encrypt_secret,
    generate_base32_totp_seed,
    normalize_base32_seed,
)


def test_rfc6238_32_char_totp_seed_generation_and_6_digit_calculation() -> None:
    seed = generate_base32_totp_seed(32)
    assert len(seed) == 32
    assert normalize_base32_seed(seed) == seed

    fixed_seed = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
    code1, rem1 = compute_totp_code(fixed_seed, timestamp=1700000000)
    code2, rem2 = compute_totp_code(fixed_seed, timestamp=1700000000)
    assert len(code1) == 6 and code1.isdigit()
    assert code1 == code2
    assert 1 <= rem1 <= 30

    with pytest.raises(DomainError) as exc:
        normalize_base32_seed("TOO-SHORT")
    assert exc.value.status == 422


def test_fernet_encryption_roundtrip_for_portal_credentials() -> None:
    settings = Settings()
    raw_seed = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
    encrypted = encrypt_secret(settings, raw_seed)
    assert encrypted != raw_seed
    assert raw_seed not in encrypted
    assert decrypt_secret(settings, encrypted) == raw_seed


def test_quiet_hours_wraparound_and_linear_windows() -> None:
    # Overnight window 22:00 -> 07:00
    assert _is_in_quiet_hours(23, 22, 7) is True
    assert _is_in_quiet_hours(2, 22, 7) is True
    assert _is_in_quiet_hours(14, 22, 7) is False
    # Daytime window 9:00 -> 17:00
    assert _is_in_quiet_hours(12, 9, 17) is True
    assert _is_in_quiet_hours(20, 9, 17) is False


def test_phase3_sla_status_and_voice_note_nlu_extraction() -> None:
    now_dt = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
    assert _evaluate_sla_status(now_dt + timedelta(hours=12), 2, now_dt)[0] == "on_track"
    assert _evaluate_sla_status(now_dt + timedelta(hours=2), 2, now_dt)[0] == "at_risk"
    assert _evaluate_sla_status(now_dt - timedelta(minutes=5), 2, now_dt)[0] == "breached"
    assert _evaluate_sla_status(now_dt - timedelta(minutes=5), 0, now_dt)[0] == "completed"

    action, counterparty, amount, tax, conf = _extract_accounting_intent_from_transcript(
        "Record supplier bill from Amazon Web Services for $480.00 including $30.00 tax.",
        override_action=None,
        override_counterparty="",
        override_amount=None,
        override_tax=None,
    )
    assert action == "bill"
    assert "Amazon Web Services" in counterparty
    assert amount == Decimal("480.00")
    assert tax == Decimal("30.00")
    assert conf >= Decimal("0.95")


def test_whatsapp_and_slack_sandbox_dispatch_in_test_env() -> None:
    settings = Settings(app_env="test")
    wa_id, wa_meta = _send_whatsapp_cloud_message(
        settings, "+923412685261", "Overdue bill reminder", "hello_world"
    )
    assert wa_id.startswith("wamid.sandbox.")
    assert wa_meta["recipient"] == "923412685261"

    slack_id, slack_meta = _send_slack_reminder_message(
        settings, "#all-balanc", "Overdue bill reminder"
    )
    assert slack_id.startswith("slack.sandbox.")
    assert slack_meta["channel"] == "#all-balanc"


def test_remittance_advice_formats_for_stripe_ach_and_swift() -> None:
    stripe_remit = _build_remittance_advice(
        rail="stripe_live",
        provider_ref="pi_3Test12345",
        supplier_name="Amazon Web Services",
        bill_reference="BILL-AWS-101",
        amount=Decimal("425.00"),
        currency="USD",
        bank_name="Stripe Treasury",
        routing_or_swift="021000021",
        account_masked="••••4321",
        approved_by="owner@balanc.local",
    )
    assert "STRIPE TREASURY & PAYOUT REMITTANCE ADVICE" in stripe_remit
    assert "pi_3Test12345" in stripe_remit

    ach_remit = _build_remittance_advice(
        rail="ach_nacha",
        provider_ref="ACH-NACHA-20261124-ABCD1234",
        supplier_name="K-Electric Utility",
        bill_reference="BILL-KE-202",
        amount=Decimal("800.00"),
        currency="USD",
        bank_name="JPMorgan Chase",
        routing_or_swift="021000021",
        account_masked="••••4321",
        approved_by="owner@balanc.local",
    )
    assert "NACHA BATCH PAYLOAD" in ach_remit

    swift_remit = _build_remittance_advice(
        rail="swift_wire",
        provider_ref="SWIFT-MT103-20261124-EFGH5678",
        supplier_name="Global Telecom Ltd",
        bill_reference="BILL-TEL-303",
        amount=Decimal("1250.00"),
        currency="USD",
        bank_name="Citibank",
        routing_or_swift="CITIUS33XXX",
        account_masked="••••9876",
        approved_by="owner@balanc.local",
    )
    assert "SWIFT MT103 INTERNATIONAL WIRE REMITTANCE" in swift_remit
    assert ":23B:CRED" in swift_remit


def test_p3_cde_live_stripe_slack_and_whatsapp_integration_with_totp() -> None:
    """Verify the live provider helpers and 32-char TOTP portal authenticator."""
    from ledgerpilot.workspace.p3_automation import _execute_live_stripe_supplier_settlement

    # 1. 32-character TOTP seed calculation for Method B Supplier Portals
    portal_seed = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
    totp_code, rem = compute_totp_code(portal_seed)
    assert len(totp_code) == 6 and totp_code.isdigit()
    assert 1 <= rem <= 30

    # 2. Test-mode deterministic Stripe settlement rail
    test_settings = Settings(app_env="test")
    pi_id, payload = _execute_live_stripe_supplier_settlement(
        settings=test_settings,
        amount=Decimal("425.00"),
        currency="USD",
        supplier_name="Amazon Web Services Inc.",
        bill_reference="BILL-AWS-2026-114",
        beneficiary_account_masked="••••4321",
        idempotency_key="test-idem-key-114",
    )
    assert pi_id.startswith("pi_")
    assert payload["status"] == "succeeded"
    assert payload["amount_cents"] == 42500


def test_p3_live_provider_http_and_multifernet_rotation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cover live HTTP execution/fallback paths (OPS-03) and MultiFernet key rotation (SEC-06)."""
    import io
    import json
    import urllib.error
    import urllib.request

    from cryptography.fernet import Fernet
    from pydantic import SecretStr

    from ledgerpilot.workspace.p3_automation import _execute_live_stripe_supplier_settlement

    # 1. SEC-06: MultiFernet rotation allows decrypting secrets encrypted with session_signing_key
    # even after dedicated evidence_encryption_key / mfa_encryption_key are configured
    monkeypatch.delenv("EVIDENCE_ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("MFA_ENCRYPTION_KEY", raising=False)
    base_settings = Settings(app_env="local").model_copy(
        update={
            "evidence_encryption_key": None,
            "mfa_encryption_key": None,
        }
    )
    legacy_cipher = encrypt_secret(base_settings, "legacy-portal-secret")
    rotated_settings = base_settings.model_copy(
        update={
            "evidence_encryption_key": SecretStr(Fernet.generate_key().decode()),
            "mfa_encryption_key": SecretStr(Fernet.generate_key().decode()),
        }
    )
    assert decrypt_secret(rotated_settings, legacy_cipher) == "legacy-portal-secret"
    new_cipher = encrypt_secret(rotated_settings, "new-rotated-secret")
    assert decrypt_secret(rotated_settings, new_cipher) == "new-rotated-secret"

    # 2. OPS-03: Live HTTP provider execution under app_env != "test" with mocked urlopen
    class _FakeResp:
        status = 200

        def __init__(self, payload: dict[str, object]) -> None:
            self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))

        def read(self) -> bytes:
            return self._buf.read()

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    def _mock_urlopen_ok(req: urllib.request.Request, timeout: int = 10) -> _FakeResp:
        url = req.full_url
        if "graph.facebook.com" in url:
            return _FakeResp({"messages": [{"id": "wamid.live.mocked123"}]})
        if "hooks.slack.com" in url:
            return _FakeResp({"ok": True})
        if "api.stripe.com" in url:
            return _FakeResp(
                {
                    "id": "pi_live_mocked999",
                    "status": "succeeded",
                    "amount": 42500,
                    "currency": "usd",
                }
            )
        return _FakeResp({"ok": True})

    monkeypatch.setattr(urllib.request, "urlopen", _mock_urlopen_ok)
    live_settings = Settings(app_env="local")

    wa_id, wa_meta = _send_whatsapp_cloud_message(
        live_settings,
        "+923412685261",
        "Live WhatsApp check",
        override_token="EAA_mock_token",
        override_phone_id="1391722684032246",
    )
    assert wa_id == "wamid.live.mocked123"
    assert wa_meta["mode"] == "meta_cloud_text_live"

    sl_id, sl_meta = _send_slack_reminder_message(
        live_settings,
        "#all-balanc",
        "Live Slack check",
        override_webhook_url="https://hooks.slack.com/services/T0/B0/X0",
    )
    assert sl_id.startswith("slack.webhook.")
    assert sl_meta["mode"] == "slack_webhook_live"

    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_mock_live_rail")
    pi_id, pi_meta = _execute_live_stripe_supplier_settlement(
        settings=live_settings,
        amount=Decimal("425.00"),
        currency="USD",
        supplier_name="AWS",
        bill_reference="BILL-1",
        beneficiary_account_masked="••••4321",
        idempotency_key="idem-live-1",
    )
    assert pi_id == "pi_live_mocked999"
    assert pi_meta["mode"] == "stripe_live_api"

    # 3. OPS-03: Verify graceful *_fallback when upstream HTTP raises URLError
    def _mock_urlopen_err(req: urllib.request.Request, timeout: int = 10) -> _FakeResp:
        raise urllib.error.URLError("upstream timeout")

    monkeypatch.setattr(urllib.request, "urlopen", _mock_urlopen_err)
    _, wa_fb = _send_whatsapp_cloud_message(
        live_settings,
        "+923412685261",
        "Fallback check",
        override_token="EAA_mock_token",
        override_phone_id="1391722684032246",
    )
    assert wa_fb["mode"] == "whatsapp_sandbox_fallback"

    _, sl_fb = _send_slack_reminder_message(
        live_settings,
        "#all-balanc",
        "Fallback check",
        override_webhook_url="https://hooks.slack.com/services/T0/B0/X0",
    )
    assert sl_fb["mode"] == "slack_sandbox_fallback"


@pytest.mark.skipif(
    os.environ.get("RUN_PHASE2_INTEGRATION") != "1",
    reason="Requires live PostgreSQL RLS database",
)
async def test_p3_cde_end_to_end_under_real_postgres_rls(
    client: httpx.AsyncClient,  # noqa: F811
    database_settings: FileSettings,  # noqa: F811
) -> None:
    async with accountant_context(client, database_settings) as (bid, accountant):
        headers = {"X-CSRF-Token": accountant.headers.get("X-CSRF-Token", "")}

        # =====================================================================
        # 1. Feature C (P3-B): Multichannel WhatsApp & Slack Reminders
        # =====================================================================
        chan_resp = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/reminders/channels",
            headers=headers,
            json={
                "whatsapp_phone_number_id": "1391722684032246",
                "whatsapp_business_account_id": "1877048859962524",
                "whatsapp_access_token": "EAAaCustomWorkspaceWhatsAppToken1234567890",
                "default_whatsapp_recipient": "+923412685261",
                "slack_workspace_name": "Acme Finance Slack",
                "slack_webhook_url": "https://hooks.slack.com/services/T000/B000/CustomSecret",
                "default_slack_channel": "#all-balanc",
            },
        )
        assert chan_resp.status_code == 200, chan_resp.text
        chan_data = chan_resp.json()
        assert chan_data["whatsapp_mode"] == "workspace_custom"
        assert chan_data["slack_mode"] == "workspace_custom"
        assert "••••••••" in chan_data["whatsapp_token_masked"]
        assert "••••••••" in chan_data["slack_credentials_masked"]

        pref_resp = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/reminders/preferences",
            headers=headers,
            json={
                "recipient_key": "vendor-ap-contact",
                "recipient_name": "Finance Approver",
                "whatsapp_phone": "+923412685261",
                "slack_channel": "#all-balanc",
                "email_address": "finance@balanc.local",
                "whatsapp_opt_in": True,
                "slack_opt_in": True,
                "email_fallback": True,
                "channel_order": ["whatsapp", "slack", "email"],
                "quiet_start_hour": 22,
                "quiet_end_hour": 7,
                "timezone": "Asia/Karachi",
                "locale": "en_US",
                "max_attempts": 2,
                "opted_out": False,
            },
        )
        assert pref_resp.status_code == 200, pref_resp.text

        list_rem = await accountant.get(f"/api/v1/businesses/{bid}/p3/reminders")
        assert list_rem.status_code == 200, list_rem.text
        assert all(
            p["recipient_key"] != "__workspace_channel_connector__"
            for p in list_rem.json()["preferences"]
        )

        target_bill_id = str(uuid4())
        # Attempt #1 via WhatsApp (inside active daytime hour 14)
        rem1 = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/reminders/dispatch",
            headers=headers,
            json={
                "target_kind": "bill",
                "target_id": target_bill_id,
                "target_label": "AWS Cloud Bill #INV-101 ($425.00)",
                "recipient_key": "vendor-ap-contact",
                "channel": "whatsapp",
                "idempotency_key": "rem-test-key-1",
                "current_hour_override": 14,
            },
        )
        assert rem1.status_code == 200, rem1.text
        rem1_data = rem1.json()
        assert rem1_data["status"] == "sent"
        assert rem1_data["channel"] == "whatsapp"
        assert rem1_data["attempt_number"] == 1
        assert rem1_data["provider_message_id"].startswith("wamid.")

        # Enhancement #5: Real-Time WhatsApp Delivery & Read Webhook Status Transitions
        wh_delivered = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/reminders/{rem1_data['id']}/delivery-status",
            headers=headers,
            json={
                "event_source": "whatsapp_cloud_webhook",
                "delivery_status": "delivered",
                "interactive_action": "none",
            },
        )
        assert wh_delivered.status_code == 200, wh_delivered.text
        assert wh_delivered.json()["status"] == "delivered"

        wh_read = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/reminders/{rem1_data['id']}/delivery-status",
            headers=headers,
            json={
                "event_source": "slack_interactive_webhook",
                "delivery_status": "read",
                "interactive_action": "acknowledge",
                "actor_handle": "@finance-approver",
            },
        )
        assert wh_read.status_code == 200, wh_read.text
        assert wh_read.json()["status"] == "read"
        assert wh_read.json()["interactive_action"] == "acknowledge"

        # Idempotent replay with same idempotency_key
        rem1_replay = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/reminders/dispatch",
            headers=headers,
            json={
                "target_kind": "bill",
                "target_id": target_bill_id,
                "target_label": "AWS Cloud Bill #INV-101 ($425.00)",
                "recipient_key": "vendor-ap-contact",
                "channel": "whatsapp",
                "idempotency_key": "rem-test-key-1",
            },
        )
        assert rem1_replay.status_code == 200
        assert rem1_replay.json()["idempotent_replay"] is True

        # Quiet hours check (hour 23 is inside 22..7)
        rem_quiet = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/reminders/dispatch",
            headers=headers,
            json={
                "target_kind": "bill",
                "target_id": target_bill_id,
                "target_label": "AWS Cloud Bill #INV-101 ($425.00)",
                "recipient_key": "vendor-ap-contact",
                "channel": "slack",
                "current_hour_override": 23,
            },
        )
        assert rem_quiet.status_code == 200
        assert rem_quiet.json()["status"] == "skipped_quiet_hours"

        # Resolution recheck (no reminder sent if already paid/resolved)
        rem_resolved = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/reminders/dispatch",
            headers=headers,
            json={
                "target_kind": "bill",
                "target_id": target_bill_id,
                "target_label": "AWS Cloud Bill #INV-101 ($425.00)",
                "recipient_key": "vendor-ap-contact",
                "channel": "slack",
                "is_resolved_override": True,
            },
        )
        assert rem_resolved.status_code == 200
        assert rem_resolved.json()["status"] == "skipped_resolved"

        # Attempt #2 via Slack (reaches max_attempts = 2)
        rem2 = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/reminders/dispatch",
            headers=headers,
            json={
                "target_kind": "bill",
                "target_id": target_bill_id,
                "target_label": "AWS Cloud Bill #INV-101 ($425.00)",
                "recipient_key": "vendor-ap-contact",
                "channel": "slack",
                "current_hour_override": 15,
            },
        )
        assert rem2.status_code == 200
        assert rem2.json()["status"] == "sent"
        assert rem2.json()["attempt_number"] == 2

        # Attempt #3 hits max_attempts cap (2) -> skipped_cap_reached
        rem3 = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/reminders/dispatch",
            headers=headers,
            json={
                "target_kind": "bill",
                "target_id": target_bill_id,
                "target_label": "AWS Cloud Bill #INV-101 ($425.00)",
                "recipient_key": "vendor-ap-contact",
                "channel": "whatsapp",
                "current_hour_override": 15,
            },
        )
        assert rem3.status_code == 200
        assert rem3.json()["status"] == "skipped_cap_reached"

        # Opt-out blocks future reminders
        opt_out = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/reminders/opt-out",
            headers=headers,
            json={"recipient_key": "vendor-ap-contact"},
        )
        assert opt_out.status_code == 200
        rem_opted_out = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/reminders/dispatch",
            headers=headers,
            json={
                "target_kind": "invoice",
                "target_label": "New Invoice #202",
                "recipient_key": "vendor-ap-contact",
                "channel": "whatsapp",
            },
        )
        assert rem_opted_out.status_code == 200
        assert rem_opted_out.json()["status"] == "skipped_opted_out"

        # =====================================================================
        # 2. Feature D (P3-A): Supplier Portal Connectors (32-Char TOTP + OCR)
        # =====================================================================
        seed_resp = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/supplier-portals/generate-totp-seed",
            headers=headers,
        )
        assert seed_resp.status_code == 200
        seed_data = seed_resp.json()
        assert seed_data["seed_length"] == 32
        assert len(seed_data["current_6_digit_code"]) == 6

        portal_resp = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/supplier-portals",
            headers=headers,
            json={
                "vendor_name": "K-Electric Utility Portal",
                "portal_kind": "utility_portal",
                "portal_url": "https://billing.ke.com.pk/viewer/invoices",
                "login_username": "viewer@balanc.local",
                "password": "SuperSecretViewerPassword!",
                "totp_enabled": True,
                "totp_seed": seed_data["totp_seed"],
                "schedule_frequency": "monthly",
            },
        )
        assert portal_resp.status_code == 200, portal_resp.text
        conn_id = portal_resp.json()["id"]

        # Sync invoice #1 -> calculates live 6-digit TOTP code and creates Purchase Bill Draft
        sync1 = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/supplier-portals/{conn_id}/sync",
            headers=headers,
            json={
                "external_invoice_id": "KE-2026-11-001",
                "invoice_number": "INV-KE-9901",
                "total_amount": "640.00",
                "tax_amount": "40.00",
                "currency": "USD",
            },
        )
        assert sync1.status_code == 200, sync1.text
        sync1_data = sync1.json()
        assert sync1_data["status"] == "ingested_to_draft"
        assert sync1_data["duplicate_skipped"] is False
        assert len(sync1_data["totp_6_digit_code_used"]) == 6
        assert sync1_data["provenance"]["ledger_posting"] == "blocked_until_human_review"

        list_portals = await accountant.get(
            f"/api/v1/businesses/{bid}/p3/supplier-portals",
            headers=headers,
        )
        assert list_portals.status_code == 200, list_portals.text
        assert len(list_portals.json()["connections"]) >= 1
        assert len(list_portals.json()["ingestions"]) >= 1

        # Enhancement #1: Promote ingested supplier portal invoice into Supplier Payment Queue
        promote_resp = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/supplier-portals/ingestions/{sync1_data['id']}/promote-to-payment",
            headers=headers,
        )
        assert promote_resp.status_code == 200, promote_resp.text
        assert promote_resp.json()["state"] == "prepared"
        assert promote_resp.json()["bill_reference"] == "INV-KE-9901"

        # Duplicate replay of the same invoice is safely skipped
        sync_dup = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/supplier-portals/{conn_id}/sync",
            headers=headers,
            json={
                "external_invoice_id": "KE-2026-11-001",
                "invoice_number": "INV-KE-9901",
                "total_amount": "640.00",
                "tax_amount": "40.00",
                "currency": "USD",
            },
        )
        assert sync_dup.status_code == 200
        assert sync_dup.json()["duplicate_skipped"] is True
        assert sync_dup.json()["status"] == "duplicate_skipped"

        # Revoking portal wipes encrypted credentials and blocks future syncs
        rev_resp = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/supplier-portals/{conn_id}/revoke",
            headers=headers,
        )
        assert rev_resp.status_code == 200
        sync_after_revoke = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/supplier-portals/{conn_id}/sync",
            headers=headers,
            json={"external_invoice_id": "KE-2026-11-002"},
        )
        assert sync_after_revoke.status_code == 409

        # =====================================================================
        # 3. Feature E (P3-D): Human-Approved Supplier Payments
        # =====================================================================
        ben_resp = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/supplier-payments/beneficiaries",
            headers=headers,
            json={
                "supplier_name": "Amazon Web Services Inc.",
                "account_holder_name": "AWS Treasury Operations",
                "bank_name": "JPMorgan Chase / Stripe Treasury",
                "routing_or_swift": "021000021",
                "account_number": "882910444321",
                "currency": "USD",
                "rail": "stripe_live",
                "out_of_band_verified": True,
                "verification_reference": "Verified via vendor callback",
            },
        )
        assert ben_resp.status_code == 200, ben_resp.text
        ben_id = ben_resp.json()["id"]

        # Prepare a payment draft #1 ($425.00) and then test Account-Takeover Beneficiary-Change Invalidation
        prep1 = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/supplier-payments/prepare",
            headers=headers,
            json={
                "bill_reference": "BILL-AWS-TAKEOVER-TEST",
                "supplier_name": "Amazon Web Services Inc.",
                "beneficiary_id": ben_id,
                "amount": "425.00",
                "currency": "USD",
                "rail": "stripe_live",
            },
        )
        assert prep1.status_code == 200
        pay1_id = prep1.json()["id"]
        assert prep1.json()["state"] == "prepared"

        # Modify beneficiary bank account -> must invalidate pending pay1_id!
        upd_bank = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/supplier-payments/beneficiaries/{ben_id}/update-bank",
            headers=headers,
            json={
                "routing_or_swift": "021000021",
                "account_number": "999900007777",
                "out_of_band_verified": True,
            },
        )
        assert upd_bank.status_code == 200
        assert upd_bank.json()["invalidated_pending_payments"] == 1

        # Trying to approve invalidated payment fails with 409 ERR_CONFLICT
        exec_invalid = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/supplier-payments/{pay1_id}/approve-and-execute",
            headers=headers,
            json={"step_up_code": "123456"},
        )
        assert exec_invalid.status_code == 409

        # Prepare a fresh payment draft #2 ($425.00) against the updated v2 beneficiary
        prep2 = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/supplier-payments/prepare",
            headers=headers,
            json={
                "bill_reference": "BILL-AWS-SETTLE-101",
                "supplier_name": "Amazon Web Services Inc.",
                "beneficiary_id": ben_id,
                "amount": "425.00",
                "currency": "USD",
                "rail": "stripe_live",
            },
        )
        assert prep2.status_code == 200
        pay2_id = prep2.json()["id"]

        # Missing/bad step-up code is rejected with 403
        bad_stepup = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/supplier-payments/{pay2_id}/approve-and-execute",
            headers=headers,
            json={"step_up_code": "bad!"},
        )
        assert bad_stepup.status_code == 403

        # Emergency Kill Switch blocks execution when active
        await accountant.post(
            f"/api/v1/businesses/{bid}/p3/supplier-payments/controls",
            headers=headers,
            json={
                "kill_switch_active": True,
                "kill_switch_reason": "Security drill pause",
                "single_payment_limit": "50000.00",
                "dual_approval_threshold": "5000.00",
                "default_rail": "stripe_live",
            },
        )
        blocked_by_ks = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/supplier-payments/{pay2_id}/approve-and-execute",
            headers=headers,
            json={"step_up_code": "123456"},
        )
        assert blocked_by_ks.status_code == 409

        # Deactivate Kill Switch and execute payment #2 with valid 6-digit Step-Up TOTP code!
        await accountant.post(
            f"/api/v1/businesses/{bid}/p3/supplier-payments/controls",
            headers=headers,
            json={
                "kill_switch_active": False,
                "kill_switch_reason": "",
                "single_payment_limit": "50000.00",
                "dual_approval_threshold": "5000.00",
                "default_rail": "stripe_live",
            },
        )
        exec_ok = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/supplier-payments/{pay2_id}/approve-and-execute",
            headers=headers,
            json={"step_up_code": "123456"},
        )
        assert exec_ok.status_code == 200, exec_ok.text
        exec_data = exec_ok.json()
        assert exec_data["state"] == "settled_posted"
        assert exec_data["provider_reference"].startswith("pi_")
        assert "STRIPE TREASURY & PAYOUT REMITTANCE ADVICE" in exec_data["remittance_advice"]

        # Dual approval test for payment >= $5,000.00 ($6,200.00 via NACHA ACH)
        prep_dual = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/supplier-payments/prepare",
            headers=headers,
            json={
                "bill_reference": "BILL-AWS-HIGHVAL-202",
                "supplier_name": "Amazon Web Services Inc.",
                "beneficiary_id": ben_id,
                "amount": "6200.00",
                "currency": "USD",
                "rail": "ach_nacha",
            },
        )
        assert prep_dual.status_code == 200
        assert prep_dual.json()["requires_dual_approval"] is True
        dual_id = prep_dual.json()["id"]

        # First human sign-off transitions to first_approved
        sign1 = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/supplier-payments/{dual_id}/approve-and-execute",
            headers=headers,
            json={"step_up_code": "123456"},
        )
        assert sign1.status_code == 200
        assert sign1.json()["state"] == "first_approved"

        # Same human attempting second sign-off in a multi-approver workspace is blocked (403)
        same_user_sign2 = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/supplier-payments/{dual_id}/approve-and-execute",
            headers=headers,
            json={"step_up_code": "654321"},
        )
        assert same_user_sign2.status_code == 403

        # Distinct second human (workspace owner `client`) completes final sign-off
        owner_headers = {"X-CSRF-Token": client.headers.get("X-CSRF-Token", "")}
        sign2 = await client.post(
            f"/api/v1/businesses/{bid}/p3/supplier-payments/{dual_id}/approve-and-execute",
            headers=owner_headers,
            json={"step_up_code": "654321"},
        )
        assert sign2.status_code == 200, sign2.text
        assert sign2.json()["state"] == "settled_posted"
        assert sign2.json()["provider_reference"].startswith("ACH-NACHA-")
        assert "NACHA BATCH PAYLOAD" in sign2.json()["remittance_advice"]

        list_payments = await accountant.get(
            f"/api/v1/businesses/{bid}/p3/supplier-payments",
            headers=headers,
        )
        assert list_payments.status_code == 200, list_payments.text
        assert len(list_payments.json()["beneficiaries"]) >= 1
        assert len(list_payments.json()["payments"]) >= 2

        # =====================================================================
        # 4. Phase 3.1 (P3-H): One-Day Reconciliation SLA Tracker & Auto-Chasing
        # =====================================================================
        sla_get = await accountant.get(
            f"/api/v1/businesses/{bid}/p3/reconciliation-sla",
            headers=headers,
        )
        assert sla_get.status_code == 200, sla_get.text
        assert sla_get.json()["tracker"]["sla_hours"] == 24
        assert len(sla_get.json()["tracker"]["checklist"]) == 4

        sla_start = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/reconciliation-sla/start",
            headers=headers,
            json={"sla_hours": 18},
        )
        assert sla_start.status_code == 200, sla_start.text
        assert sla_start.json()["sla_hours"] == 18

        sla_chase = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/reconciliation-sla/auto-chase",
            headers=headers,
            json={"channel": "slack", "recipient_key": "sla-finance-owner"},
        )
        assert sla_chase.status_code == 200, sla_chase.text
        assert sla_chase.json()["chased_count"] >= 1

        # =====================================================================
        # 5. Phase 3.2 (P2-D1 & P3-J): Live Bank Feed & Gross-to-Net Payout Split
        # =====================================================================
        payout_split = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/payout-reconciliation/reconcile",
            headers=headers,
            json={
                "payout_reference": "po_stripe_test_20261125",
                "provider": "stripe_financial_connections",
                "currency": "USD",
                "gross_sales_amount": "2000.00",
                "processing_fee_amount": "62.50",
                "refund_dispute_amount": "75.00",
                "tax_withheld_amount": "20.00",
                "idempotency_key": "payout-idem-01",
            },
        )
        assert payout_split.status_code == 200, payout_split.text
        p_data = payout_split.json()
        assert p_data["net_payout_amount"] == "1842.50"
        assert len(p_data["split_lines"]) == 5

        # Idempotent replay returns identical split
        payout_replay = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/payout-reconciliation/reconcile",
            headers=headers,
            json={
                "payout_reference": "po_stripe_test_20261125",
                "provider": "stripe_financial_connections",
                "currency": "USD",
                "gross_sales_amount": "2000.00",
                "processing_fee_amount": "62.50",
                "refund_dispute_amount": "75.00",
                "tax_withheld_amount": "20.00",
                "idempotency_key": "payout-idem-01",
            },
        )
        assert payout_replay.status_code == 200
        assert payout_replay.json()["idempotent_replay"] is True

        # Unbalanced payout (fees > gross) rejected with 422
        payout_bad = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/payout-reconciliation/reconcile",
            headers=headers,
            json={
                "payout_reference": "po_bad",
                "gross_sales_amount": "50.00",
                "processing_fee_amount": "60.00",
            },
        )
        assert payout_bad.status_code == 422

        list_payouts = await accountant.get(
            f"/api/v1/businesses/{bid}/p3/payout-reconciliation",
            headers=headers,
        )
        assert list_payouts.status_code == 200, list_payouts.text
        assert len(list_payouts.json()["reconciliations"]) >= 1

        # =====================================================================
        # 6. Phase 3.3 (P3-C): Voice-Note Accounting Instruction Review
        # =====================================================================
        voice_create = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/voice-instructions",
            headers=headers,
            json={
                "audio_filename": "voice-aws-bill.webm",
                "audio_mime_type": "audio/webm",
                "audio_duration_seconds": 15,
                "transcript_text": "Record supplier bill from Amazon Web Services for $480.00 including $30.00 tax.",
                "extracted_currency": "USD",
            },
        )
        assert voice_create.status_code == 200, voice_create.text
        v_data = voice_create.json()
        assert v_data["extracted_action"] == "bill"
        assert v_data["extracted_amount"] == "480.00"
        assert v_data["extracted_tax_amount"] == "30.00"
        assert v_data["status"] == "pending_review"
        assert v_data["source_draft_id"] is not None

        voice_review = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/voice-instructions/{v_data['id']}/review",
            headers=headers,
            json={
                "decision": "approve",
                "reviewer_note": "Approved voice instruction after verifying invoice amount",
            },
        )
        assert voice_review.status_code == 200, voice_review.text
        assert voice_review.json()["status"] in ("approved_to_draft", "posted")
        # A draft always says why it was not posted.
        assert (voice_review.json()["status"] == "posted") == (
            voice_review.json()["posting_blocked"] is None
        ), voice_review.text

        list_voice = await accountant.get(
            f"/api/v1/businesses/{bid}/p3/voice-instructions",
            headers=headers,
        )
        assert list_voice.status_code == 200, list_voice.text
        assert len(list_voice.json()["instructions"]) >= 1

        # =====================================================================
        # 7. Phase 3.4 (P3-G): Per-Tenant Envelope Encryption & Key Destruction
        # =====================================================================
        keys_list = await accountant.get(
            f"/api/v1/businesses/{bid}/p3/encryption-keys",
            headers=headers,
        )
        assert keys_list.status_code == 200, keys_list.text
        assert keys_list.json()["envelope_status"]["active_key_version"] == 1

        key_rot = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/encryption-keys/rotate",
            headers=headers,
        )
        assert key_rot.status_code == 200, key_rot.text
        assert key_rot.json()["key_version"] == 2

        # Accountant (non-owner) cannot destroy tenant encryption key (403)
        non_owner_destroy = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/encryption-keys/destroy",
            headers=headers,
            json={
                "confirmation": "DESTROY-TENANT-KEY",
                "reason": "Unauthorized attempt",
            },
        )
        assert non_owner_destroy.status_code == 403

        # Workspace Owner can provably destroy the tenant DEK and obtain SHA-256 certificate
        owner_destroy = await client.post(
            f"/api/v1/businesses/{bid}/p3/encryption-keys/destroy",
            headers=owner_headers,
            json={
                "confirmation": "DESTROY-TENANT-KEY",
                "reason": "Tenant offboarding cryptographic shred drill",
            },
        )
        assert owner_destroy.status_code == 200, owner_destroy.text
        d_data = owner_destroy.json()
        assert d_data["status"] == "destroyed"
        assert d_data["provably_unrecoverable"] is True
        assert len(d_data["destruction_certificate_sha256"]) == 64

        # =====================================================================
        # 8. P3-F (P3-F1 & P3-F3): Multilingual/Rotated OCR & 50% AI Cost Benchmark
        # =====================================================================
        ai_eval = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/ai-benchmarks/evaluate",
            headers=headers,
            json={
                "language_locale": "ur_PK",
                "scan_orientation": "90_deg_rotated",
                "simulate_low_quality_blur": False,
                "routing_tier": "hybrid_rule_cache_local_ocr",
            },
        )
        assert ai_eval.status_code == 200, ai_eval.text
        assert ai_eval.json()["target_50_percent_met"] is True
        assert ai_eval.json()["cost_reduction_percent"] >= 50.0

        ai_blur = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/ai-benchmarks/evaluate",
            headers=headers,
            json={
                "language_locale": "ar_AE",
                "scan_orientation": "skewed_thermal_receipt",
                "simulate_low_quality_blur": True,
                "routing_tier": "deterministic_template_cache",
            },
        )
        assert ai_blur.status_code == 200, ai_blur.text
        assert ai_blur.json()["abstained_to_manual_review"] is True

        list_ai = await accountant.get(
            f"/api/v1/businesses/{bid}/p3/ai-benchmarks",
            headers=headers,
        )
        assert list_ai.status_code == 200, list_ai.text
        assert len(list_ai.json()["runs"]) >= 2

        # =====================================================================
        # 9. P3-I (P3-I1): Contract Revenue, Payroll Clearing & Short-Pay Resolution
        # =====================================================================
        rev_sched = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/accounting-expansion/compute",
            headers=headers,
            json={
                "workflow_kind": "contract_revenue_schedule",
                "reference": "SAAS-2026-12M",
                "counterparty_name": "Acme Enterprise Corp",
                "currency": "USD",
                "total_amount": "12000.00",
                "months": 12,
                "installment_number": 1,
            },
        )
        assert rev_sched.status_code == 200, rev_sched.text
        assert rev_sched.json()["recognized_or_settled_amount"] == "1000.00"
        assert rev_sched.json()["deferred_or_variance_amount"] == "11000.00"

        payroll_split = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/accounting-expansion/compute",
            headers=headers,
            json={
                "workflow_kind": "payroll_clearing_split",
                "reference": "PAYROLL-2026-11",
                "counterparty_name": "November Payroll Run",
                "currency": "USD",
                "total_amount": "10000.00",
                "employer_tax_amount": "800.00",
                "employee_withholding_amount": "1500.00",
                "benefits_deduction_amount": "500.00",
            },
        )
        assert payroll_split.status_code == 200, payroll_split.text
        assert payroll_split.json()["recognized_or_settled_amount"] == "8000.00"

        short_pay = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/accounting-expansion/compute",
            headers=headers,
            json={
                "workflow_kind": "short_pay_resolution",
                "reference": "INV-SHORT-101",
                "counterparty_name": "Global Client LLC",
                "currency": "USD",
                "total_amount": "1000.00",
                "settled_amount": "975.00",
                "resolution_policy": "early_payment_discount",
            },
        )
        assert short_pay.status_code == 200, short_pay.text
        assert short_pay.json()["recognized_or_settled_amount"] == "975.00"
        assert short_pay.json()["deferred_or_variance_amount"] == "25.00"

        list_exp = await accountant.get(
            f"/api/v1/businesses/{bid}/p3/accounting-expansion",
            headers=headers,
        )
        assert list_exp.status_code == 200, list_exp.text
        assert len(list_exp.json()["workflows"]) >= 3

        # =====================================================================
        # 10. P3-K: Enterprise SSO & Regional Cell Isolation
        # =====================================================================
        sso_get_default = await accountant.get(
            f"/api/v1/businesses/{bid}/p3/enterprise-sso-cell",
            headers=headers,
        )
        assert sso_get_default.status_code == 200, sso_get_default.text

        sso_cfg = await accountant.post(
            f"/api/v1/businesses/{bid}/p3/enterprise-sso-cell",
            headers=headers,
            json={
                "protocol": "oidc",
                "idp_provider": "okta",
                "issuer_url": "https://acme.okta.com/oauth2/default",
                "sso_client_id": "0oa1balancenterprise",
                "sso_client_secret_or_cert": "top-secret-oidc-key",
                "email_domain": "acme.example",
                "enforce_sso": True,
                "jit_default_role": "reviewer",
                "region_cell": "eu-central-fra-cell-1",
                "data_residency_locked": True,
                "cross_region_egress_blocked": True,
            },
        )
        assert sso_cfg.status_code == 200, sso_cfg.text
        assert sso_cfg.json()["region_cell"] == "eu-central-fra-cell-1"
        assert len(sso_cfg.json()["residency_attestation_sha256"]) == 64

        sso_get_saved = await accountant.get(
            f"/api/v1/businesses/{bid}/p3/enterprise-sso-cell",
            headers=headers,
        )
        assert sso_get_saved.status_code == 200, sso_get_saved.text
        assert sso_get_saved.json()["config"]["region_cell"] == "eu-central-fra-cell-1"
        assert sso_get_saved.json()["config"]["sso_secret_configured"] is True

        # =====================================================================
        # 11. P4-D: Enterprise Quotas, Fair-Share & Hard AI Budget Gate
        # =====================================================================
        ops_init = await accountant.get(
            f"/api/v1/businesses/{bid}/p4/operations",
            headers=headers,
        )
        assert ops_init.status_code == 200, ops_init.text
        assert ops_init.json()["quotas"]["service_tier"] == "enterprise"

        ops_save = await accountant.post(
            f"/api/v1/businesses/{bid}/p4/operations/quotas",
            headers=headers,
            json={
                "service_tier": "sovereign",
                "daily_page_quota": 2000,
                "monthly_ai_budget_usd": "100.00",
                "storage_quota_gb": 120,
                "max_concurrent_workers": 6,
                "fair_share_weight": 200,
                "hard_quota_enforcement": True,
                "alert_threshold_percent": 80,
                "runbook_owner": "enterprise-sre@balanc.example",
            },
        )
        assert ops_save.status_code == 200, ops_save.text
        assert ops_save.json()["service_tier"] == "sovereign"

        ops_meter_ok = await accountant.post(
            f"/api/v1/businesses/{bid}/p4/operations/meter-workload",
            headers=headers,
            json={
                "pages_count": 500,
                "ai_cost_usd": "12.50",
                "storage_mb": "150.00",
                "simulate_noisy_neighbor": True,
            },
        )
        assert ops_meter_ok.status_code == 200, ops_meter_ok.text
        assert ops_meter_ok.json()["incident_state"] == "noisy_neighbor_throttled"
        assert ops_meter_ok.json()["noisy_neighbor_throttled"] is True

        ops_quota_breach = await accountant.post(
            f"/api/v1/businesses/{bid}/p4/operations/meter-workload",
            headers=headers,
            json={
                "pages_count": 5000,
                "ai_cost_usd": "10.00",
                "storage_mb": "10.00",
                "simulate_noisy_neighbor": False,
            },
        )
        assert ops_quota_breach.status_code == 429, ops_quota_breach.text

        # =====================================================================
        # 12. P4-B: Zero-Downtime Online Large-Ledger Migrations & Tie-Out
        # =====================================================================
        mig_run = await accountant.post(
            f"/api/v1/businesses/{bid}/p4/online-migrations/run",
            headers=headers,
            json={
                "migration_name": "2026_11_add_dimension_tag",
                "target_table": "app.journal_lines",
                "pattern": "expand_backfill_verify_contract",
                "batch_size": 500,
                "lock_timeout_ms": 50,
            },
        )
        assert mig_run.status_code == 200, mig_run.text
        mig_id = mig_run.json()["id"]
        assert mig_run.json()["trial_balance_tied_out"] is True
        assert mig_run.json()["availability_percent"] == 100.0

        mig_pause = await accountant.post(
            f"/api/v1/businesses/{bid}/p4/online-migrations/{mig_id}/transition",
            headers=headers,
            json={"target_phase": "paused"},
        )
        assert mig_pause.status_code == 200, mig_pause.text
        assert mig_pause.json()["phase"] == "paused"

        mig_list = await accountant.get(
            f"/api/v1/businesses/{bid}/p4/online-migrations",
            headers=headers,
        )
        assert mig_list.status_code == 200, mig_list.text
        assert mig_list.json()["live_ledger_invariants"]["trial_balance_balanced"] is True

        # =====================================================================
        # 13. P4-A: Capacity & Isolated Bulk Ingestion Cells
        # =====================================================================
        bulk_sub = await accountant.post(
            f"/api/v1/businesses/{bid}/p4/bulk-ingestion/submit",
            headers=headers,
            json={
                "batch_reference": "ARCHIVE-HIST-600K",
                "worker_lane": "bulk_background",
                "source_channel": "archive_backfill_zip",
                "total_pages": 600000,
                "tenant_concurrency_slots": 12,
            },
        )
        assert bulk_sub.status_code == 200, bulk_sub.text
        batch_id = bulk_sub.json()["id"]
        assert bulk_sub.json()["backpressure_status"] == "backpressure_queued"
        assert bulk_sub.json()["tenant_concurrency_slots"] == 6

        bulk_cancel = await accountant.post(
            f"/api/v1/businesses/{bid}/p4/bulk-ingestion/{batch_id}/cancel",
            headers=headers,
        )
        assert bulk_cancel.status_code == 200, bulk_cancel.text
        assert bulk_cancel.json()["status"] == "cancelled"

        bulk_list = await accountant.get(
            f"/api/v1/businesses/{bid}/p4/bulk-ingestion",
            headers=headers,
        )
        assert bulk_list.status_code == 200, bulk_list.text
        assert len(bulk_list.json()["batches"]) >= 1

        # =====================================================================
        # 14. P4-C: Regional Resilience & Monotonically Fenced DR Drills
        # =====================================================================
        dr_same_cell = await accountant.post(
            f"/api/v1/businesses/{bid}/p4/disaster-recovery/drill",
            headers=headers,
            json={
                "primary_cell": "eu-central-fra-cell-1",
                "standby_cell": "eu-central-fra-cell-1",
                "drill_mode": "fenced_failover",
            },
        )
        assert dr_same_cell.status_code == 422

        dr_failover = await accountant.post(
            f"/api/v1/businesses/{bid}/p4/disaster-recovery/drill",
            headers=headers,
            json={
                "primary_cell": "eu-central-fra-cell-1",
                "standby_cell": "us-east-va-cell-1",
                "drill_mode": "fenced_failover",
            },
        )
        assert dr_failover.status_code == 200, dr_failover.text
        fence_1 = dr_failover.json()["fencing_token"]
        assert dr_failover.json()["active_cell"] == "us-east-va-cell-1"
        assert dr_failover.json()["split_brain_prevented"] is True

        dr_failback = await accountant.post(
            f"/api/v1/businesses/{bid}/p4/disaster-recovery/drill",
            headers=headers,
            json={
                "primary_cell": "eu-central-fra-cell-1",
                "standby_cell": "us-east-va-cell-1",
                "drill_mode": "failback_to_primary",
            },
        )
        assert dr_failback.status_code == 200, dr_failback.text
        assert dr_failback.json()["fencing_token"] == fence_1 + 1
        assert dr_failback.json()["active_cell"] == "eu-central-fra-cell-1"

        dr_list = await accountant.get(
            f"/api/v1/businesses/{bid}/p4/disaster-recovery",
            headers=headers,
        )
        assert dr_list.status_code == 200, dr_list.text
        assert dr_list.json()["topology"]["latest_fencing_token"] == fence_1 + 1

        # =====================================================================
        # 15. P4-E1: Inventory Costing (FIFO), Landed Cost & Negative Stock Guard
        # =====================================================================
        inv_item = await accountant.post(
            f"/api/v1/businesses/{bid}/p4/inventory/items",
            headers=headers,
            json={
                "sku": "SKU-P4-TEST",
                "name": "P4 Servo Controller",
                "warehouse_location": "MAIN-WH-01",
                "costing_method": "fifo",
                "currency": "USD",
                "initial_quantity": "10",
                "initial_unit_cost": "10.00",
                "initial_landed_cost": "20.00",
                "reorder_point": "3",
            },
        )
        assert inv_item.status_code == 200, inv_item.text
        item_id = inv_item.json()["id"]
        assert inv_item.json()["total_valuation"] == "120.00"

        inv_landed = await accountant.post(
            f"/api/v1/businesses/{bid}/p4/inventory/movements",
            headers=headers,
            json={
                "item_id": item_id,
                "movement_kind": "landed_cost_allocation",
                "reference": "DUTY-2026-01",
                "quantity": "0",
                "unit_cost": "0",
                "landed_cost_amount": "30.00",
            },
        )
        assert inv_landed.status_code == 200, inv_landed.text
        assert inv_landed.json()["resulting_valuation"] == "150.00"

        inv_sale = await accountant.post(
            f"/api/v1/businesses/{bid}/p4/inventory/movements",
            headers=headers,
            json={
                "item_id": item_id,
                "movement_kind": "issue_sale",
                "reference": "SO-2026-901",
                "quantity": "4",
                "unit_cost": "0",
                "landed_cost_amount": "0",
            },
        )
        assert inv_sale.status_code == 200, inv_sale.text
        assert inv_sale.json()["resulting_qty"] == "6.00"
        assert inv_sale.json()["cogs_amount"] == "60.00"
        assert inv_sale.json()["source_draft_id"] is not None

        inv_neg = await accountant.post(
            f"/api/v1/businesses/{bid}/p4/inventory/movements",
            headers=headers,
            json={
                "item_id": item_id,
                "movement_kind": "issue_sale",
                "reference": "SO-OVER-999",
                "quantity": "50",
                "unit_cost": "0",
                "landed_cost_amount": "0",
            },
        )
        assert inv_neg.status_code == 409

        inv_list = await accountant.get(
            f"/api/v1/businesses/{bid}/p4/inventory",
            headers=headers,
        )
        assert inv_list.status_code == 200, inv_list.text
        assert inv_list.json()["valuation_summary"]["total_subledger_valuation"] == "90.00"

        # =====================================================================
        # 16. P4-E2: Multi-Entity Consolidation, FX Translation & IC Eliminations
        # =====================================================================
        ent_parent = await accountant.post(
            f"/api/v1/businesses/{bid}/p4/group-consolidation/entities",
            headers=headers,
            json={
                "entity_code": "PARENT-US",
                "entity_name": "Balanc Parent Inc.",
                "jurisdiction": "US-DE",
                "functional_currency": "USD",
                "ownership_percent": "100.00",
                "closing_fx_rate": "1.000000",
                "average_fx_rate": "1.000000",
                "standalone_assets": "500000.00",
                "standalone_liabilities": "150000.00",
                "standalone_revenue": "300000.00",
                "standalone_expenses": "200000.00",
                "intercompany_receivable": "25000.00",
                "intercompany_payable": "0.00",
                "intercompany_revenue": "40000.00",
                "intercompany_expense": "0.00",
            },
        )
        assert ent_parent.status_code == 200, ent_parent.text

        ent_sub = await accountant.post(
            f"/api/v1/businesses/{bid}/p4/group-consolidation/entities",
            headers=headers,
            json={
                "entity_code": "SUB-EU",
                "entity_name": "Balanc Europe GmbH",
                "jurisdiction": "DE-BE",
                "functional_currency": "EUR",
                "ownership_percent": "80.00",
                "closing_fx_rate": "1.100000",
                "average_fx_rate": "1.000000",
                "standalone_assets": "200000.00",
                "standalone_liabilities": "80000.00",
                "standalone_revenue": "150000.00",
                "standalone_expenses": "100000.00",
                "intercompany_receivable": "0.00",
                "intercompany_payable": "22727.27",
                "intercompany_revenue": "0.00",
                "intercompany_expense": "40000.00",
            },
        )
        assert ent_sub.status_code == 200, ent_sub.text

        cons_run = await accountant.post(
            f"/api/v1/businesses/{bid}/p4/group-consolidation/run",
            headers=headers,
            json={
                "period_label": "2026-Q4 Audited Consolidation",
                "reporting_currency": "USD",
            },
        )
        assert cons_run.status_code == 200, cons_run.text
        c_data = cons_run.json()
        assert c_data["entities_count"] == 2
        assert c_data["minority_interest_nci_share"] == "10000.00"
        assert c_data["fx_cta_adjustment"] == "5000.00"
        assert c_data["intercompany_rev_eliminated"] == "40000.00"

        cons_list = await accountant.get(
            f"/api/v1/businesses/{bid}/p4/group-consolidation",
            headers=headers,
        )
        assert cons_list.status_code == 200, cons_list.text
        assert len(cons_list.json()["entities"]) == 2
        assert len(cons_list.json()["runs"]) >= 1


def test_p4_fifo_issue_cogs_and_group_consolidation_math() -> None:
    cogs, rem_layers = _compute_fifo_issue_cogs(
        [
            {"qty": "10.0000", "unit_cost": "5.000000"},
            {"qty": "8.0000", "unit_cost": "7.500000"},
        ],
        Decimal("14"),
    )
    assert cogs == Decimal("80.00")
    assert len(rem_layers) == 1
    assert Decimal(rem_layers[0]["qty"]) == Decimal("4.0000")

    cons = _compute_group_consolidation_math(
        [
            {
                "ownership_percent": "100.00",
                "closing_fx_rate": "1.000000",
                "average_fx_rate": "1.000000",
                "standalone_assets": "300000.00",
                "standalone_liabilities": "100000.00",
                "standalone_revenue": "200000.00",
                "standalone_expenses": "140000.00",
                "intercompany_receivable": "10000.00",
                "intercompany_payable": "0.00",
                "intercompany_revenue": "20000.00",
                "intercompany_expense": "0.00",
            },
            {
                "ownership_percent": "80.00",
                "closing_fx_rate": "1.000000",
                "average_fx_rate": "1.000000",
                "standalone_assets": "150000.00",
                "standalone_liabilities": "50000.00",
                "standalone_revenue": "100000.00",
                "standalone_expenses": "60000.00",
                "intercompany_receivable": "0.00",
                "intercompany_payable": "10000.00",
                "intercompany_revenue": "0.00",
                "intercompany_expense": "20000.00",
            },
        ]
    )
    assert cons["status"] == "consolidated_balanced"
    assert cons["intercompany_ar_eliminated"] == Decimal("10000.00")
    assert cons["intercompany_rev_eliminated"] == Decimal("20000.00")
    assert cons["minority_interest_nci_share"] == Decimal("8000.00")
    assert cons["consolidated_net_income"] == Decimal("100000.00")
    assert cons["parent_attributable_net_income"] == Decimal("92000.00")
