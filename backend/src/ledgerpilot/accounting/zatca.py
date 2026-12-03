"""KSA ZATCA Phase-1 & Phase-2 pure-Python TLV QR, UBL 2.1 XML, and ECDSA secp256k1 signing.

Zero external paid services: relies exclusively on Python stdlib + `cryptography`.
- Phase 1 TLV Tags 1..5: Seller Name, VAT Number, Timestamp (ISO-8601), Total with VAT, VAT Total
- Phase 2 TLV Tags 6..9: SHA-256 Invoice XML Hash (base64), ECDSA secp256k1 signature of hash,
  ECDSA public key DER bytes, cryptographic stamp signature.
"""

from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from xml.sax.saxutils import escape

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

ZATCA_GENESIS_PIH = base64.b64encode(hashlib.sha256(b"0").digest()).decode("ascii")


def _tlv_bytes(tag: int, value: bytes) -> bytes:
    if not (1 <= tag <= 255):
        raise ValueError(f"Invalid TLV tag: {tag}")
    if len(value) > 255:
        raise ValueError(f"TLV tag {tag} value exceeds 255 bytes ({len(value)})")
    return bytes([tag, len(value)]) + value


def decode_zatca_tlv(qr_base64: str) -> dict[int, bytes]:
    """Decode a Base64 ZATCA TLV payload into {tag: raw_bytes} for verification."""
    raw = base64.b64decode(qr_base64.encode("ascii"))
    idx = 0
    out: dict[int, bytes] = {}
    while idx < len(raw):
        if idx + 2 > len(raw):
            raise ValueError("Truncated TLV header")
        tag = raw[idx]
        length = raw[idx + 1]
        idx += 2
        if idx + length > len(raw):
            raise ValueError(f"Truncated TLV value for tag {tag}")
        out[tag] = raw[idx : idx + length]
        idx += length
    return out


