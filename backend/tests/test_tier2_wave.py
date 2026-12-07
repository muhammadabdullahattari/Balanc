"""Unit & contract tests for Tier 2 Sprints 6–9 (WhatsApp, Payment Links, E-Commerce, Seed)."""

from __future__ import annotations

import hashlib
import hmac
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import SecretStr

from ledgerpilot.config import Settings
from ledgerpilot.connectors.ecommerce_webhooks import (
    compute_provider_signature,
    normalize_storefront_event,
    verify_provider_signature,
)
from ledgerpilot.jobs.scheduler import DEFAULT_CRON_BY_KIND, compute_next_run
from ledgerpilot.shared.errors import DomainError
from ledgerpilot.shared.migration_linter import lint_migrations_directory
from ledgerpilot.trade.payment_links import (
    gateway_capabilities,
    verify_payfast_validation_hash,
    verify_safepay_signature,
)
from ledgerpilot.workspace.whatsapp_two_way import (
    format_e164,
    verify_meta_challenge,
    verify_meta_signature,
)


def test_whatsapp_meta_challenge_and_hmac_verification() -> None:
    settings = Settings(
        app_env="test",
        whatsapp_verify_token=SecretStr("verify-secret-123"),
        whatsapp_app_secret=SecretStr("meta-app-secret-xyz"),
    )
    assert (
        verify_meta_challenge(
            mode="subscribe",
            verify_token="verify-secret-123",
            challenge="987654321",
            settings=settings,
        )
        == "987654321"
    )
    with pytest.raises(DomainError) as exc:
        verify_meta_challenge(
            mode="subscribe",
            verify_token="wrong-token",
            challenge="987654321",
            settings=settings,
        )
    assert exc.value.status == 403

    raw = b'{"object":"whatsapp_business_account","entry":[]}'
    valid_sig = "sha256=" + hmac.new(b"meta-app-secret-xyz", raw, hashlib.sha256).hexdigest()
    verify_meta_signature(raw, valid_sig, settings)

    with pytest.raises(DomainError) as exc2:
        verify_meta_signature(raw, "sha256=deadbeef", settings)
    assert exc2.value.status == 401
    assert format_e164("+92 (300) 123-4567") == "+923001234567"


def test_whatsapp_weekly_digest_scheduler_registered() -> None:
    assert "whatsapp_weekly_digest" in DEFAULT_CRON_BY_KIND
    nxt = compute_next_run("whatsapp_weekly_digest", timezone="Asia/Karachi")
    assert nxt.tzinfo is not None


def test_safepay_and_payfast_pakistan_signatures_and_capabilities() -> None:
    settings = Settings(
        app_env="test",
        safepay_webhook_secret=SecretStr("sfpy_whsec_test_123"),
        payfast_merchant_id="102400",
        payfast_secured_key=SecretStr("pf_sec_key_999"),
    )
    caps = gateway_capabilities(settings)
    assert [c["provider"] for c in caps] == ["stripe", "safepay", "payfast"]
    assert all(c["mode"] == "sandbox" for c in caps)

    sf_body = b'{"data":{"tracker":"track_sim_1","state":"TRACKER_ENDED"}}'
    sf_sig = hmac.new(b"sfpy_whsec_test_123", sf_body, hashlib.sha256).hexdigest()
    verify_safepay_signature(sf_body, sf_sig, settings)
    with pytest.raises(DomainError):
        verify_safepay_signature(sf_body, "invalid-sig", settings)

    pf_raw = "PF-INV101-1234|pf_sec_key_999|102400|000"
    pf_hash = hashlib.sha256(pf_raw.encode("utf-8")).hexdigest()
    verify_payfast_validation_hash(
        basket_id="PF-INV101-1234",
        err_code="000",
        validation_hash=pf_hash,
        settings=settings,
    )
    with pytest.raises(DomainError):
        verify_payfast_validation_hash(
            basket_id="PF-INV101-1234",
            err_code="000",
            validation_hash="badhash",
            settings=settings,
        )


