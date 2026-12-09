import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowRightCircle,
  Download,
  Play,
  Plus,
  ShieldAlert,
  ShieldCheck,
} from "lucide-react";
import { QRCodeSVG } from "qrcode.react";
import { api, keys, queryClient, result } from "../api/runtime";
import { CommentThreadDrawer } from "../components/comment-drawer";
import {
  Badge,
  Button,
  Empty,
  ErrorNotice,
  Field,
  Loading,
  Modal,
  Table,
  money,
} from "../components/ui";
import { today, useBusiness } from "./context";
import type { components } from "../api/generated/schema";

type Account = components["schemas"]["AccountRead"];
type Party = components["schemas"]["PartyRead"];
type TradeDoc = components["schemas"]["DocumentRead"];

type EstimateItem = {
  id: string;
  number: string;
  customer_id: string;
  customer_name: string;
  issue_date: string;
  expiry_date: string;
  status: string;
  currency: string;
  total: string;
  version: number;
  converted_document_id?: string | null;
  converted_draft_id?: string | null;
};

type RecurringItem = {
  id: string;
  name: string;
  customer_name: string;
  cadence: string;
  next_issue_date: string;
  due_days: number;
  currency: string;
  total: string;
  auto_post: boolean;
  auto_email: boolean;
  active: boolean;
  generated_count: number;
};

type FraudAlert = {
  code: string;
  severity: string;
  bill_id: string;
  bill_number: string;
  supplier_name: string;
  amount: string;
  message: string;
};

type PaymentRunItem = {
  id: string;
  name: string;
  scheduled_date: string;
  status: string;
  currency: string;
  total_amount: string;
  bill_count: number;
  risk_summary?: { total_alerts?: number; critical_count?: number };
};