def build_zatca_ubl_xml(
    *,
    invoice_uuid: str,
    invoice_number: str,
    issue_date: str,
    issue_time: str,
    currency: str,
    seller_name: str,
    seller_vat_number: str,
    buyer_name: str,
    buyer_vat_number: str = "",
    lines: list[dict[str, Any]],
    subtotal: Decimal,
    vat_total: Decimal,
    grand_total: Decimal,
    previous_invoice_hash: str = ZATCA_GENESIS_PIH,
    icv: int = 1,
) -> str:
    """Build a canonical ZATCA-compliant UBL 2.1 XML invoice document."""
    line_xml_parts: list[str] = []
    for idx, ln in enumerate(lines, start=1):
        desc = escape(str(ln.get("description") or f"Line {idx}"))
        amt = Decimal(str(ln.get("amount", "0"))).quantize(Decimal("0.01"))
        tx = Decimal(str(ln.get("tax_amount", "0"))).quantize(Decimal("0.01"))
        pct = (
            ((tx / amt) * Decimal("100")).quantize(Decimal("0.01"))
            if amt > Decimal("0.00")
            else Decimal("0.00")
        )
        cat_id = "S" if pct > Decimal("0.00") else "Z"
        line_xml_parts.append(
            f"""  <cac:InvoiceLine>
    <cbc:ID>{idx}</cbc:ID>
    <cbc:InvoicedQuantity unitCode="PCE">1.00</cbc:InvoicedQuantity>
    <cbc:LineExtensionAmount currencyID="{escape(currency)}">{amt:.2f}</cbc:LineExtensionAmount>
    <cac:TaxTotal>
      <cbc:TaxAmount currencyID="{escape(currency)}">{tx:.2f}</cbc:TaxAmount>
      <cbc:RoundingAmount currencyID="{escape(currency)}">{(amt + tx):.2f}</cbc:RoundingAmount>
    </cac:TaxTotal>
    <cac:Item>
      <cbc:Name>{desc}</cbc:Name>
      <cac:ClassifiedTaxCategory>
        <cbc:ID>{cat_id}</cbc:ID>
        <cbc:Percent>{pct:.2f}</cbc:Percent>
        <cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme>
      </cac:ClassifiedTaxCategory>
    </cac:Item>
    <cac:Price>
      <cbc:PriceAmount currencyID="{escape(currency)}">{amt:.2f}</cbc:PriceAmount>
    </cac:Price>
  </cac:InvoiceLine>"""
        )

    buyer_tax_block = (
        f"""      <cac:PartyTaxScheme>
        <cbc:CompanyID>{escape(buyer_vat_number)}</cbc:CompanyID>
        <cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme>
      </cac:PartyTaxScheme>"""
        if buyer_vat_number
        else ""
    )

    tax_inc_tag = (
        f'<cbc:TaxInclusiveAmount currencyID="{escape(currency)}">'
        f"{grand_total:.2f}</cbc:TaxInclusiveAmount>"
    )
    xml_doc = f"""<?xml version="1.0" encoding="UTF-8"?>
<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
         xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
         xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">
  <cbc:ProfileID>reporting:1.0</cbc:ProfileID>
  <cbc:ID>{escape(invoice_number)}</cbc:ID>
  <cbc:UUID>{escape(invoice_uuid)}</cbc:UUID>
  <cbc:IssueDate>{escape(issue_date)}</cbc:IssueDate>
  <cbc:IssueTime>{escape(issue_time)}</cbc:IssueTime>
  <cbc:InvoiceTypeCode name="0100000">388</cbc:InvoiceTypeCode>
  <cbc:DocumentCurrencyCode>{escape(currency)}</cbc:DocumentCurrencyCode>
  <cbc:TaxCurrencyCode>{escape(currency)}</cbc:TaxCurrencyCode>
  <cac:AdditionalDocumentReference>
    <cbc:ID>ICV</cbc:ID>
    <cbc:UUID>{icv}</cbc:UUID>
  </cac:AdditionalDocumentReference>
  <cac:AdditionalDocumentReference>
    <cbc:ID>PIH</cbc:ID>
    <cac:Attachment>
      <cbc:EmbeddedDocumentBinaryObject mimeCode="text/plain">
        {escape(previous_invoice_hash)}
      </cbc:EmbeddedDocumentBinaryObject>
    </cac:Attachment>
  </cac:AdditionalDocumentReference>
  <cac:AccountingSupplierParty>
    <cac:Party>
      <cac:PartyTaxScheme>
        <cbc:CompanyID>{escape(seller_vat_number)}</cbc:CompanyID>
        <cac:TaxScheme><cbc:ID>VAT</cbc:ID></cac:TaxScheme>
      </cac:PartyTaxScheme>
      <cac:PartyLegalEntity>
        <cbc:RegistrationName>{escape(seller_name)}</cbc:RegistrationName>
      </cac:PartyLegalEntity>
    </cac:Party>
  </cac:AccountingSupplierParty>
  <cac:AccountingCustomerParty>
    <cac:Party>
{buyer_tax_block}
      <cac:PartyLegalEntity>
        <cbc:RegistrationName>{escape(buyer_name)}</cbc:RegistrationName>
      </cac:PartyLegalEntity>
    </cac:Party>
  </cac:AccountingCustomerParty>
  <cac:TaxTotal>
    <cbc:TaxAmount currencyID="{escape(currency)}">{vat_total:.2f}</cbc:TaxAmount>
  </cac:TaxTotal>
  <cac:LegalMonetaryTotal>
    <cbc:LineExtensionAmount currencyID="{escape(currency)}">
      {subtotal:.2f}
    </cbc:LineExtensionAmount>
    <cbc:TaxExclusiveAmount currencyID="{escape(currency)}">{subtotal:.2f}</cbc:TaxExclusiveAmount>
    {tax_inc_tag}
    <cbc:PayableAmount currencyID="{escape(currency)}">{grand_total:.2f}</cbc:PayableAmount>
  </cac:LegalMonetaryTotal>
{chr(10).join(line_xml_parts)}
</Invoice>
"""
    return xml_doc


def _derive_deterministic_secp256k1_key(seed_material: str) -> ec.EllipticCurvePrivateKey:
    """Derive a stable secp256k1 signing key for Phase-2 cryptographic stamps."""
    digest = hashlib.sha256(f"zatca-secp256k1:{seed_material}".encode()).digest()
    private_int = (
        int.from_bytes(digest, "big")
        % (0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141 - 1)
        + 1
    )
    return ec.derive_private_key(private_int, ec.SECP256K1())