def test_shopify_woocommerce_daraz_hmac_and_normalization() -> None:
    secret = "whsec_storefront_secret"
    body = (
        b'{"id":9911,"name":"#1042","total_price":"15000.00",'
        b'"processing_fee":"425.00","currency":"PKR"}'
    )

    for prov in ("shopify", "woocommerce", "daraz"):
        sig = compute_provider_signature(prov, secret, body)  # type: ignore[arg-type]
        verify_provider_signature(prov, secret, body, sig)  # type: ignore[arg-type]
        with pytest.raises(DomainError):
            verify_provider_signature(prov, secret, body, "forged-sig")  # type: ignore[arg-type]

    shp = normalize_storefront_event(
        "shopify",
        "orders/paid",
        {
            "id": 9911,
            "name": "#1042",
            "total_price": "15000.00",
            "processing_fee": "425.00",
            "currency": "PKR",
            "customer": {"first_name": "Bilal", "last_name": "Raza"},
        },
        "PKR",
    )
    assert shp["order_number"] == "SHO-1042"
    assert shp["gross_amount"] == Decimal("15000.00")
    assert shp["net_amount"] == Decimal("14575.00")
    assert shp["draft_kind"] == "invoice"

    wc = normalize_storefront_event(
        "woocommerce",
        "order.refunded",
        {
            "id": 552,
            "number": "552",
            "total": "240.00",
            "currency": "AED",
            "billing": {"company": "Desert Tech LLC"},
        },
        "AED",
    )
    assert wc["order_number"] == "WOO-552"
    assert wc["draft_kind"] == "bill"

    drz = normalize_storefront_event(
        "daraz",
        "order.delivered",
        {
            "data": {
                "trade_order_id": "DRZ9901",
                "order_number": "PK-7788",
                "price": "8900.00",
                "commission_fee": "890.00",
                "currency": "PKR",
                "buyer_name": "Sana Tariq",
            }
        },
        "PKR",
    )
    assert drz["order_number"] == "DAR-PK-7788"
    assert drz["net_amount"] == Decimal("8010.00")


def test_tier2_migrations_0060_to_0062_lint_clean() -> None:
    migrations_dir = Path(__file__).resolve().parents[1] / "migrations" / "versions"
    for fname in (
        "0060_tier2_whatsapp_two_way_and_weekly_digest.py",
        "0061_tier2_invoice_payment_links_stripe_safepay_payfast.py",
        "0062_tier2_ecommerce_webhooks_and_demo_seed.py",
    ):
        assert (migrations_dir / fname).exists(), f"Missing migration {fname}"
    assert lint_migrations_directory(migrations_dir) == []


def test_whatsapp_receipt_and_demo_seed_schema_invariants() -> None:
    import inspect

    from ledgerpilot.workspace.demo_seed import seed_regional_demo_workspace
    from ledgerpilot.workspace.whatsapp_two_way import (
        _ingest_whatsapp_receipt,
        process_inbound_message,
    )

    rcpt_src = inspect.getsource(_ingest_whatsapp_receipt)
    assert "created_by=actor_id" in rcpt_src
    assert "EvidenceJob(" in rcpt_src
    assert 'state="queued"' in rcpt_src

    inbound_src = inspect.getsource(process_inbound_message)
    assert "_principal_for_user(db, user_id, mfa_verified=True)" in inbound_src

    seed_src = inspect.getsource(seed_regional_demo_workspace)
    assert '{"owner", "accountant"}' in seed_src
    assert "_fresh_business(db, bid)" in seed_src
    assert "_resolve_seed_dates(" in seed_src


def test_demo_seed_clamps_dates_into_open_period_and_errors_when_none() -> None:
    from datetime import date
    from uuid import uuid4

    from ledgerpilot.shared.errors import DomainError
    from ledgerpilot.workspace.demo_seed import _resolve_seed_dates

    class FakePeriodResult:
        def __init__(self, rows: list[tuple[date, date]]) -> None:
            self._rows = rows

        def all(self) -> list[tuple[date, date]]:
            return self._rows

    class FakeDB:
        def __init__(self, periods: list[tuple[date, date]]) -> None:
            self._periods = periods

        def execute(self, *_args: object, **_kwargs: object) -> FakePeriodResult:
            return FakePeriodResult(self._periods)

        def scalar(self, *_args: object, **_kwargs: object) -> object:
            return None

    bid = uuid4()
    # Only December 2026 is open; today is Dec 3, so two_weeks_ago (Nov 19) must clamp to Dec 1.
    db_dec = FakeDB([(date(2026, 12, 1), date(2026, 12, 31))])
    dates = _resolve_seed_dates(db_dec, bid, "owner", date(2026, 12, 3))  # type: ignore[arg-type]
    opening_d, inv1_d, inv1_due, inv2_d, inv2_due, bill1_d, bill1_due = dates
    for acct_d in (opening_d, inv1_d, inv2_d, bill1_d):
        assert date(2026, 12, 1) <= acct_d <= date(2026, 12, 3)
    assert inv1_due >= inv1_d
    assert inv2_due >= inv2_d
    assert bill1_due >= bill1_d

    # Owner with zero open periods gets an actionable 409 message instead of raw ERR_PERIOD_LOCKED.
    db_empty = FakeDB([])
    with pytest.raises(DomainError) as exc_info:
        _resolve_seed_dates(db_empty, bid, "owner", date(2026, 12, 3))  # type: ignore[arg-type]
    assert exc_info.value.status == 409
    assert "No open accounting period" in exc_info.value.message