export function EstimatesPanel({
  accounts,
  parties,
}: {
  accounts: Account[];
  parties: Party[];
}) {
  const b = useBusiness();
  const [open, setOpen] = useState(false);
  const [notice, setNotice] = useState("");
  const customers = parties.filter(
    (p) => p.active && p.roles.includes("customer"),
  );
  const incomeAccounts = accounts.filter(
    (a) => a.active && a.kind === "income" && !a.control,
  );
  const arAccounts = accounts.filter((a) => a.active && a.control === "ar");

  const list = useQuery({
    queryKey: [...keys.business(b.id), "estimates"],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/estimates", {
          signal,
          params: { path: { business_id: b.id } },
        }),
      ) as Promise<{ items: EstimateItem[]; count: number }>,
  });

  const refresh = () => {
    void queryClient.invalidateQueries({
      queryKey: [...keys.business(b.id), "estimates"],
    });
    void queryClient.invalidateQueries({ queryKey: keys.business(b.id) });
  };

  const create = useMutation({
    mutationFn: (form: HTMLFormElement) => {
      const fd = new FormData(form);
      return result(
        api.POST("/api/v1/businesses/{business_id}/estimates", {
          params: { path: { business_id: b.id } },
          body: {
            number: String(fd.get("number") || "").trim(),
            customer_id: String(fd.get("customer_id") || ""),
            control_account_id:
              String(fd.get("control_account_id") || "") || null,
            issue_date: String(fd.get("issue_date") || today(b.timezone)),
            expiry_date: String(fd.get("expiry_date") || today(b.timezone)),
            currency: String(fd.get("currency") || b.currency),
            notes: String(fd.get("notes") || ""),
            lines: [
              {
                account_id: String(fd.get("account_id") || ""),
                description: String(fd.get("description") || "Quoted services"),
                amount: String(fd.get("amount") || "0"),
                tax_amount: "0",
              },
            ],
          },
        }),
      );
    },
    onSuccess: () => {
      setOpen(false);
      setNotice("Estimate saved.");
      refresh();
    },
  });

  const convert = useMutation({
    mutationFn: (id: string) =>
      result(
        api.POST(
          "/api/v1/businesses/{business_id}/estimates/{estimate_id}/convert-to-invoice",
          {
            params: { path: { business_id: b.id, estimate_id: id } },
            body: { post_immediately: false },
          },
        ),
      ),
    onSuccess: () => {
      setNotice("Converted to an invoice draft. Open Draft review to post.");
      refresh();
    },
  });

  const items = list.data?.items ?? [];
  return (
    <section className="panel">
      <div className="panel-header">
        <div>
          <h2>Estimates & quotes</h2>
          <p className="muted">
            Send quotes to customers and convert accepted estimates into invoice
            drafts in one click.
          </p>
        </div>
        <Button type="button" onClick={() => setOpen(true)}>
          <Plus size={16} /> New estimate
        </Button>
      </div>
      <ErrorNotice error={list.error || convert.error} />
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}
      {list.isPending ? (
        <Loading />
      ) : items.length === 0 ? (
        <Empty title="No estimates yet">
          Create a customer estimate and convert it straight to an invoice when
          approved.
        </Empty>
      ) : (
        <Table
          caption="Customer estimates"
          rows={items}
          rowKey={(e) => e.id}
          columns={[
            { label: "Number", render: (e) => <strong>{e.number}</strong> },
            { label: "Customer", render: (e) => e.customer_name || "Customer" },
            { label: "Issued", render: (e) => e.issue_date },
            { label: "Expires", render: (e) => e.expiry_date },
            {
              label: "Total",
              align: "right",
              render: (e) => money(e.total, e.currency || b.currency),
            },
            {
              label: "Status",
              render: (e) => (
                <Badge
                  tone={
                    e.status === "converted" || e.status === "accepted"
                      ? "good"
                      : e.status === "declined" || e.status === "expired"
                        ? "danger"
                        : "neutral"
                  }
                >
                  {e.status}
                </Badge>
              ),
            },
            {
              label: "Actions",
              render: (e) => (
                <div style={{ display: "flex", gap: "6px", flexWrap: "wrap" }}>
                  {e.status !== "converted" && (
                    <Button
                      variant="secondary"
                      type="button"
                      busy={convert.isPending}
                      onClick={() => convert.mutate(e.id)}
                    >
                      <ArrowRightCircle size={14} /> Convert to invoice
                    </Button>
                  )}
                  <CommentThreadDrawer
                    resourceKind="estimate"
                    resourceId={e.id}
                    title={`Estimate ${e.number} comments`}
                  />
                </div>
              ),
            },
          ]}
        />
      )}
      <Modal
        open={open}
        title="New customer estimate"
        description="Create a non-posting quote that converts cleanly into an invoice."
        onClose={() => setOpen(false)}
      >
        <ErrorNotice error={create.error} />
        <form
          onSubmit={(e) => {
            e.preventDefault();
            create.mutate(e.currentTarget);
          }}
        >
          <div className="form-grid">
            <Field label="Estimate number">
              <input name="number" required placeholder="EST-2026-001" />
            </Field>
            <Field label="Customer">
              <select name="customer_id" required>
                <option value="">Choose customer</option>
                {customers.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Issue date">
              <input
                type="date"
                name="issue_date"
                defaultValue={today(b.timezone)}
                required
              />
            </Field>
            <Field label="Expiry date">
              <input
                type="date"
                name="expiry_date"
                defaultValue={today(b.timezone)}
                required
              />
            </Field>
            <Field label="Accounts receivable">
              <select name="control_account_id">
                <option value="">Default AR</option>
                {arAccounts.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.code} · {a.name}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Income account">
              <select name="account_id" required>
                <option value="">Choose income account</option>
                {incomeAccounts.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.code} · {a.name}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Description">
              <input
                name="description"
                required
                placeholder="Retainer or scope"
              />
            </Field>
            <Field label={`Amount (${b.currency})`}>
              <input name="amount" required placeholder="1000.00" />
            </Field>
          </div>
          <Field label="Notes">
            <textarea
              name="notes"
              rows={2}
              placeholder="Validity terms or scope"
            />
          </Field>
          <div className="modal-actions">
            <Button
              type="button"
              variant="ghost"
              onClick={() => setOpen(false)}
            >
              Cancel
            </Button>
            <Button type="submit" busy={create.isPending}>
              Save estimate
            </Button>
          </div>
        </form>
      </Modal>
    </section>
  );
}

