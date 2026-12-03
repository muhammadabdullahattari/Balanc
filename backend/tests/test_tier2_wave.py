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
