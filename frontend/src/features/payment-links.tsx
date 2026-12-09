import { useRef, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import {
  CheckCircle2,
  Copy,
  CreditCard,
  ExternalLink,
  MessageSquare,
} from "lucide-react";
import { api, keys, queryClient, result } from "../api/runtime";
import {
  Badge,
  Button,
  Empty,
  ErrorNotice,
  Field,
  Table,
} from "../components/ui";
import { useBusiness } from "./context";
import { safeHttpsUrl } from "../lib/safe-url";

interface GatewayCap {
  provider: "stripe" | "safepay" | "payfast";
  label: string;
  currencies: string[];
  rails: string[];
  mode: string;
  webhook_path: string;
}

interface PaymentLinkItem {
  id: string;
  document_id: string;
  invoice_number: string;
  customer_name: string;
  provider: "stripe" | "safepay" | "payfast";
  mode: string;
  currency: string;
  amount: string;
  checkout_url: string;
  public_token: string;
  status: string;
  payment_id: string | null;
  created_at: string | null;
}

interface AccountOpt {
  id: string;
  code: string;
  name: string;
  kind: string;
  control?: string | null;
  active?: boolean;
}

interface InvoiceOpt {
  id: string;
  kind: string;
  number: string;
  total: string;
  outstanding?: string | null;
}

interface WhatsAppDispatchResult {
  invoice_number: string;
  recipient_phone: string;
  message_preview: string;
  wa_me_url?: string;
  delivery?: { mode?: string };
}

export function PaymentLinksPanel({
  accounts,
  documents,
}: {
  accounts: AccountOpt[];
  documents: InvoiceOpt[];
}) {
  const b = useBusiness();
  const path = { business_id: b.id };

  const bankAccounts = accounts.filter(
    (a) => a.kind === "asset" && !a.control && a.active !== false,
  );
  const openInvoices = documents.filter(
    (d) =>
      d.kind === "invoice" &&
      (d.outstanding == null || Number(d.outstanding) > 0),
  );

  const [selectedDocId, setSelectedDocId] = useState(openInvoices[0]?.id ?? "");
  const [provider, setProvider] = useState<"stripe" | "safepay" | "payfast">(
    "stripe",
  );
  const [bankId, setBankId] = useState(bankAccounts[0]?.id ?? "");
  const [waPhone, setWaPhone] = useState("");
  const [waPhoneError, setWaPhoneError] = useState("");
  const [waShare, setWaShare] = useState<WhatsAppDispatchResult | null>(null);
  const [notice, setNotice] = useState("");
  const waInputRef = useRef<HTMLInputElement>(null);
  const waShareRef = useRef<HTMLDivElement>(null);

  const linksQ = useQuery({
    queryKey: [...keys.business(b.id), "payment-links"],
    queryFn: async ({ signal }) =>
      (await result(
        api.GET("/api/v1/businesses/{business_id}/payment-links", {
          signal,
          params: { path },
        }),
      )) as unknown as { gateways: GatewayCap[]; items: PaymentLinkItem[] },
  });

  const createLink = useMutation({
    mutationFn: () => {
      const targetDoc = selectedDocId || openInvoices[0]?.id || "";
      const targetBank = bankId || bankAccounts[0]?.id || "";
      return result(
        api.POST(
          "/api/v1/businesses/{business_id}/invoices/{document_id}/payment-link",
          {
            params: { path: { ...path, document_id: targetDoc } },
            body: {
              provider,
              deposit_bank_account_id: targetBank,
              expires_in_days: 14,
            },
          },
        ),
      );
    },
    onSuccess: (created) => {
      const c = created as unknown as PaymentLinkItem;
      setNotice(
        `Payment link created (${c.provider.toUpperCase()} · ${c.currency} ${c.amount}).`,
      );
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(b.id), "payment-links"],
      });
    },
  });

  const simulateSettle = useMutation({
    mutationFn: (linkId: string) =>
      result(
        api.POST(
          "/api/v1/businesses/{business_id}/payment-links/{link_id}/simulate-settle",
          {
            params: { path: { ...path, link_id: linkId } },
            body: { gateway_fee: "0.00", payer_reference: "sandbox-checkout" },
          },
        ),
      ),
    onSuccess: () => {
      setNotice(
        "Sandbox settlement posted automatically as a balanced Receipt + Allocation in the ledger.",
      );
      void queryClient.invalidateQueries({ queryKey: keys.business(b.id) });
    },
  });

  const sendViaWhatsApp = useMutation({
    mutationFn: (link: PaymentLinkItem) =>
      result(
        api.POST("/api/v1/businesses/{business_id}/whatsapp/send-invoice", {
          params: { path },
          body: {
            document_id: link.document_id,
            recipient_phone: waPhone.trim(),
            payment_link_url: link.checkout_url,
            locale: "en",
            custom_note: "",
          },
        }),
      ),
    onSuccess: (raw) => {
      const res = raw as unknown as WhatsAppDispatchResult;
      const mode = String(res.delivery?.mode || "");
      const isLive = mode.endsWith("_live");
      const digits = (res.recipient_phone || waPhone).replace(/\D/g, "");
      const waUrl = safeHttpsUrl(
        res.wa_me_url ||
          `https://wa.me/${digits}?text=${encodeURIComponent(res.message_preview || "")}`,
      );
      setWaShare({ ...res, wa_me_url: waUrl });
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(b.id), "wa-2way-messages"],
      });
      if (isLive) {
        setNotice(
          `WhatsApp invoice & payment link sent live to ${res.recipient_phone} via Meta Cloud API.`,
        );
      } else {
        setNotice(
          `Logged in WhatsApp sandbox for ${res.recipient_phone}. Click "Open in WhatsApp" below to send immediately from your WhatsApp app or connect Meta Cloud API in Settings -> WhatsApp.`,
        );
        if (waUrl) {
          window.open(waUrl, "_blank", "noopener,noreferrer");
        }
      }
      setTimeout(
        () => waShareRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" }),
        50,
      );
    },
  });

  const gateways = Array.isArray(linksQ.data?.gateways)
    ? linksQ.data.gateways.filter((g) => typeof g.provider === "string")
    : [];
  const items = Array.isArray(linksQ.data?.items)
    ? linksQ.data.items.filter((i) => typeof i.provider === "string")
    : [];

  return (
    <section className="panel" aria-label="Invoice payment links">
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          flexWrap: "wrap",
          gap: "12px",
        }}
      >
        <div>
          <h2
            style={{
              margin: 0,
              display: "flex",
              alignItems: "center",
              gap: "8px",
            }}
          >
            <CreditCard size={18} /> Invoice Payment Links (Stripe & Pakistan
            Raast)
          </h2>
          <p className="muted" style={{ margin: "4px 0 0" }}>
            Generate hosted links for USD/AED/GBP/EUR via Stripe or PKR Raast
            P2M, JazzCash & Easypaisa via Safepay and PayFast Pakistan. Paid
            webhooks reconcile automatically.
          </p>
        </div>
      </div>

      {gateways.length > 0 && (
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))",
            gap: "10px",
            marginTop: "14px",
          }}
        >
          {gateways.map((g) => (
            <div
              key={g.provider}
              style={{
                padding: "12px",
                border: "1px solid var(--border)",
                borderRadius: "8px",
              }}
            >
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                }}
              >
                <strong>{g.label}</strong>
                <Badge tone={g.mode === "live" ? "good" : "warning"}>
                  {g.mode}
                </Badge>
              </div>
              <p
                className="muted"
                style={{ fontSize: "0.8rem", margin: "6px 0 0" }}
              >
                {g.currencies.join(" · ")} — {g.rails.join(", ")}
              </p>
            </div>
          ))}
        </div>
      )}

      <ErrorNotice
        error={
          linksQ.error ||
          createLink.error ||
          simulateSettle.error ||
          sendViaWhatsApp.error
        }
      />
      {notice && (
        <p className="notice" role="status" style={{ marginTop: "10px" }}>
          {notice}
        </p>
      )}

      <form
        className="form-grid"
        style={{ marginTop: "16px" }}
        onSubmit={(e) => {
          e.preventDefault();
          createLink.mutate();
        }}
      >
        <Field label="Open Sales Invoice">
          <select
            value={selectedDocId || openInvoices[0]?.id || ""}
            onChange={(e) => setSelectedDocId(e.target.value)}
            required
          >
            {openInvoices.length === 0 ? (
              <option value="">No open invoices yet</option>
            ) : (
              openInvoices.map((d) => {
                const rawAmt = Number(d.outstanding ?? d.total);
                const formatted = Number.isFinite(rawAmt)
                  ? rawAmt.toFixed(2)
                  : String(d.outstanding ?? d.total);
                return (
                  <option key={d.id} value={d.id}>
                    {d.number} ({formatted})
                  </option>
                );
              })
            )}
          </select>
        </Field>
        <Field label="Payment Gateway">
          <select
            value={provider}
            onChange={(e) =>
              setProvider(e.target.value as "stripe" | "safepay" | "payfast")
            }
          >
            <option value="stripe">
              Stripe (USD / AED / GBP / EUR — Cards & Apple Pay)
            </option>
            <option value="safepay">
              Safepay Pakistan (PKR — Raast P2M, JazzCash, Easypaisa)
            </option>
            <option value="payfast">
              PayFast Pakistan (PKR — Raast P2M, GoPayFast, Wallets)
            </option>
          </select>
        </Field>
        <Field label="Deposit Cash / Bank Account">
          <select
            value={bankId || bankAccounts[0]?.id || ""}
            onChange={(e) => setBankId(e.target.value)}
            required
          >
            {bankAccounts.map((a) => (
              <option key={a.id} value={a.id}>
                {a.code} · {a.name}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Optional Customer WhatsApp (for 1-click share)">
          <input
            ref={waInputRef}
            value={waPhone}
            onChange={(e) => {
              setWaPhone(e.target.value);
              if (waPhoneError) setWaPhoneError("");
            }}
            placeholder="+923001234567"
          />
          {waPhoneError && (
            <p className="muted" style={{ color: "var(--danger)", margin: "4px 0 0", fontSize: "0.85rem" }}>
              {waPhoneError}
            </p>
          )}
        </Field>
        <div style={{ display: "flex", alignItems: "end" }}>
          <Button
            type="submit"
            busy={createLink.isPending}
            disabled={openInvoices.length === 0 || bankAccounts.length === 0}
          >
            Generate payment link
          </Button>
        </div>
      </form>

      <div style={{ marginTop: "18px" }}>
        {items.length > 0 ? (
          <Table
            caption="Generated invoice payment links"
            rows={items}
            rowKey={(r) => r.id}
            columns={[
              {
                label: "Invoice",
                render: (r) => r.invoice_number || r.document_id.slice(0, 8),
              },
              {
                label: "Gateway",
                render: (r) => (
                  <Badge>
                    {r.provider.toUpperCase()} ({r.mode})
                  </Badge>
                ),
              },
              { label: "Amount", render: (r) => `${r.currency} ${r.amount}` },
              {
                label: "Status",
                render: (r) => (
                  <Badge tone={r.status === "paid" ? "good" : "warning"}>
                    {r.status}
                  </Badge>
                ),
              },
              {
                label: "Actions",
                render: (r) => (
                  <div
                    style={{ display: "flex", gap: "6px", flexWrap: "wrap" }}
                  >
                    <a
                      href={`/pay/${encodeURIComponent(r.public_token)}`}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="button ghost"
                      style={{ fontSize: "0.8rem" }}
                    >
                      <ExternalLink size={13} /> Open link
                    </a>
                    <Button
                      type="button"
                      variant="ghost"
                      onClick={() => {
                        navigator.clipboard
                          ?.writeText(r.checkout_url)
                          .then(() =>
                            setNotice("Payment link copied to clipboard."),
                          )
                          .catch(() =>
                            setNotice(
                              "Could not copy automatically — copy the link from the page.",
                            ),
                          );
                      }}
                    >
                      <Copy size={13} /> Copy
                    </Button>
                    {r.status === "active" && (
                      <>
                        <Button
                          type="button"
                          variant="ghost"
                          busy={sendViaWhatsApp.isPending}
                          onClick={() => {
                            if (!waPhone.trim()) {
                              setWaPhoneError(
                                "Enter a customer WhatsApp number above (e.g. +923001234567) first.",
                              );
                              waInputRef.current?.focus();
                              return;
                            }
                            setWaPhoneError("");
                            sendViaWhatsApp.mutate(r);
                          }}
                        >
                          <MessageSquare size={13} /> WhatsApp
                        </Button>
                        <Button
                          type="button"
                          busy={simulateSettle.isPending}
                          onClick={() => simulateSettle.mutate(r.id)}
                        >
                          <CheckCircle2 size={13} /> Simulate payment
                        </Button>
                      </>
                    )}
                  </div>
                ),
              },
            ]}
          />
        ) : (
          <Empty title="No invoice payment links generated yet.">
            Choose an open sales invoice and payment gateway above to create a
            shareable link.
          </Empty>
        )}
      </div>

      {waShare && (
        <div
          ref={waShareRef}
          style={{
            marginTop: "16px",
            padding: "14px",
            borderRadius: "8px",
            border: "1px solid var(--border)",
            background: "var(--surface-muted, rgba(0,0,0,0.02))",
          }}
        >
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              flexWrap: "wrap",
              gap: "8px",
            }}
          >
            <strong>
              WhatsApp message for {waShare.recipient_phone} (Invoice #
              {waShare.invoice_number})
            </strong>
            <Badge
              tone={
                String(waShare.delivery?.mode || "").endsWith("_live")
                  ? "good"
                  : "warning"
              }
            >
              {String(waShare.delivery?.mode || "").endsWith("_live")
                ? "SENT VIA META CLOUD API"
                : "SANDBOX LOGGED · READY TO SEND"}
            </Badge>
          </div>
          {!String(waShare.delivery?.mode || "").endsWith("_live") && (
            <p className="muted" style={{ margin: "6px 0 10px", fontSize: "0.85rem" }}>
              Meta WhatsApp Cloud API is in sandbox mode (no live API token set
              yet). Click <strong>Open in WhatsApp</strong> to send this
              pre-filled message directly from your WhatsApp app or web client.
            </p>
          )}
          <pre
            style={{
              margin: "8px 0 12px",
              padding: "10px",
              borderRadius: "6px",
              border: "1px solid var(--border)",
              whiteSpace: "pre-wrap",
              fontFamily: "inherit",
              fontSize: "0.85rem",
            }}
          >
            {waShare.message_preview}
          </pre>
          <div style={{ display: "flex", gap: "8px", flexWrap: "wrap" }}>
            {safeHttpsUrl(waShare.wa_me_url) && (
              <a
                href={safeHttpsUrl(waShare.wa_me_url)}
                target="_blank"
                rel="noopener noreferrer"
                className="button primary"
              >
                <ExternalLink size={14} /> Open in WhatsApp
              </a>
            )}
            <Button
              type="button"
              variant="ghost"
              onClick={() => {
                navigator.clipboard
                  ?.writeText(waShare.message_preview)
                  .then(() =>
                    setNotice("WhatsApp message copied to clipboard."),
                  )
                  .catch(() =>
                    setNotice(
                      "Could not copy automatically — select and copy the message above.",
                    ),
                  );
              }}
            >
              <Copy size={14} /> Copy message
            </Button>
          </div>
        </div>
      )}
    </section>
  );
}