def test_ai_vision_replaces_decommissioned_model_and_falls_back_on_json_mode_error() -> None:
    import json

    from ledgerpilot.ai.adapter import GroqModelAdapter, _extract_json_object
    from ledgerpilot.config import Settings

    assert _extract_json_object('<think>hmm</think>\n```json\n{"accounts": []}\n```') == {
        "accounts": []
    }

    settings = Settings(
        _env_file=None,
        groq_api_key="test-key",
        groq_vision_model="meta-llama/llama-4-scout-17b-16e-instruct",
    )
    calls: list[dict[str, object]] = []

    def fake_sender(req, _timeout):  # type: ignore[no-untyped-def]
        body = json.loads(req.data.decode("utf-8"))
        calls.append(body)
        if len(calls) == 1:
            # First call uses qwen/qwen3.8-27b with response_format; simulate json_validate_failed
            return (
                400,
                {},
                json.dumps(
                    {
                        "error": {
                            "code": "json_validate_failed",
                            "message": "Failed to generate JSON.",
                        }
                    }
                ).encode("utf-8"),
            )
        fenced = (
            "<think>reading</think>\n```json\n"
            '{"accounts":[{"code":"1050","name":"Petty Cash","kind":"asset"}]}\n```'
        )
        # Second call retries without response_format and parses fenced JSON cleanly.
        return (
            200,
            {},
            json.dumps(
                {
                    "model": body["model"],
                    "choices": [{"message": {"content": fenced}}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 40, "total_tokens": 140},
                }
            ).encode("utf-8"),
        )

    adapter = GroqModelAdapter(settings, http_sender=fake_sender, force_live_in_test=True)
    parsed, meta = adapter.draft_json(
        system_prompt="Reply with JSON only.",
        user_prompt="Read the picture.",
        image_data_url="data:image/jpeg;base64,AAAA",
    )
    assert parsed["accounts"][0]["code"] == "1050"
    assert meta.model_name == "qwen/qwen3.8-27b"
    assert calls[0]["model"] == "qwen/qwen3.8-27b"
    assert calls[0].get("response_format") == {"type": "json_object"}
    assert calls[0].get("reasoning_effort") == "none"
    assert "response_format" not in calls[1]
    assert "reasoning_effort" not in calls[1]


def test_ai_vision_discovers_active_model_when_static_candidates_are_decommissioned() -> None:
    import json

    from ledgerpilot.ai.adapter import GroqModelAdapter
    from ledgerpilot.config import Settings

    settings = Settings(
        _env_file=None,
        groq_api_key="test-key",
        groq_vision_model="qwen/qwen3.8-27b",
    )
    requested_models: list[str] = []

    def fake_sender(req, _timeout):  # type: ignore[no-untyped-def]
        if req.get_method() == "GET" and req.full_url.endswith("/models"):
            return (
                200,
                {},
                json.dumps({"data": [{"id": "qwen/qwen3.9-vision-32b", "active": True}]}).encode(
                    "utf-8"
                ),
            )
        body = json.loads(req.data.decode("utf-8"))
        requested_models.append(body["model"])
        if body["model"] != "qwen/qwen3.9-vision-32b":
            return (
                400,
                {},
                json.dumps(
                    {
                        "error": {
                            "code": "model_decommissioned",
                            "message": "The model has been decommissioned.",
                        }
                    }
                ).encode("utf-8"),
            )
        return (
            200,
            {},
            json.dumps(
                {
                    "model": body["model"],
                    "choices": [{"message": {"content": '{"name":"Acme","roles":["supplier"]}'}}],
                }
            ).encode("utf-8"),
        )

    adapter = GroqModelAdapter(settings, http_sender=fake_sender, force_live_in_test=True)
    parsed, meta = adapter.draft_json(
        system_prompt="Reply with JSON only.",
        user_prompt="Read picture",
        image_data_url="data:image/png;base64,iVBORw0KGgo=",
    )
    assert parsed["name"] == "Acme"
    assert meta.model_name == "qwen/qwen3.9-vision-32b"
    assert "qwen/qwen3.9-vision-32b" in requested_models


