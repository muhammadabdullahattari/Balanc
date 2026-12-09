import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Download, Play, ShoppingBag, Webhook } from "lucide-react";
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

interface EcomConn {
  id: string;
  provider: "shopify" | "woocommerce" | "daraz";
  store_name: string;
  store_domain: string;
  webhook_url: string;
  signature_header: string;
  active: boolean;
  last_event_at: string | null;
}

interface EcomEvent {
  id: string;
  provider: string;
  topic: string;
  order_number: string;
  gross_amount: string;
  fee_amount: string;
  net_amount: string;
  currency: string;
  status: string;
  received_at: string;
}

export function EcommerceWebhooksPanel() {
  const b = useBusiness();
  const path = { business_id: b.id };

  const [provider, setProvider] = useState<"shopify" | "woocommerce" | "daraz">(
    "shopify",
  );
  const [storeName, setStoreName] = useState("Karachi Online Store");
  const [storeDomain, setStoreDomain] = useState("store.myshopify.com");
  const [mintedSecret, setMintedSecret] = useState<string>("");
  const [notice, setNotice] = useState<string>("");

  const listQ = useQuery({
    queryKey: [...keys.business(b.id), "ecom-webhooks"],
    queryFn: async ({ signal }) =>
      (await result(
        api.GET(
          "/api/v1/businesses/{business_id}/connectors/ecommerce-webhooks",
          {
            signal,
            params: { path },
          },
        ),
      )) as unknown as { connections: EcomConn[]; events: EcomEvent[] },
  });

  const createConn = useMutation({
    mutationFn: () =>
      result(
        api.POST(
          "/api/v1/businesses/{business_id}/connectors/ecommerce-webhooks",
          {
            params: { path },
            body: {
              provider,
              store_name: storeName,
              store_domain: storeDomain,
              custom_secret: "",
            },
          },
        ),
      ),
    onSuccess: (res) => {
      const r = res as unknown as {
        signing_secret_once?: string;
        webhook_url?: string;
      };
      setMintedSecret(r.signing_secret_once || "");
      setNotice(`Storefront webhook created (${r.webhook_url || ""}).`);
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(b.id), "ecom-webhooks"],
      });
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(b.id), "source-drafts"],
      });
    },
  });

  const simulateOrder = useMutation({
    mutationFn: (connectionId: string) =>
      result(
        api.POST(
          "/api/v1/businesses/{business_id}/connectors/ecommerce-webhooks/{connection_id}/simulate",
          {
            params: { path: { ...path, connection_id: connectionId } },
            body: {
              topic: "orders/paid",
              order_number: "",
              customer_name: "Online Store Buyer",
              gross_amount: "12500.00",
              fee_amount: "350.00",
              currency: "",
            },
          },
        ),
      ),
    onSuccess: (res) => {
      const r = res as unknown as { order_number?: string };
      setNotice(
        `Signed order ${r.order_number || ""} passed HMAC verification and created a reviewable draft in Draft review.`,
      );
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(b.id), "ecom-webhooks"],
      });
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(b.id), "source-drafts"],
      });
    },
  });

  const conns = Array.isArray(listQ.data?.connections)
    ? listQ.data.connections.filter((c) => typeof c.provider === "string")
    : [];
  const events = Array.isArray(listQ.data?.events)
    ? listQ.data.events.filter((e) => typeof e.order_number === "string")
    : [];

  return (
    <section
      className="panel"
      aria-label="Shopify, WooCommerce, and Daraz live webhooks"
    >
      <h2
        style={{ margin: 0, display: "flex", alignItems: "center", gap: "8px" }}
      >
        <ShoppingBag size={18} /> Shopify, WooCommerce & Daraz Live Webhooks
      </h2>
      <p className="muted" style={{ margin: "4px 0 12px" }}>
        Receive HMAC-verified orders, refunds, and payouts directly from
        Shopify, WooCommerce, or Daraz into reviewable drafts without
        auto-posting.
      </p>
      <ErrorNotice
        error={listQ.error || createConn.error || simulateOrder.error}
      />
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}
      {mintedSecret && (
        <p className="notice" role="status">
          Signing secret (copy once): <code>{mintedSecret}</code>
        </p>
      )}

      <form
        className="form-grid"
        onSubmit={(e) => {
          e.preventDefault();
          createConn.mutate();
        }}
      >
        <Field label="Storefront Platform">
          <select
            value={provider}
            onChange={(e) =>
              setProvider(e.target.value as "shopify" | "woocommerce" | "daraz")
            }
          >
            <option value="shopify">Shopify (X-Shopify-Hmac-Sha256)</option>
            <option value="woocommerce">
              WooCommerce (X-WC-Webhook-Signature)
            </option>
            <option value="daraz">
              Daraz Seller Center (X-Daraz-Signature)
            </option>
          </select>
        </Field>
        <Field label="Store Name">
          <input
            value={storeName}
            onChange={(e) => setStoreName(e.target.value)}
            required
          />
        </Field>
        <Field label="Store Domain">
          <input
            value={storeDomain}
            onChange={(e) => setStoreDomain(e.target.value)}
            placeholder="mystore.myshopify.com"
          />
        </Field>
        <div style={{ display: "flex", alignItems: "end" }}>
          <Button type="submit" busy={createConn.isPending}>
            <Webhook size={14} /> Create webhook
          </Button>
        </div>
      </form>

      <div style={{ marginTop: "16px" }}>
        {conns.length > 0 ? (
          <Table
            caption="Connected storefront webhooks"
            rows={conns}
            rowKey={(r) => r.id}
            columns={[
              {
                label: "Platform",
                render: (r) => <Badge>{r.provider.toUpperCase()}</Badge>,
              },
              { label: "Store", render: (r) => r.store_name },
              {
                label: "Webhook URL",
                render: (r) => (
                  <code style={{ fontSize: "0.78rem" }}>{r.webhook_url}</code>
                ),
              },
              {
                label: "Test",
                render: (r) => (
                  <Button
                    type="button"
                    variant="ghost"
                    busy={simulateOrder.isPending}
                    onClick={() => simulateOrder.mutate(r.id)}
                  >
                    <Play size={13} /> Test signed order
                  </Button>
                ),
              },
            ]}
          />
        ) : (
          <Empty title="No storefront webhooks configured yet.">
            Create a Shopify, WooCommerce, or Daraz webhook above to start
            receiving signed orders.
          </Empty>
        )}
      </div>

      {events.length > 0 && (
        <div style={{ marginTop: "16px" }}>
          <Table
            caption="Recent verified storefront orders"
            rows={events}
            rowKey={(r) => r.id}
            columns={[
              { label: "Platform", render: (r) => r.provider.toUpperCase() },
              { label: "Order", render: (r) => r.order_number },
              {
                label: "Gross",
                render: (r) => `${r.currency} ${r.gross_amount}`,
              },
              {
                label: "Fee / Net",
                render: (r) => `${r.fee_amount} / ${r.net_amount}`,
              },
              {
                label: "Status",
                render: (r) => <Badge tone="good">{r.status}</Badge>,
              },
            ]}
          />
        </div>
      )}
    </section>
  );
}