def generate_zatca_invoice_bundle(
    *,
    invoice_uuid: str,
    invoice_number: str,
    issue_date: str,
    timestamp_iso: str | None,
    currency: str,
    seller_name: str,
    seller_vat_number: str,
    buyer_name: str,
    buyer_vat_number: str = "",
    lines: list[dict[str, Any]],
    subtotal: Decimal,
    vat_total: Decimal,
    grand_total: Decimal,
    signing_seed: str,
    previous_invoice_hash: str = ZATCA_GENESIS_PIH,
    icv: int = 1,
) -> dict[str, Any]:
    """Generate ZATCA Phase-1 QR, Phase-2 signed QR, UBL 2.1 XML, and SHA-256 invoice hash."""
    ts = timestamp_iso or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    issue_time = ts.split("T")[-1].rstrip("Z") if "T" in ts else "12:00:00"
    xml_doc = build_zatca_ubl_xml(
        invoice_uuid=invoice_uuid,
        invoice_number=invoice_number,
        issue_date=issue_date,
        issue_time=issue_time,
        currency=currency,
        seller_name=seller_name,
        seller_vat_number=seller_vat_number,
        buyer_name=buyer_name,
        buyer_vat_number=buyer_vat_number,
        lines=lines,
        subtotal=subtotal,
        vat_total=vat_total,
        grand_total=grand_total,
        previous_invoice_hash=previous_invoice_hash,
        icv=icv,
    )
    xml_hash_bytes = hashlib.sha256(xml_doc.encode("utf-8")).digest()
    xml_hash_b64 = base64.b64encode(xml_hash_bytes).decode("ascii")

    # Phase-1 TLV (Tags 1..5)
    t1 = _tlv_bytes(1, seller_name.encode("utf-8")[:250])
    t2 = _tlv_bytes(2, seller_vat_number.encode("utf-8")[:64])
    t3 = _tlv_bytes(3, ts.encode("utf-8"))
    t4 = _tlv_bytes(4, f"{grand_total:.2f}".encode("ascii"))
    t5 = _tlv_bytes(5, f"{vat_total:.2f}".encode("ascii"))
    phase1_tlv = t1 + t2 + t3 + t4 + t5
    phase1_qr_b64 = base64.b64encode(phase1_tlv).decode("ascii")

    # Phase-2 cryptographic tags (Tags 6..9) using ECDSA secp256k1
    priv_key = _derive_deterministic_secp256k1_key(signing_seed)
    sig_der = priv_key.sign(xml_hash_bytes, ec.ECDSA(hashes.SHA256()))
    pub_der = priv_key.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    stamp_sig = priv_key.sign(pub_der, ec.ECDSA(hashes.SHA256()))

    t6 = _tlv_bytes(6, xml_hash_b64.encode("ascii"))
    t7 = _tlv_bytes(7, base64.b64encode(sig_der))
    t8 = _tlv_bytes(8, pub_der)
    t9 = _tlv_bytes(9, stamp_sig)
    phase2_tlv = phase1_tlv + t6 + t7 + t8 + t9
    phase2_qr_b64 = base64.b64encode(phase2_tlv).decode("ascii")

    return {
        "invoice_uuid": invoice_uuid,
        "invoice_number": invoice_number,
        "seller_name": seller_name,
        "seller_vat_number": seller_vat_number,
        "timestamp": ts,
        "currency": currency,
        "subtotal": f"{subtotal:.2f}",
        "vat_total": f"{vat_total:.2f}",
        "grand_total": f"{grand_total:.2f}",
        "previous_invoice_hash": previous_invoice_hash,
        "invoice_hash_sha256_b64": xml_hash_b64,
        "phase1_qr_base64": phase1_qr_b64,
        "phase2_qr_base64": phase2_qr_b64,
        "ecdsa_signature_b64": base64.b64encode(sig_der).decode("ascii"),
        "public_key_sha256": hashlib.sha256(pub_der).hexdigest(),
        "ubl_xml": xml_doc,
    }
