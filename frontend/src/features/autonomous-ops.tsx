import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api, keys, queryClient, result } from "../api/runtime";
import { BellRing, Mail, ShieldCheck, Wand2 } from "lucide-react";
import {
  Badge,
  Button,
  ErrorNotice,
  Field,
  PageHeading,
  SectionTabs,
  humanize,
  plural,
} from "../components/ui";
import { useBusiness } from "./context";

type TabId = "schedules" | "close" | "chasing" | "connectors" | "controls";

export function AutonomousOffice() {
  const { id, currency } = useBusiness();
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
  const [closeDate, setCloseDate] = useState(() =>
    new Date().toISOString().slice(0, 10),
  );
  const [closeNotice, setCloseNotice] = useState<string | null>(null);
  const [amortAmount, setAmortAmount] = useState("1200.00");
  const [amortStart, setAmortStart] = useState(() =>
    new Date().toISOString().slice(0, 10),
  );
  const [amortEnd, setAmortEnd] = useState(() => {
    const d = new Date();
    d.setMonth(d.getMonth() + 11);
    return d.toISOString().slice(0, 10);
  });
  const [amortType, setAmortType] = useState<
    "prepaid_expense" | "deferred_revenue"
  >("prepaid_expense");

  const schedulesQuery = useQuery({
    queryKey: [...keys.business(id), "autonomous-schedules"],
    queryFn: async ({ signal }) =>
      (await result(
        api.GET("/api/v1/businesses/{business_id}/autonomous/schedules", {
          signal,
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
    queryKey: [...keys.business(id), "autonomous-policies"],
    queryFn: async ({ signal }) =>
      (await result(
        api.GET(
          "/api/v1/businesses/{business_id}/autonomous/auto-post-policies",
          {
            signal,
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
    queryKey: [...keys.business(id), "autonomous-accruals"],
    queryFn: async ({ signal }) =>
      (await result(
        api.GET("/api/v1/businesses/{business_id}/autonomous/accruals", {
          signal,
          params: { path: { business_id: id } },
        }),
      )) as {
        items: Array<{
          id: string;
          description: string;
          amount: string;
          status: string;
          period_end?: string;
          reverses_on?: string;
          accrual_journal_id?: string | null;
        }>;
      },
  });

  const amortizationQuery = useQuery({
    queryKey: [...keys.business(id), "autonomous-amortization"],
    queryFn: async ({ signal }) =>
      (await result(
        api.GET("/api/v1/businesses/{business_id}/autonomous/amortization", {
          signal,
          params: { path: { business_id: id } },
        }),
      )) as {
        items: Array<{
          id: string;
          schedule_type: string;
          total_amount: string;
          recognized_amount: string;
          remaining_amount: string;
          periods_posted: number;
          periods_total: number;
          status: string;
        }>;
      },
  });

  const scanAccrualsMut = useMutation({
    mutationFn: async () =>
      (await result(
        api.POST("/api/v1/businesses/{business_id}/autonomous/accruals/scan", {
          params: { path: { business_id: id } },
          body: { period_end: closeDate },
        }),
      )) as { staged_count: number },
    onSuccess: (data) => {
      setCloseNotice(
        `Scanned month-end accruals: ${plural(data.staged_count, "new item")} staged.`,
      );
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(id), "autonomous-accruals"],
      });
    },
  });

  const approveAccrualMut = useMutation({
    mutationFn: async (candidateId: string) => {
      const current = await result(
        api.GET("/api/v1/businesses/{business_id}", {
          params: { path: { business_id: id } },
        }),
      );
      return (await result(
        api.POST(
          "/api/v1/businesses/{business_id}/autonomous/accruals/{candidate_id}/approve",
          {
            params: { path: { business_id: id, candidate_id: candidateId } },
            body: {
              expected_version: current.version,
              idempotency_key: crypto.randomUUID(),
            },
          },
        ),
      )) as { id: string; status: string };
    },
    onSuccess: () => {
      setCloseNotice("Accrual approved and posted to the general ledger.");
      void queryClient.invalidateQueries({
        queryKey: keys.business(id),
      });
    },
  });

  const reverseAccrualsMut = useMutation({
    mutationFn: async () =>
      (await result(
        api.POST(
          "/api/v1/businesses/{business_id}/autonomous/accruals/reverse-due",
          {
            params: { path: { business_id: id } },
            body: { as_of: closeDate },
          },
        ),
      )) as { reversed_count: number },
    onSuccess: (data) => {
      setCloseNotice(
        `Posted ${plural(data.reversed_count, "due accrual reversal journal")}.`,
      );
      void queryClient.invalidateQueries({
        queryKey: keys.business(id),
      });
    },
  });

  const createAmortMut = useMutation({
    mutationFn: async () =>
      (await result(
        api.POST("/api/v1/businesses/{business_id}/autonomous/amortization", {
          params: { path: { business_id: id } },
          body: {
            schedule_type: amortType,
            total_amount: amortAmount,
            start_date: amortStart,
            end_date: amortEnd,
            currency,
          },
        }),
      )) as { id: string; installment_count: number },
    onSuccess: (data) => {
      setCloseNotice(
        `Created amortization schedule (${plural(data.installment_count, "monthly period")}).`,
      );
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(id), "autonomous-amortization"],
      });
    },
  });

  const runAmortMut = useMutation({
    mutationFn: async () =>
      (await result(
        api.POST(
          "/api/v1/businesses/{business_id}/autonomous/amortization/run",
          {
            params: { path: { business_id: id } },
            body: { as_of: closeDate },
          },
        ),
      )) as { posted_count: number },
    onSuccess: (data) => {
      setCloseNotice(
        `Posted ${plural(data.posted_count, "due amortization recognition journal")}.`,
      );
      void queryClient.invalidateQueries({
        queryKey: keys.business(id),
      });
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
    queryKey: [...keys.business(id), "autonomous-chase-targets"],
    queryFn: async ({ signal }) =>
      (await result(
        api.GET("/api/v1/businesses/{business_id}/review-queue", {
          signal,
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
  const amortizations = amortizationQuery.data?.items ?? [];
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
        data-help-id="autonomous-office-panel"
      >
        {tab === "schedules" ? (
          <div className="card-grid">
            <section className="panel panel-pad">
              <h2>Scheduled jobs</h2>
              <p className="muted">Recurring close and monitoring tasks.</p>
              <ErrorNotice error={schedulesQuery.error} />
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
              <ErrorNotice error={policiesQuery.error} />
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
          <div className="stack">
            <section className="panel panel-pad">
              <h2>Month-end accruals &amp; reversals</h2>
              <p className="muted">
                Scan unbilled orders and recurring supplier bills, post approved
                accruals directly to the ledger, and reverse them on the next
                month’s opening date.
              </p>
              <div className="form-grid" style={{ marginBottom: "12px" }}>
                <Field label="As-of / period-end date">
                  <input
                    type="date"
                    value={closeDate}
                    onChange={(e) => setCloseDate(e.target.value)}
                  />
                </Field>
              </div>
              <div className="actions" style={{ marginBottom: "12px" }}>
                <Button
                  type="button"
                  busy={scanAccrualsMut.isPending}
                  onClick={() => scanAccrualsMut.mutate()}
                >
                  Scan accruals
                </Button>
                <Button
                  type="button"
                  variant="secondary"
                  busy={reverseAccrualsMut.isPending}
                  onClick={() => reverseAccrualsMut.mutate()}
                >
                  Post due reversals
                </Button>
              </div>
              <ErrorNotice
                error={
                  accrualsQuery.error ||
                  scanAccrualsMut.error ||
                  approveAccrualMut.error ||
                  reverseAccrualsMut.error
                }
              />
              {closeNotice ? (
                <p className="success-text" role="status">
                  {closeNotice}
                </p>
              ) : null}
              {accruals.length === 0 ? (
                <p className="empty-line">
                  No pending month-end accruals found.
                </p>
              ) : (
                <ul className="item-list">
                  {accruals.map((a) => (
                    <li key={a.id}>
                      <span>{a.description}</span>
                      <span
                        style={{
                          display: "flex",
                          alignItems: "center",
                          gap: "10px",
                        }}
                      >
                        <strong className="mono">{a.amount}</strong>
                        <Badge
                          tone={
                            a.status === "posted" || a.status === "reversed"
                              ? "good"
                              : "warning"
                          }
                        >
                          {humanize(a.status)}
                        </Badge>
                        {a.status === "candidate" ? (
                          <Button
                            type="button"
                            variant="secondary"
                            busy={approveAccrualMut.isPending}
                            onClick={() => approveAccrualMut.mutate(a.id)}
                          >
                            Approve &amp; post
                          </Button>
                        ) : null}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </section>

            <section className="panel panel-pad">
              <h2>Amortization schedules</h2>
              <p className="muted">
                Spread prepaid expenses or deferred revenue across monthly
                periods and post due recognition entries to the general ledger.
              </p>
              <div className="form-grid" style={{ marginBottom: "12px" }}>
                <Field label="Schedule type">
                  <select
                    value={amortType}
                    onChange={(e) =>
                      setAmortType(
                        e.target.value as
                          "prepaid_expense" | "deferred_revenue",
                      )
                    }
                  >
                    <option value="prepaid_expense">Prepaid expense</option>
                    <option value="deferred_revenue">Deferred revenue</option>
                  </select>
                </Field>
                <Field label="Total amount">
                  <input
                    type="text"
                    value={amortAmount}
                    onChange={(e) => setAmortAmount(e.target.value)}
                  />
                </Field>
                <Field label="Start date">
                  <input
                    type="date"
                    value={amortStart}
                    onChange={(e) => setAmortStart(e.target.value)}
                  />
                </Field>
                <Field label="End date">
                  <input
                    type="date"
                    value={amortEnd}
                    onChange={(e) => setAmortEnd(e.target.value)}
                  />
                </Field>
              </div>
              <div className="actions" style={{ marginBottom: "12px" }}>
                <Button
                  type="button"
                  busy={createAmortMut.isPending}
                  onClick={() => createAmortMut.mutate()}
                >
                  Create schedule
                </Button>
                <Button
                  type="button"
                  variant="secondary"
                  busy={runAmortMut.isPending}
                  onClick={() => runAmortMut.mutate()}
                >
                  Recognize due periods
                </Button>
              </div>
              <ErrorNotice
                error={
                  amortizationQuery.error ||
                  createAmortMut.error ||
                  runAmortMut.error
                }
              />
              {amortizations.length === 0 ? (
                <p className="empty-line">
                  No amortization schedules created yet.
                </p>
              ) : (
                <ul className="item-list">
                  {amortizations.map((s) => (
                    <li key={s.id}>
                      <span>
                        {humanize(s.schedule_type)} ({s.periods_posted}/
                        {s.periods_total} periods)
                      </span>
                      <span
                        style={{
                          display: "flex",
                          alignItems: "center",
                          gap: "10px",
                        }}
                      >
                        <span className="mono">
                          Recognized {s.recognized_amount} / {s.total_amount}
                        </span>
                        <Badge
                          tone={s.status === "COMPLETED" ? "good" : "warning"}
                        >
                          {humanize(s.status)}
                        </Badge>
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </div>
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
            <ErrorNotice error={reviewQueueQuery.error || sendChaseMut.error} />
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