export function RecurringInvoicesPanel({
  accounts,
  parties,
}: {
  accounts: Account[];
  parties: Party[];
}) {
  const b = useBusiness();
  const [open, setOpen] = useState(false);
  const [notice, setNotice] = useState("");
  const customers = parties.filter(
    (p) => p.active && p.roles.includes("customer"),
  );
  const incomeAccounts = accounts.filter(
    (a) => a.active && a.kind === "income" && !a.control,
  );
  const arAccounts = accounts.filter((a) => a.active && a.control === "ar");

  const list = useQuery({
    queryKey: [...keys.business(b.id), "recurring-invoices"],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/recurring-invoices", {
          signal,
          params: { path: { business_id: b.id } },
        }),
      ) as Promise<{ items: RecurringItem[]; count: number }>,
  });

  const refresh = () => {
    void queryClient.invalidateQueries({
      queryKey: [...keys.business(b.id), "recurring-invoices"],
    });
  };

  const create = useMutation({
    mutationFn: (form: HTMLFormElement) => {
      const fd = new FormData(form);
      return result(
        api.POST("/api/v1/businesses/{business_id}/recurring-invoices", {
          params: { path: { business_id: b.id } },
          body: {
            name: String(fd.get("name") || "").trim(),
            customer_id: String(fd.get("customer_id") || ""),
            control_account_id: String(fd.get("control_account_id") || ""),
            cadence: String(fd.get("cadence") || "monthly") as
              "weekly" | "biweekly" | "monthly" | "quarterly" | "yearly",
            next_issue_date: String(
              fd.get("next_issue_date") || today(b.timezone),
            ),
            due_days: Number(fd.get("due_days") || 14),
            auto_post: fd.get("auto_post") === "on",
            auto_email: fd.get("auto_email") === "on",
            lines: [
              {
                account_id: String(fd.get("account_id") || ""),
                description: String(fd.get("description") || "Recurring fee"),
                amount: String(fd.get("amount") || "0"),
                tax_amount: "0",
              },
            ],
          },
        }),
      );
    },
    onSuccess: () => {
      setOpen(false);
      setNotice("Recurring schedule saved and queued in background scheduler.");
      refresh();
    },
  });

  const toggleActive = useMutation({
    mutationFn: (item: RecurringItem) =>
      result(
        api.PATCH(
          "/api/v1/businesses/{business_id}/recurring-invoices/{template_id}",
          {
            params: { path: { business_id: b.id, template_id: item.id } },
            body: { active: !item.active },
          },
        ),
      ),
    onSuccess: refresh,
  });

  const generateNow = useMutation({
    mutationFn: (id: string) =>
      result(
        api.POST(
          "/api/v1/businesses/{business_id}/recurring-invoices/{template_id}/generate-now",
          {
            params: { path: { business_id: b.id, template_id: id } },
          },
        ),
      ),
    onSuccess: () => {
      setNotice("Invoice generated from template.");
      void queryClient.invalidateQueries({ queryKey: keys.business(b.id) });
    },
  });

  const items = list.data?.items ?? [];
  return (
    <section className="panel">
      <div className="panel-header">
        <div>
          <h2>Recurring invoices</h2>
          <p className="muted">
            Automate retainers and subscriptions on a weekly, monthly,
            quarterly, or yearly schedule.
          </p>
        </div>
        <Button type="button" onClick={() => setOpen(true)}>
          <Plus size={16} /> New recurring schedule
        </Button>
      </div>
      <ErrorNotice
        error={
          list.error || create.error || toggleActive.error || generateNow.error
        }
      />
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}
      {list.isPending ? (
        <Loading />
      ) : items.length === 0 ? (
        <Empty title="No recurring templates yet">
          Schedule recurring customer retainers so invoices are prepared
          automatically on time.
        </Empty>
      ) : (
        <Table
          caption="Recurring invoice templates"
          rows={items}
          rowKey={(r) => r.id}
          columns={[
            { label: "Template", render: (r) => <strong>{r.name}</strong> },
            { label: "Customer", render: (r) => r.customer_name || "Customer" },
            { label: "Cadence", render: (r) => <Badge>{r.cadence}</Badge> },
            { label: "Next issue", render: (r) => r.next_issue_date },
            {
              label: "Amount",
              align: "right",
              render: (r) => money(r.total, r.currency || b.currency),
            },
            {
              label: "Status",
              render: (r) => (
                <Badge tone={r.active ? "good" : "neutral"}>
                  {r.active ? "Active" : "Paused"} ({r.generated_count} issued)
                </Badge>
              ),
            },
            {
              label: "Actions",
              render: (r) => (
                <div style={{ display: "flex", gap: "6px" }}>
                  <Button
                    variant="secondary"
                    type="button"
                    busy={generateNow.isPending}
                    onClick={() => generateNow.mutate(r.id)}
                  >
                    <Play size={13} /> Generate now
                  </Button>
                  <Button
                    variant="ghost"
                    type="button"
                    onClick={() => toggleActive.mutate(r)}
                  >
                    {r.active ? "Pause" : "Resume"}
                  </Button>
                </div>
              ),
            },
          ]}
        />
      )}
      <Modal
        open={open}
        title="New recurring invoice template"
        description="Creates an invoice draft automatically on each scheduled date (or posts if enabled)."
        onClose={() => setOpen(false)}
      >
        <ErrorNotice error={create.error} />
        <form
          onSubmit={(e) => {
            e.preventDefault();
            create.mutate(e.currentTarget);
          }}
        >
          <div className="form-grid">
            <Field label="Schedule name">
              <input
                name="name"
                required
                placeholder="Monthly bookkeeping retainer"
              />
            </Field>
            <Field label="Customer">
              <select name="customer_id" required>
                <option value="">Choose customer</option>
                {customers.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Accounts receivable">
              <select name="control_account_id" required>
                <option value="">Choose AR account</option>
                {arAccounts.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.code} · {a.name}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Cadence">
              <select name="cadence" defaultValue="monthly">
                <option value="weekly">Weekly</option>
                <option value="biweekly">Biweekly</option>
                <option value="monthly">Monthly</option>
                <option value="quarterly">Quarterly</option>
                <option value="yearly">Yearly</option>
              </select>
            </Field>
            <Field label="Next issue date">
              <input
                type="date"
                name="next_issue_date"
                defaultValue={today(b.timezone)}
                required
              />
            </Field>
            <Field label="Due days">
              <input
                type="number"
                name="due_days"
                defaultValue={14}
                min={0}
                max={365}
              />
            </Field>
            <Field label="Income account">
              <select name="account_id" required>
                <option value="">Choose income account</option>
                {incomeAccounts.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.code} · {a.name}
                  </option>
                ))}
              </select>
            </Field>
            <Field label={`Amount (${b.currency})`}>
              <input name="amount" required placeholder="500.00" />
            </Field>
          </div>
          <Field label="Line description">
            <input
              name="description"
              required
              placeholder="Monthly subscription"
            />
          </Field>
          <label className="checkbox" style={{ marginTop: "8px" }}>
            <input type="checkbox" name="auto_email" /> Queue customer email
            automatically
          </label>
          <label className="checkbox" style={{ marginTop: "4px" }}>
            <input type="checkbox" name="auto_post" /> Auto-post directly
            (requires posting approval)
          </label>
          <div className="modal-actions">
            <Button
              type="button"
              variant="ghost"
              onClick={() => setOpen(false)}
            >
              Cancel
            </Button>
            <Button type="submit" busy={create.isPending}>
              Create schedule
            </Button>
          </div>
        </form>
      </Modal>
    </section>
  );
}

