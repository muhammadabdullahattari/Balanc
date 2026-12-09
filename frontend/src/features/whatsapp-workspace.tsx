import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { MessageSquare, Send, Smartphone, Sparkles } from "lucide-react";
import { api, keys, queryClient, result } from "../api/runtime";
import {
  Badge,
  Button,
  Empty,
  ErrorNotice,
  Field,
  Table,
  plural,
} from "../components/ui";
import { useBusiness } from "./context";

interface WhatsAppStatus {
  webhook_url: string;
  verify_token_configured: boolean;
  app_secret_configured: boolean;
  cloud_token_configured: boolean;
  mode: string;
  binding_count: number;
}

interface WhatsAppBinding {
  id: string;
  user_email?: string;
  phone_e164: string;
  display_name: string;
  locale: string;
  weekly_digest_enabled: boolean;
  active: boolean;
  last_inbound_at: string | null;
}

interface WhatsAppMessage {
  id: string;
  direction: string;
  from_phone: string;
  to_phone: string;
  message_type: string;
  body_text: string;
  intent: string;
  status: string;
  reply_text: string;
  created_at: string;
}

export function WhatsAppTwoWayPanel() {
  const b = useBusiness();
  const path = { business_id: b.id };

  // Start empty: a pre-filled sample number was easy to save by mistake.
  const [phone, setPhone] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [locale, setLocale] = useState<"en" | "ur" | "ur-Latn">("en");
  const [weeklyDigest, setWeeklyDigest] = useState(true);

  const [simPhone, setSimPhone] = useState("");
  const [simType, setSimType] = useState<"text" | "document">("text");
  const [simBody, setSimBody] = useState("BALANCE");
  const [simFilename, setSimFilename] = useState("meezan-receipt.pdf");
  const [simOutput, setSimOutput] = useState<string>("");

  const statusQ = useQuery({
    queryKey: [...keys.business(b.id), "wa-2way-status"],
    queryFn: async ({ signal }) =>
      (await result(
        api.GET("/api/v1/businesses/{business_id}/whatsapp/status", {
          signal,
          params: { path },
        }),
      )) as unknown as WhatsAppStatus,
  });

  const bindingsQ = useQuery({
    queryKey: [...keys.business(b.id), "wa-2way-bindings"],
    queryFn: async ({ signal }) =>
      (await result(
        api.GET("/api/v1/businesses/{business_id}/whatsapp/bindings", {
          signal,
          params: { path },
        }),
      )) as unknown as { items: WhatsAppBinding[] },
  });

  const messagesQ = useQuery({
    queryKey: [...keys.business(b.id), "wa-2way-messages"],
    queryFn: async ({ signal }) =>
      (await result(
        api.GET("/api/v1/businesses/{business_id}/whatsapp/messages", {
          signal,
          params: { path, query: { limit: 30 } },
        }),
      )) as unknown as { items: WhatsAppMessage[] },
  });

  const addBinding = useMutation({
    mutationFn: () =>
      result(
        api.POST("/api/v1/businesses/{business_id}/whatsapp/bindings", {
          params: { path },
          body: {
            phone_e164: phone,
            display_name: displayName.trim() || "Owner WhatsApp",
            phone_number_id: "",
            locale,
            weekly_digest_enabled: weeklyDigest,
            digest_day_of_week: 1,
          },
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(b.id), "wa-2way-bindings"],
      });
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(b.id), "wa-2way-status"],
      });
    },
  });

  const sendDigestNow = useMutation({
    mutationFn: () =>
      result(
        api.POST("/api/v1/businesses/{business_id}/whatsapp/send-digest-now", {
          params: { path },
        }),
      ),
    onSuccess: (res) => {
      const r = res as unknown as {
        dispatched?: number;
        recipients?: {
          phone_e164?: string;
          delivery?: { mode?: string; note?: string; text_fallback_reason?: string };
        }[];
      };
      const lines = (r.recipients || []).map((rec) => {
        const mode = rec.delivery?.mode || "unknown";
        const note = rec.delivery?.note || rec.delivery?.text_fallback_reason || "";
        return `${rec.phone_e164 || "recipient"}: ${mode}${note ? ` (${note})` : ""}`;
      });
      setSimOutput(
        [
          `Weekly cash-flow digest sent to ${plural(r.dispatched, "bound number")}.`,
          ...lines,
        ].join("\n"),
      );
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(b.id), "wa-2way-messages"],
      });
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(b.id), "source-drafts"],
      });
    },
  });

  const simulateInbound = useMutation({
    mutationFn: () =>
      result(
        api.POST("/api/v1/businesses/{business_id}/whatsapp/simulate-inbound", {
          params: { path },
          body: {
            from_phone: simPhone.trim() || bindings[0]?.phone_e164 || "",
            message_type: simType,
            body_text: simBody,
            filename: simType === "document" ? simFilename : "",
            media_base64: "",
            media_mime: "application/pdf",
          },
        }),
      ),
    onSuccess: (res) => {
      const r = res as unknown as { intent?: string; reply_text?: string };
      setSimOutput(
        `[${r.intent || "processed"}] ${r.reply_text || "Handled successfully."}`,
      );
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(b.id), "wa-2way-messages"],
      });
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(b.id), "source-drafts"],
      });
    },
  });

  const bindings = Array.isArray(bindingsQ.data?.items)
    ? bindingsQ.data.items.filter((i) => typeof i.phone_e164 === "string")
    : [];
  const messages = Array.isArray(messagesQ.data?.items)
    ? messagesQ.data.items.filter((m) => typeof m.direction === "string")
    : [];

  return (
    <section
      className="panel"
      style={{ marginBottom: "18px" }}
      aria-label="Two-way WhatsApp bookkeeping"
    >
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
            <MessageSquare size={18} /> 2-Way WhatsApp Bookkeeping
          </h2>
          <p className="muted" style={{ margin: "4px 0 0" }}>
            Ask LangGraph AI anything about your live books (profit, cash,
            overdue invoices, bills), create reviewable draft invoices/bills by
            text or receipt photo, approve payment runs with 2FA, and receive
            weekly English or Urdu digests.
          </p>
        </div>
        <Badge tone={statusQ.data?.mode === "live" ? "good" : "warning"}>
          {statusQ.data?.mode === "live" ? "Meta Cloud Live" : "Test Mode"}
        </Badge>
      </div>

      {statusQ.data?.webhook_url && (
        <p className="muted" style={{ fontSize: "0.85rem", marginTop: "10px" }}>
          Meta Webhook Callback URL: <code>{statusQ.data.webhook_url}</code> ·
          Verify token:{" "}
          <strong>
            {statusQ.data.verify_token_configured ? "Configured" : "Test mode"}
          </strong>{" "}
          · HMAC Secret:{" "}
          <strong>
            {statusQ.data.app_secret_configured ? "Configured" : "Test mode"}
          </strong>
        </p>
      )}

      <ErrorNotice
        error={
          statusQ.error ||
          bindingsQ.error ||
          messagesQ.error ||
          addBinding.error ||
          sendDigestNow.error ||
          simulateInbound.error
        }
      />

      <div
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(280px, 1fr))",
          gap: "16px",
          marginTop: "14px",
        }}
      >
        <form
          onSubmit={(e) => {
            e.preventDefault();
            addBinding.mutate();
          }}
          style={{
            padding: "14px",
            border: "1px solid var(--border)",
            borderRadius: "8px",
          }}
        >
          <h3
            style={{
              marginTop: 0,
              display: "flex",
              alignItems: "center",
              gap: "6px",
            }}
          >
            <Smartphone size={16} /> Bind Phone & Weekly Digest
          </h3>
          <Field label="WhatsApp Number (international format)">
            <input
              value={phone}
              onChange={(e) => setPhone(e.target.value)}
              placeholder="+923001234567"
              inputMode="tel"
              autoComplete="tel"
              pattern="\+[1-9][0-9]{7,14}"
              title="Use the international format, for example +923001234567"
              required
            />
          </Field>
          <Field label="Label">
            <input
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
              placeholder="Owner WhatsApp"
            />
          </Field>
          <Field label="Digest & Reply Language">
            <select
              value={locale}
              onChange={(e) =>
                setLocale(e.target.value as "en" | "ur" | "ur-Latn")
              }
            >
              <option value="en">English</option>
              <option value="ur-Latn">Roman Urdu</option>
              <option value="ur">اردو (Urdu)</option>
            </select>
          </Field>
          <label
            className="checkbox"
            style={{ display: "block", marginBottom: "10px" }}
          >
            <input
              type="checkbox"
              checked={weeklyDigest}
              onChange={(e) => setWeeklyDigest(e.target.checked)}
            />{" "}
            Send weekly Monday cash-flow digest
          </label>
          <div style={{ display: "flex", gap: "8px", flexWrap: "wrap" }}>
            <Button type="submit" busy={addBinding.isPending}>
              Save binding
            </Button>
            <Button
              type="button"
              variant="ghost"
              busy={sendDigestNow.isPending}
              onClick={() => sendDigestNow.mutate()}
            >
              <Send size={14} /> Send digest now
            </Button>
          </div>
        </form>

        <form
          onSubmit={(e) => {
            e.preventDefault();
            simulateInbound.mutate();
          }}
          style={{
            padding: "14px",
            border: "1px solid var(--border)",
            borderRadius: "8px",
          }}
        >
          <h3
            style={{
              marginTop: 0,
              display: "flex",
              alignItems: "center",
              gap: "6px",
            }}
          >
            <Sparkles size={16} /> 2-Way Message Simulator
          </h3>
          <Field
            label="Sender Phone"
            hint="Leave empty to use your first bound number."
          >
            <input
              value={simPhone}
              onChange={(e) => setSimPhone(e.target.value)}
              placeholder={bindings[0]?.phone_e164 || "+923001234567"}
              inputMode="tel"
              required={bindings.length === 0}
            />
          </Field>
          <Field label="Message Type">
            <select
              value={simType}
              onChange={(e) =>
                setSimType(e.target.value as "text" | "document")
              }
            >
              <option value="text">Text Command / Clarification Reply</option>
              <option value="document">Forwarded Receipt PDF / Photo</option>
            </select>
          </Field>
          {simType === "document" && (
            <Field label="Receipt Filename">
              <input
                value={simFilename}
                onChange={(e) => setSimFilename(e.target.value)}
              />
            </Field>
          )}
          <Field
            label={
              simType === "document"
                ? "Caption (Vendor & Amount)"
                : "Message Text"
            }
          >
            <input
              value={simBody}
              onChange={(e) => setSimBody(e.target.value)}
              placeholder="BALANCE | APPROVE 123456 | Paid for office internet"
            />
          </Field>
          <div
            style={{
              display: "flex",
              gap: "6px",
              flexWrap: "wrap",
              marginBottom: "10px",
            }}
          >
            <Button
              type="button"
              variant="ghost"
              onClick={() => {
                setSimType("text");
                setSimBody("What was the net profit this year?");
              }}
            >
              Try AI Question
            </Button>
            <Button
              type="button"
              variant="ghost"
              onClick={() => {
                setSimType("text");
                setSimBody("BALANCE");
              }}
            >
              Try BALANCE
            </Button>
            <Button
              type="button"
              variant="ghost"
              onClick={() => {
                setSimType("text");
                setSimBody(
                  "Create draft invoice for LedgerPilot Test Customer LLC for 25000 consulting",
                );
              }}
            >
              Try Draft Invoice
            </Button>
            <Button
              type="button"
              variant="ghost"
              onClick={() => {
                setSimType("document");
                setSimFilename("lahore-supplies-receipt.pdf");
                setSimBody("Lahore Supplies - PKR 14500.00");
              }}
            >
              Try Receipt → Draft
            </Button>
            <Button
              type="button"
              variant="ghost"
              onClick={() => {
                setSimType("text");
                setSimBody(
                  "NOTE This payment was for March office electricity bill",
                );
              }}
            >
              Try Clarification Note
            </Button>
          </div>
          <Button type="submit" busy={simulateInbound.isPending}>
            Simulate inbound WhatsApp
          </Button>
          {simOutput && (
            <p
              className="notice"
              role="status"
              style={{ marginTop: "10px", whiteSpace: "pre-line" }}
            >
              {simOutput}
            </p>
          )}
        </form>
      </div>

      {bindings.length > 0 && (
        <div style={{ marginTop: "16px" }}>
          <Table
            caption="Bound WhatsApp numbers"
            rows={bindings}
            rowKey={(r) => r.id}
            columns={[
              { label: "Phone", render: (r) => r.phone_e164 },
              {
                label: "Name",
                render: (r) => r.display_name || r.user_email || "Member",
              },
              { label: "Language", render: (r) => <Badge>{r.locale}</Badge> },
              {
                label: "Weekly Digest",
                render: (r) => (
                  <Badge tone={r.weekly_digest_enabled ? "good" : "warning"}>
                    {r.weekly_digest_enabled ? "Enabled" : "Off"}
                  </Badge>
                ),
              },
            ]}
          />
        </div>
      )}

      <div style={{ marginTop: "16px" }}>
        {messages.length > 0 ? (
          <Table
            caption="Recent 2-way WhatsApp activity"
            rows={messages}
            rowKey={(r) => r.id}
            columns={[
              {
                label: "Direction",
                render: (r) => (
                  <Badge tone={r.direction === "inbound" ? "warning" : "good"}>
                    {r.direction}
                  </Badge>
                ),
              },
              { label: "Intent", render: (r) => r.intent },
              {
                label: "Message",
                render: (r) => (r.body_text || r.message_type).slice(0, 90),
              },
              { label: "Status", render: (r) => <Badge>{r.status}</Badge> },
            ]}
          />
        ) : (
          <Empty title="No 2-way WhatsApp messages yet.">
            Bind your phone number above or run the sandbox simulator to test
            receipts and replies.
          </Empty>
        )}
      </div>
    </section>
  );
}