async def test_middleware_allows_large_ai_form_draft_payload_but_caps_regular_json() -> None:
    import httpx
    from cryptography.fernet import Fernet

    from ledgerpilot.config import Settings
    from ledgerpilot.identity.dependencies import CSRF_COOKIE
    from ledgerpilot.main import create_app

    settings = Settings(
        _env_file=None,
        app_env="local",
        session_signing_key="synthetic-size-test-key-at-least-32-bytes",
        frontend_origins="http://localhost:5173",
        mfa_encryption_key=Fernet.generate_key().decode(),
        evidence_encryption_key=Fernet.generate_key().decode(),
    )
    app = create_app(settings)
    bid = "00000000-0000-0000-0000-000000000001"
    big_blob = "A" * 400_000  # > 256 KB, < 7 MiB
    headers = {
        "Origin": "http://localhost:5173",
        "X-CSRF-Token": "tok123",
        "Cookie": f"{CSRF_COOKIE}=tok123",
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://api.test",
    ) as client:
        # Regular JSON route must still reject > 256 KB with 413 ERR_REQUEST_SIZE
        regular = await client.post(
            f"/api/v1/businesses/{bid}/accounts",
            headers=headers,
            json={"code": "1000", "name": big_blob, "kind": "asset"},
        )
        assert regular.status_code == 413
        assert regular.json()["error"]["code"] == "ERR_REQUEST_SIZE"

        # AI form-draft route must NOT return 413 for a 400 KB image payload
        draft = await client.post(
            f"/api/v1/businesses/{bid}/ai/form-drafts",
            headers=headers,
            json={
                "form": "accounts",
                "instruction": "",
                "image_base64": big_blob,
                "media_type": "image/jpeg",
            },
        )
        assert draft.status_code != 413, draft.text

        # Oversized payloads (> 7 MiB) on AI form-drafts are still bounded at 413
        oversized = await client.post(
            f"/api/v1/businesses/{bid}/ai/form-drafts",
            headers=headers,
            content=b'{"image_base64":"' + (b"A" * (7 * 1024 * 1024 + 1024)) + b'"}',
        )
        assert oversized.status_code == 413
        assert oversized.json()["error"]["code"] == "ERR_REQUEST_SIZE"


def test_posting_owner_period_policy_migration_and_router() -> None:
    import inspect

    from ledgerpilot.accounting import router as acct_router

    migrations_dir = Path(__file__).resolve().parents[1] / "migrations" / "versions"
    mig_file = migrations_dir / "0063_allow_posting_owner_periods.py"
    assert mig_file.exists()
    sql_src = mig_file.read_text(encoding="utf-8")
    assert "ARRAY['owner', 'accountant']" in sql_src
    assert "app.can_post(business_id)" in sql_src
    assert lint_migrations_directory(migrations_dir) == []

    for fn in (acct_router.create_period, acct_router.lock_period):
        src = inspect.getsource(fn)
        assert '{"owner", "accountant"}, posting=True' in src