export function FraudShieldBanner() {
  const b = useBusiness();
  const shield = useQuery({
    queryKey: [...keys.business(b.id), "fraud-shield"],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/fraud-shield/alerts", {
          signal,
          params: { path: { business_id: b.id } },
        }),
      ) as Promise<{
        shield_status: string;
        critical_count: number;
        high_count: number;
        total_alerts: number;
        alerts: FraudAlert[];
      }>,
  });

  if (!shield.data || !shield.data.shield_status) return null;
  const alerts = shield.data.alerts ?? [];
  const status = shield.data.shield_status;
  const total = shield.data.total_alerts;
  const severe = [
    shield.data.critical_count ? `${shield.data.critical_count} critical` : "",
    shield.data.high_count ? `${shield.data.high_count} high` : "",
  ].filter(Boolean);
  const shown = alerts.slice(0, 5);
  return (
    <section
      className={`panel fraud-shield is-${status}`}
      aria-label="Payment fraud shield"
    >
      <div className="fraud-shield-head">
        <span className="fraud-shield-icon" aria-hidden="true">
          {status === "protected" ? (
            <ShieldCheck size={20} />
          ) : (
            <ShieldAlert size={20} />
          )}
        </span>
        <div className="fraud-shield-copy">
          <strong>Payment Fraud Shield</strong>
          <p className="muted">
            {status === "protected"
              ? "All open supplier bills passed duplicate, new-supplier, bank-change and spike checks."
              : `${total} ${total === 1 ? "bill needs" : "bills need"} a check before payment${
                  severe.length ? ` (${severe.join(", ")})` : ""
                }.`}
          </p>
        </div>
        <Badge
          tone={
            status === "blocked"
              ? "danger"
              : status === "attention"
                ? "warning"
                : "good"
          }
        >
          {status === "blocked"
            ? "Payments frozen"
            : status === "attention"
              ? "Needs review"
              : "Protected"}
        </Badge>
      </div>
      {shown.length > 0 && (
        <ul className="fraud-shield-list">
          {shown.map((a, idx) => (
            <li key={`${a.bill_id}-${a.code}-${idx}`}>
              <Badge
                tone={
                  a.severity === "critical" || a.severity === "high"
                    ? "danger"
                    : "warning"
                }
              >
                {a.severity}
              </Badge>
              <span>{a.message}</span>
            </li>
          ))}
          {alerts.length > shown.length && (
            <li className="muted">
              +{alerts.length - shown.length} more flagged{" "}
              {alerts.length - shown.length === 1 ? "bill" : "bills"}
            </li>
          )}
        </ul>
      )}
    </section>
  );
}