export function ZapierMakePackCard() {
  const b = useBusiness();
  const packQ = useQuery({
    queryKey: [...keys.business(b.id), "zapier-make-pack"],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/developer/zapier-make-pack", {
          signal,
          params: { path: { business_id: b.id } },
        }),
      ),
  });

  const downloadJson = (filename: string, obj: unknown) => {
    const blob = new Blob([JSON.stringify(obj, null, 2)], {
      type: "application/json",
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  const pack = packQ.data as
    | {
        api_base_url?: string;
        zapier_app_definition?: unknown;
        make_blueprint?: unknown;
      }
    | undefined;

  return (
    <section className="panel" aria-label="Zapier and Make integration pack">
      <h2 style={{ margin: 0 }}>Zapier & Make.com Action Pack</h2>
      <p className="muted" style={{ margin: "4px 0 12px" }}>
        Connect no-code automations to your books using your scoped{" "}
        <code>lp_pat_</code> tokens and triggers (
        <code>/public/v1/invoices</code>, <code>/public/v1/contacts</code>,{" "}
        <code>/public/v1/drafts</code>).
      </p>
      {pack?.api_base_url && (
        <p className="muted" style={{ fontSize: "0.85rem" }}>
          Public API Base: <code>{pack.api_base_url}</code>
        </p>
      )}
      <div
        style={{
          display: "flex",
          gap: "8px",
          flexWrap: "wrap",
          marginTop: "10px",
        }}
      >
        <Button
          type="button"
          variant="ghost"
          disabled={!pack?.zapier_app_definition}
          onClick={() =>
            downloadJson("balanc-zapier-app.json", pack?.zapier_app_definition)
          }
        >
          <Download size={14} /> Download Zapier App JSON
        </Button>
        <Button
          type="button"
          variant="ghost"
          disabled={!pack?.make_blueprint}
          onClick={() =>
            downloadJson("balanc-make-blueprint.json", pack?.make_blueprint)
          }
        >
          <Download size={14} /> Download Make.com Blueprint
        </Button>
      </div>
    </section>
  );
}