def test_migration_0064_tier2_definer_rls_policies_and_open_balance_links(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import inspect
    from datetime import date
    from uuid import uuid4

    from ledgerpilot.trade import payment_links
    from ledgerpilot.trade import repository as trade_repo
    from ledgerpilot.workspace import whatsapp_two_way

    migrations_dir = Path(__file__).resolve().parents[1] / "migrations" / "versions"
    mig_file = migrations_dir / "0064_fix_tier2_definer_rls_policies.py"
    assert mig_file.exists()
    sql_src = mig_file.read_text(encoding="utf-8")
    assert 'down_revision = "0063"' in sql_src
    for policy_name in (
        "invoice_payment_links_definer_select",
        "businesses_payment_link_definer_select",
        "trade_documents_payment_link_definer_select",
        "whatsapp_bindings_definer_select",
        "ecommerce_webhook_connections_definer_select",
        "users_webhook_actor_definer_select",
    ):
        assert policy_name in sql_src
    assert "TO {runtime}" not in sql_src
    assert lint_migrations_directory(migrations_dir) == []

    # Verify _invoice_open_balance picks min(as_of, closing) from due_snapshots (credit-note safe)
    bid = uuid4()
    doc_id = uuid4()
    as_of = date(2026, 12, 7)

    def fake_due_snapshots(
        _db: object, _bid: object, dates: list[date], doc_ids: list[object] | None = None
    ) -> dict[date, dict[object, Decimal]]:
        assert dates == [as_of, date.max]
        assert doc_ids == [doc_id]
        # e.g. invoice 1296.00 minus future or same-day 108.00 credit memo = 1188.00
        return {
            as_of: {doc_id: Decimal("1296.00")},
            date.max: {doc_id: Decimal("1188.00")},
        }

    monkeypatch.setattr(trade_repo, "due_snapshots", fake_due_snapshots)
    assert payment_links._invoice_open_balance(None, bid, doc_id, as_of) == Decimal("1188.00")  # type: ignore[arg-type]

    # Verify both link creation & settlement call _invoice_open_balance
    assert "_invoice_open_balance(" in inspect.getsource(payment_links.create_invoice_payment_link)
    assert "_invoice_open_balance(" in inspect.getsource(payment_links.settle_payment_link)

    # Verify WhatsApp invoice helper builds a wa.me share URL and uses due_snapshots
    wa_src = inspect.getsource(whatsapp_two_way.send_invoice_via_whatsapp)
    assert "due_snapshots(" in wa_src
    assert "https://wa.me/" in wa_src


def test_platform_default_whatsapp_hides_shared_ids_and_masked_token() -> None:
    from ledgerpilot.workspace import p3_automation as p3

    hosted = Settings(_env_file=None, app_env="test").model_copy(
        update={
            "app_env": "production",
            "whatsapp_phone_number_id": "1564996120024596",
            "whatsapp_business_account_id": "1419667383304456",
            "whatsapp_access_token": SecretStr("EAAQ1n_synthetic_platform_token_ZDZD"),
            "unverified_operations": frozenset({"shared_messaging_credentials"}),
        }
    )
    status = p3._build_channels_status(hosted, {})
    assert status["whatsapp_cloud_connected"] is True
    assert status["whatsapp_mode"] == "platform_default"
    assert status["whatsapp_phone_number_id"] == ""
    assert status["whatsapp_business_account_id"] == ""
    assert status["whatsapp_token_masked"] == ""
    assert status["default_whatsapp_recipient"] == ""


async def test_whatsapp_webhook_accepts_deep_meta_status_payload() -> None:
    import json

    import httpx
    from cryptography.fernet import Fernet

    from ledgerpilot.config import Settings
    from ledgerpilot.main import create_app

    # Real Meta WhatsApp statuses/errors webhook has JSON nesting depth 11.
    deep_meta_payload = json.dumps(
        {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "id": "1157964533301645",
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "messaging_product": "whatsapp",
                                "metadata": {"phone_number_id": "1421331371072846"},
                                "statuses": [
                                    {
                                        "id": "wamid.test",
                                        "status": "failed",
                                        "recipient_id": "923412685261",
                                        "errors": [
                                            {
                                                "code": 131047,
                                                "title": "Re-engagement message",
                                                "error_data": {"details": "24h window closed"},
                                            }
                                        ],
                                    }
                                ],
                            },
                        }
                    ],
                }
            ],
        }
    ).encode("utf-8")

    secret = "meta-depth-test-secret"
    sig = (
        "sha256=" + hmac.new(secret.encode("utf-8"), deep_meta_payload, hashlib.sha256).hexdigest()
    )
    settings = Settings(
        _env_file=None,
        app_env="local",
        session_signing_key="synthetic-depth-test-key-at-least-32-bytes",
        frontend_origins="http://localhost:5173",
        mfa_encryption_key=Fernet.generate_key().decode(),
        evidence_encryption_key=Fernet.generate_key().decode(),
        whatsapp_app_secret=SecretStr(secret),
    )
    app = create_app(settings)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://api.test",
    ) as client:
        resp = await client.post(
            "/api/v1/webhooks/whatsapp",
            headers={"X-Hub-Signature-256": sig, "Content-Type": "application/json"},
            content=deep_meta_payload,
        )
        # Must NOT fail at middleware with 422 ERR_JSON_DEPTH
        assert resp.status_code != 422, resp.text
        assert "ERR_JSON_DEPTH" not in resp.text