export function PaymentRunsPanel({ openBills }: { openBills: TradeDoc[] }) {
  const b = useBusiness();
  const [open, setOpen] = useState(false);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [notice, setNotice] = useState("");

  const runs = useQuery({
    queryKey: [...keys.business(b.id), "payment-runs"],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/payment-runs", {
          signal,
          params: { path: { business_id: b.id } },
        }),
      ) as Promise<{ items: PaymentRunItem[]; count: number }>,
  });

  const refresh = () => {
    void queryClient.invalidateQueries({
      queryKey: [...keys.business(b.id), "payment-runs"],
    });
  };

  const create = useMutation({
    mutationFn: (form: HTMLFormElement) => {
      const fd = new FormData(form);
      return result(
        api.POST("/api/v1/businesses/{business_id}/payment-runs", {
          params: { path: { business_id: b.id } },
          body: {
            name: String(fd.get("name") || "").trim(),
            scheduled_date: String(
              fd.get("scheduled_date") || today(b.timezone),
            ),
            bill_ids: selectedIds,
            notes: String(fd.get("notes") || ""),
          },
        }),
      );
    },
    onSuccess: () => {
      setOpen(false);
      setSelectedIds([]);
      setNotice("Payment run staged for dual approval.");
      refresh();
    },
  });

  const approve = useMutation({
    mutationFn: (id: string) =>
      result(
        api.POST(
          "/api/v1/businesses/{business_id}/payment-runs/{run_id}/approve",
          {
            params: { path: { business_id: b.id, run_id: id } },
            body: { notes: "Approved in Payment Runs checklist" },
          },
        ),
      ),
    onSuccess: () => {
      setNotice("Payment run approved and unlocked for bank CSV export.");
      refresh();
    },
  });

  const exportCsv = useMutation({
    mutationFn: async (id: string) => {
      const blob = await result(
        api.GET(
          "/api/v1/businesses/{business_id}/payment-runs/{run_id}/export.csv",
          {
            params: { path: { business_id: b.id, run_id: id } },
            parseAs: "blob",
          },
        ),
      );
      const url = URL.createObjectURL(blob as Blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `payment-run-${id.slice(0, 8)}.csv`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    },
    onSuccess: refresh,
  });

  const items = runs.data?.items ?? [];
  const payableBills = openBills.filter(
    (d) => Number(d.outstanding ?? d.total) > 0 && !d.disputed,
  );

  return (
    <section className="panel">
      <div className="panel-header">
        <div>
          <h2>Scheduled payment runs</h2>
          <p className="muted">
            Batch open supplier bills with automated fraud screening, dual
            approval, and formula-safe bank CSV export.
          </p>
        </div>
        <Button type="button" onClick={() => setOpen(true)}>
          <Plus size={16} /> New payment run
        </Button>
      </div>
      <ErrorNotice error={runs.error || approve.error || exportCsv.error} />
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}
      {runs.isPending ? (
        <Loading />
      ) : items.length === 0 ? (
        <Empty title="No scheduled payment runs yet">
          Group open supplier bills into a reviewed batch before paying from
          your bank portal.
        </Empty>
      ) : (
        <Table
          caption="Scheduled payment runs"
          rows={items}
          rowKey={(r) => r.id}
          columns={[
            { label: "Run name", render: (r) => <strong>{r.name}</strong> },
            { label: "Scheduled", render: (r) => r.scheduled_date },
            { label: "Bills", render: (r) => r.bill_count },
            {
              label: "Total",
              align: "right",
              render: (r) => money(r.total_amount, r.currency || b.currency),
            },
            {
              label: "Risk flags",
              render: (r) => (
                <Badge
                  tone={
                    (r.risk_summary?.critical_count ?? 0) > 0
                      ? "danger"
                      : (r.risk_summary?.total_alerts ?? 0) > 0
                        ? "warning"
                        : "good"
                  }
                >
                  {r.risk_summary?.total_alerts ?? 0}{" "}
                  {(r.risk_summary?.total_alerts ?? 0) === 1
                    ? "alert"
                    : "alerts"}
                </Badge>
              ),
            },
            {
              label: "Status",
              render: (r) => (
                <Badge
                  tone={
                    r.status === "approved" ||
                    r.status === "exported" ||
                    r.status === "confirmed"
                      ? "good"
                      : "warning"
                  }
                >
                  {r.status.replace("_", " ")}
                </Badge>
              ),
            },
            {
              label: "Actions",
              render: (r) => (
                <div style={{ display: "flex", gap: "6px" }}>
                  {r.status === "pending_approval" && (
                    <Button
                      variant="secondary"
                      type="button"
                      busy={approve.isPending}
                      onClick={() => approve.mutate(r.id)}
                    >
                      Approve
                    </Button>
                  )}
                  {(r.status === "approved" || r.status === "exported") && (
                    <Button
                      variant="ghost"
                      type="button"
                      busy={exportCsv.isPending}
                      onClick={() => exportCsv.mutate(r.id)}
                    >
                      <Download size={14} /> Bank CSV
                    </Button>
                  )}
                </div>
              ),
            },
          ]}
        />
      )}
      <Modal
        open={open}
        title="Schedule a supplier payment run"
        description="Select open supplier bills to screen and submit for approval."
        onClose={() => setOpen(false)}
      >
        <ErrorNotice error={create.error} />
        <form
          onSubmit={(e) => {
            e.preventDefault();
            create.mutate(e.currentTarget);
          }}
        >
          <div className="form-grid">
            <Field label="Batch name">
              <input name="name" required placeholder="Weekly supplier run" />
            </Field>
            <Field label="Scheduled date">
              <input
                type="date"
                name="scheduled_date"
                defaultValue={today(b.timezone)}
                required
              />
            </Field>
          </div>
          <div style={{ margin: "10px 0" }}>
            <strong>Select open bills ({selectedIds.length} selected)</strong>
            {payableBills.length === 0 ? (
              <p className="muted">No open unpaid bills available.</p>
            ) : (
              <div
                style={{
                  maxHeight: "180px",
                  overflowY: "auto",
                  border: "1px solid var(--border)",
                  borderRadius: "8px",
                  padding: "8px",
                  marginTop: "6px",
                }}
              >
                {payableBills.map((d) => (
                  <label
                    key={d.id}
                    className="checkbox"
                    style={{ display: "flex", marginBottom: "6px" }}
                  >
                    <input
                      type="checkbox"
                      checked={selectedIds.includes(d.id)}
                      onChange={(e) =>
                        setSelectedIds((prev) =>
                          e.target.checked
                            ? [...prev, d.id]
                            : prev.filter((x) => x !== d.id),
                        )
                      }
                    />
                    <span>
                      {d.number} · Due {d.due_date} ·{" "}
                      {money(d.outstanding ?? d.total, b.currency)}
                    </span>
                  </label>
                ))}
              </div>
            )}
          </div>
          <Field label="Notes">
            <input name="notes" placeholder="Optional remittance note" />
          </Field>
          <div className="modal-actions">
            <Button
              type="button"
              variant="ghost"
              onClick={() => setOpen(false)}
            >
              Cancel
            </Button>
            <Button
              type="submit"
              disabled={selectedIds.length === 0}
              busy={create.isPending}
            >
              Stage payment run
            </Button>
          </div>
        </form>
      </Modal>
    </section>
  );
}

