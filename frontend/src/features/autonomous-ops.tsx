import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api, result } from "../api/runtime";
import { BellRing, Mail, ShieldCheck, Wand2 } from "lucide-react";
import {
  Badge,
  Button,
  ErrorNotice,
  Field,
  PageHeading,
  SectionTabs,
  humanize,
} from "../components/ui";
import { useBusiness } from "./context";

type TabId = "schedules" | "close" | "chasing" | "connectors" | "controls";

export function AutonomousOffice() {
  const { id } = useBusiness();
  const [tab, setTab] = useState<TabId>("schedules");
  const [merchantInput, setMerchantInput] = useState("AMZN MKTP US*2K4");
  const [merchantOutput, setMerchantOutput] = useState<string | null>(null);
  const [chaseEmail, setChaseEmail] = useState("");
  const [chaseEntityId, setChaseEntityId] = useState("");
  const [chaseSummary, setChaseSummary] = useState("Office supplies charge");
  const [chaseOutput, setChaseOutput] = useState<string | null>(null);
  const [vapidPublicKey, setVapidPublicKey] = useState<string | null>(null);
  const [taxIdInput, setTaxIdInput] = useState("12-3456789");
  const [taxIdOutput, setTaxIdOutput] = useState<string | null>(null);

  const schedulesQuery = useQuery({
    queryKey: ["autonomous-schedules", id],
    queryFn: async () =>
      (await result(
        api.GET("/api/v1/businesses/{business_id}/autonomous/schedules", {
          params: { path: { business_id: id } },
        }),
      )) as {
        items: Array<{
          id: string;
          job_kind: string;
          cron_expression: string;
          enabled: boolean;
        }>;
      },
  });

  const policiesQuery = useQuery({
    queryKey: ["autonomous-policies", id],
    queryFn: async () =>
      (await result(
        api.GET(
          "/api/v1/businesses/{business_id}/autonomous/auto-post-policies",
          {
            params: { path: { business_id: id } },
          },
        ),
      )) as {
        items: Array<{
          job_kind: string;
          enabled: boolean;
          max_amount: string;
        }>;
      },
  });

  const accrualsQuery = useQuery({
    queryKey: ["autonomous-accruals", id],
    queryFn: async () =>
      (await result(
        api.GET("/api/v1/businesses/{business_id}/autonomous/accruals", {
          params: { path: { business_id: id } },
        }),
      )) as {
        items: Array<{
          id: string;
          description: string;
          amount: string;
          status: string;
        }>;
      },
  });

  const normalizeMerchantMut = useMutation({
    mutationFn: async () =>
      (await result(
        api.POST(
          "/api/v1/businesses/{business_id}/banking/merchants/normalize",
          {
            params: { path: { business_id: id } },
            body: {
              raw_descriptor: merchantInput,
              amount: "-125.00",
              use_llm: false,
            },
          },
        ),
      )) as {
        normalized_name: string;
        business_category: string;
        confidence: string;
      },
    onSuccess: (data) => {
      setMerchantOutput(
        `${data.normalized_name} — ${data.business_category} (${Math.round(Number(data.confidence) * 100)}% confidence)`,
      );
    },
  });

  const reviewQueueQuery = useQuery({
    queryKey: ["autonomous-chase-targets", id],
    queryFn: async () =>
      (await result(
        api.GET("/api/v1/businesses/{business_id}/review-queue", {
          params: { path: { business_id: id } },
        }),
      )) as {
        items: Array<{
          bank_row_id: string;
          posted_date: string;
          merchant_name: string;
          amount: string;
        }>;
      },
  });

  const sendChaseMut = useMutation({
    mutationFn: async () => {
      const selectedId =
        chaseEntityId || reviewQueueQuery.data?.items?.[0]?.bank_row_id || "";
      return (await result(
        api.POST("/api/v1/businesses/{business_id}/autonomous/chasing", {
          params: { path: { business_id: id } },
          body: {
            recipient_email: chaseEmail,
            target_entity_type: "bank_transaction",
            target_entity_id: selectedId,
            channel: "email",
            transaction_summary: chaseSummary,
          },
        }),
      )) as {
        recipient_contact: string;
        attempt_number: number;
        status: string;
      };
    },
    onSuccess: (data) => {
      setChaseOutput(
        `Email reminder sent to ${data.recipient_contact} (attempt ${data.attempt_number}, status: ${data.status}).`,
      );
      setChaseEmail("");
    },
  });

  const generateAlertKeysMut = useMutation({
    mutationFn: async () =>
      (await result(
        api.POST(
          "/api/v1/businesses/{business_id}/notifications/vapid/generate",
          {
            params: { path: { business_id: id } },
          },
        ),
      )) as { public_key: string },
    onSuccess: (data) => {
      setVapidPublicKey(data.public_key);
    },
  });

  const validateTaxMut = useMutation({
    mutationFn: async () =>
      (await result(
        api.POST(
          "/api/v1/businesses/{business_id}/fraud-sentinel/validate-tax-id",
          {
            params: { path: { business_id: id } },
            body: {
              tax_id: taxIdInput,
              country_code: "US",
              check_eu_vies_online: false,
            },
          },
        ),
      )) as { status: string; detail: string },
    onSuccess: (data) => {
      setTaxIdOutput(`${data.status}: ${data.detail}`);
    },
  });

  const tabs: ReadonlyArray<readonly [TabId, string]> = [
    ["schedules", "Schedules & Auto-Post"],
    ["close", "Accruals & Amortization"],
    ["chasing", "Receipt Chasing"],
    ["connectors", "Merchant Cleanup"],
    ["controls", "Fraud & Owner Alerts"],
  ];
  const schedules = schedulesQuery.data?.items ?? [];
  const policies = policiesQuery.data?.items ?? [];
  const accruals = accrualsQuery.data?.items ?? [];
  const chaseTargets = reviewQueueQuery.data?.items ?? [];
  const chaseTarget = chaseEntityId || chaseTargets[0]?.bank_row_id || "";

  return (
    <>
      <PageHeading
        eyebrow="AUTOMATION"
        title="Autonomous Finance Office"
        description="Manage scheduled close routines, approval caps, email receipt chasing and fraud alerts."
      />
      <SectionTabs
        id="autonomous"
        label="Autonomous office areas"
        items={tabs}
        value={tab}
        onChange={(next) => setTab(next as TabId)}
      />
      <div
        id="autonomous-panel"
        role="tabpanel"
        aria-labelledby={`autonomous-${tab}`}
        className="tab-panel"
      >
        {tab === "schedules" ? (
          <div className="card-grid">
            <section className="panel panel-pad">
              <h2>Scheduled jobs</h2>
              <p className="muted">Recurring close and monitoring tasks.</p>
              {schedules.length === 0 ? (
                <p className="empty-line">No schedules configured yet.</p>
              ) : (
                <ul className="item-list">
                  {schedules.map((j) => (
                    <li key={j.id}>
                      <span>{humanize(j.job_kind)}</span>
                      <Badge tone={j.enabled ? "good" : "warning"}>
                        {j.enabled ? "Active" : "Paused"}
                      </Badge>
                    </li>
                  ))}
                </ul>
              )}
            </section>
            <section className="panel panel-pad">
              <h2>Auto-post safeguards</h2>
              <p className="muted">
                Off by default; owner approval is required.
              </p>
              {policies.length === 0 ? (
                <p className="empty-line">
                  All automated postings currently require human approval.
                </p>
              ) : (
                <ul className="item-list">
                  {policies.map((p) => (
                    <li key={p.job_kind}>
                      <span>{humanize(p.job_kind)}</span>
                      <span className="mono">Cap: {p.max_amount}</span>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </div>
        ) : null}

        {tab === "close" ? (
          <section className="panel panel-pad">
            <h2>Month-end accrual candidates</h2>
            {accruals.length === 0 ? (
              <p className="empty-line">No pending month-end accruals found.</p>
            ) : (
              <ul className="item-list">
                {accruals.map((a) => (
                  <li key={a.id}>
                    <span>{a.description}</span>
                    <strong className="mono">{a.amount}</strong>
                  </li>
                ))}
              </ul>
            )}
          </section>
        ) : null}

        {tab === "chasing" ? (
          <section className="panel panel-pad narrow-panel">
            <h2>Email receipt chasing</h2>
            <p className="muted">
              Send an email reminder asking your teammate to reply with the
              missing receipt attached.
            </p>
            <Field label="Bank transaction to chase">
              <select
                value={chaseTarget}
                onChange={(e) => setChaseEntityId(e.target.value)}
              >
                {chaseTargets.length === 0 ? (
                  <option value="">
                    No unmatched bank transactions available
                  </option>
                ) : (
                  chaseTargets.map((row) => (
                    <option key={row.bank_row_id} value={row.bank_row_id}>
                      {row.posted_date} — {row.merchant_name} ({row.amount})
                    </option>
                  ))
                )}
              </select>
            </Field>
            <div className="form-grid">
              <Field label="Teammate’s email">
                <input
                  type="email"
                  value={chaseEmail}
                  onChange={(e) => setChaseEmail(e.target.value)}
                  placeholder="teammate@company.com"
                />
              </Field>
              <Field label="What the charge was">
                <input
                  type="text"
                  value={chaseSummary}
                  onChange={(e) => setChaseSummary(e.target.value)}
                  placeholder="Transaction summary"
                />
              </Field>
            </div>
            <ErrorNotice error={sendChaseMut.error} />
            {chaseOutput ? (
              <p className="success-text" role="status">
                {chaseOutput}
              </p>
            ) : null}
            <div className="actions">
              <Button
                type="button"
                busy={sendChaseMut.isPending}
                disabled={!chaseEmail.includes("@") || !chaseTarget}
                onClick={() => sendChaseMut.mutate()}
              >
                <Mail size={16} />
                Send email reminder
              </Button>
            </div>
          </section>
        ) : null}

        {tab === "connectors" ? (
          <section className="panel panel-pad narrow-panel">
            <h2>Merchant name & category cleanup</h2>
            <p className="muted">
              Turn a raw bank descriptor into a clean merchant name and a
              suggested category.
            </p>
            <Field label="Bank descriptor">
              <input
                type="text"
                className="mono"
                value={merchantInput}
                onChange={(e) => setMerchantInput(e.target.value)}
              />
            </Field>
            <ErrorNotice error={normalizeMerchantMut.error} />
            {merchantOutput ? (
              <p className="success-text" role="status">
                {merchantOutput}
              </p>
            ) : null}
            <div className="actions">
              <Button
                type="button"
                busy={normalizeMerchantMut.isPending}
                onClick={() => normalizeMerchantMut.mutate()}
              >
                <Wand2 size={16} />
                Clean up merchant
              </Button>
            </div>
          </section>
        ) : null}

        {tab === "controls" ? (
          <div className="card-grid">
            <section className="panel panel-pad">
              <h2>Owner phone alerts</h2>
              <p className="muted">
                Generate browser push keys for instant alerts about high-risk
                supplier payments.
              </p>
              <ErrorNotice error={generateAlertKeysMut.error} />
              {vapidPublicKey ? (
                <p className="code-block">
                  Push public key ready: {vapidPublicKey.slice(0, 32)}…
                </p>
              ) : null}
              <div className="actions">
                <Button
                  type="button"
                  busy={generateAlertKeysMut.isPending}
                  onClick={() => generateAlertKeysMut.mutate()}
                >
                  <BellRing size={16} />
                  Generate alert keys
                </Button>
              </div>
            </section>
            <section className="panel panel-pad">
              <h2>Supplier tax ID check</h2>
              <p className="muted">
                Check a supplier’s tax ID format before you pay them.
              </p>
              <Field label="Tax ID">
                <input
                  type="text"
                  value={taxIdInput}
                  onChange={(e) => setTaxIdInput(e.target.value)}
                  placeholder="12-3456789"
                />
              </Field>
              <ErrorNotice error={validateTaxMut.error} />
              {taxIdOutput ? <p role="status">{taxIdOutput}</p> : null}
              <div className="actions">
                <Button
                  type="button"
                  variant="secondary"
                  busy={validateTaxMut.isPending}
                  onClick={() => validateTaxMut.mutate()}
                >
                  <ShieldCheck size={16} />
                  Verify tax ID
                </Button>
              </div>
            </section>
          </div>
        ) : null}
      </div>
    </>
  );
}