export function ZatcaQrInlineCard({ documentId }: { documentId: string }) {
  const b = useBusiness();
  const [show, setShow] = useState(false);
  const zatca = useQuery({
    queryKey: [...keys.business(b.id), "zatca", documentId],
    enabled: show,
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/tax/zatca/{document_id}", {
          signal,
          params: { path: { business_id: b.id, document_id: documentId } },
        }),
      ) as Promise<{
        phase1_qr_base64: string;
        phase2_qr_base64: string;
        invoice_hash_sha256_b64: string;
        ubl_xml: string;
      }>,
  });

  return (
    <div style={{ marginTop: "12px" }}>
      <Button variant="ghost" type="button" onClick={() => setShow((v) => !v)}>
        <AlertTriangle size={14} />{" "}
        {show ? "Hide ZATCA QR & UBL XML" : "Show ZATCA e-Invoice QR"}
      </Button>
      {show && zatca.data && (
        <div
          style={{
            marginTop: "8px",
            padding: "12px",
            border: "1px solid var(--border)",
            borderRadius: "8px",
            display: "flex",
            gap: "16px",
            alignItems: "center",
            flexWrap: "wrap",
          }}
        >
          <QRCodeSVG value={zatca.data.phase1_qr_base64} size={112} />
          <div style={{ flex: 1, minWidth: "200px" }}>
            <strong>ZATCA TLV QR (Phase-1 & Phase-2 Signed)</strong>
            <p
              className="muted"
              style={{ fontSize: "0.8rem", wordBreak: "break-all" }}
            >
              SHA-256 Hash: {zatca.data.invoice_hash_sha256_b64}
            </p>
            <Button
              variant="secondary"
              type="button"
              onClick={() => {
                const blob = new Blob([zatca.data!.ubl_xml], {
                  type: "application/xml",
                });
                const url = URL.createObjectURL(blob);
                const a = document.createElement("a");
                a.href = url;
                a.download = `zatca-ubl-${documentId.slice(0, 8)}.xml`;
                a.click();
                setTimeout(() => URL.revokeObjectURL(url), 1000);
              }}
            >
              <Download size={14} /> Download UBL 2.1 XML
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
