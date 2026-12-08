import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Download, Play, Plus, Save } from "lucide-react";
import { api, keys, queryClient, result } from "../api/runtime";
import {
  Badge,
  Button,
  Empty,
  ErrorNotice,
  Field,
  Loading,
  Table,
  money,
  plural,
} from "../components/ui";
import { today, useBusiness } from "./context";

type BudgetSummary = {
  id: string;
  name: string;
  fiscal_year: number;
  status: string;
  line_count: number;
  total_budget: string;
};

type BvaRow = {
  account_id: string;
  account_code: string;
  account_name: string;
  account_kind: string;
  budget: string;
  actual: string;
  variance: string;
  variance_pct: string;
  favorable: boolean;
};

type DatasetKey =
  | "gl_lines"
  | "invoices"
  | "bills"
  | "bank_transactions"
  | "projects"
  | "inventory";

type SavedReportItem = {
  id: string;
  name: string;
  dataset: DatasetKey;
  enabled: boolean;
  recipients: string[];
  next_run_at: string | null;
};

export function BudgetVsActualPanel() {
  const b = useBusiness();
  const yr = Number(today(b.timezone).slice(0, 4));
  const [selectedBudgetId, setSelectedBudgetId] = useState("");
  const [budgetName, setBudgetName] = useState(`FY ${yr} Operating Budget`);
  const [accountId, setAccountId] = useState("");
  const [monthlyAmount, setMonthlyAmount] = useState("10000");
  const [notice, setNotice] = useState("");

  const accounts = useQuery({
    queryKey: [...keys.business(b.id), "accounts"],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/accounts", {
          signal,
          params: { path: { business_id: b.id }, query: { limit: 200 } },
        }),
      ),
  });

  const budgets = useQuery({
    queryKey: [...keys.business(b.id), "budgets"],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/budgets", {
          signal,
          params: { path: { business_id: b.id } },
        }),
      ) as Promise<{ items: BudgetSummary[] }>,
  });

  const activeBudgetId = selectedBudgetId || budgets.data?.items?.[0]?.id || "";
  const bva = useQuery({
    queryKey: [...keys.business(b.id), "bva", activeBudgetId],
    enabled: !!activeBudgetId,
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/reports/budget-vs-actual", {
          signal,
          params: {
            path: { business_id: b.id },
            query: { budget_id: activeBudgetId },
          },
        }),
      ) as Promise<{
        budget_name: string;
        fiscal_year: number;
        currency: string;
        summary: {
          net_budget: string;
          net_actual: string;
          net_variance: string;
        };
        rows: BvaRow[];
      }>,
  });

  const createBudget = useMutation({
    mutationFn: () =>
      result(
        api.POST("/api/v1/businesses/{business_id}/budgets", {
          params: { path: { business_id: b.id } },
          body: {
            name: budgetName.trim(),
            fiscal_year: yr,
            status: "active",
            lines: Array.from({ length: 12 }, (_, idx) => ({
              account_id: accountId,
              month_index: idx + 1,
              amount: monthlyAmount,
            })),
          },
        }),
      ),
    onSuccess: () => {
      setNotice("Budget created across all 12 fiscal months.");
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(b.id), "budgets"],
      });
    },
  });

  const pnlAccounts = (accounts.data?.items ?? []).filter(
    (a) => a.active && (a.kind === "income" || a.kind === "expense"),
  );

  return (
    <section className="panel">
      <h2>Budget vs. Actual</h2>
      <p className="muted">
        Build annual operating budgets by account and compare planned figures
        against posted general ledger actuals.
      </p>
      <ErrorNotice error={budgets.error || bva.error || createBudget.error} />
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (!accountId) return;
          createBudget.mutate();
        }}
        className="form-grid"
        style={{ alignItems: "end", marginBottom: "16px" }}
      >
        <Field label="Budget name">
          <input
            value={budgetName}
            onChange={(e) => setBudgetName(e.target.value)}
            required
          />
        </Field>
        <Field label="Income / Expense account">
          <select
            value={accountId}
            onChange={(e) => setAccountId(e.target.value)}
            required
          >
            <option value="">Choose account…</option>
            {pnlAccounts.map((a) => (
              <option key={a.id} value={a.id}>
                {a.code} · {a.name} ({a.kind})
              </option>
            ))}
          </select>
        </Field>
        <Field label={`Monthly target (${b.currency})`}>
          <input
            type="number"
            step="0.01"
            value={monthlyAmount}
            onChange={(e) => setMonthlyAmount(e.target.value)}
            required
          />
        </Field>
        <Button type="submit" busy={createBudget.isPending}>
          <Plus size={14} /> Create 12-month budget
        </Button>
      </form>

      {(budgets.data?.items.length ?? 0) > 0 && (
        <div style={{ marginBottom: "14px" }}>
          <Field label="Active budget">
            <select
              value={activeBudgetId}
              onChange={(e) => setSelectedBudgetId(e.target.value)}
            >
              {budgets.data!.items.map((bg) => (
                <option key={bg.id} value={bg.id}>
                  {bg.name} (FY {bg.fiscal_year})
                </option>
              ))}
            </select>
          </Field>
        </div>
      )}

      {bva.isPending && activeBudgetId ? (
        <Loading />
      ) : bva.data ? (
        <>
          <div className="kpi-grid" style={{ marginBottom: "14px" }}>
            <div className="kpi-card">
              <small>Budgeted net</small>
              <strong>
                {money(bva.data.summary.net_budget, bva.data.currency)}
              </strong>
            </div>
            <div className="kpi-card">
              <small>Actual net</small>
              <strong>
                {money(bva.data.summary.net_actual, bva.data.currency)}
              </strong>
            </div>
            <div className="kpi-card">
              <small>Net variance</small>
              <strong>
                {money(bva.data.summary.net_variance, bva.data.currency)}
              </strong>
            </div>
          </div>
          <Table
            caption="Budget vs. Actual by account"
            rows={bva.data.rows}
            rowKey={(r) => r.account_id}
            columns={[
              {
                label: "Account",
                render: (r) => (
                  <strong>
                    {r.account_code} · {r.account_name}
                  </strong>
                ),
              },
              {
                label: "Budget",
                align: "right",
                render: (r) => money(r.budget, bva.data!.currency),
              },
              {
                label: "Actual",
                align: "right",
                render: (r) => money(r.actual, bva.data!.currency),
              },
              {
                label: "Variance",
                align: "right",
                render: (r) => (
                  <Badge tone={r.favorable ? "good" : "danger"}>
                    {money(r.variance, bva.data!.currency)} ({r.variance_pct}%)
                  </Badge>
                ),
              },
            ]}
          />
        </>
      ) : (
        <Empty title="No budgets created yet">
          Create a 12-month budget above to compare targets against ledger
          actuals.
        </Empty>
      )}
    </section>
  );
}

export function CustomReportBuilderPanel() {
  const b = useBusiness();
  const [dataset, setDataset] = useState<DatasetKey>("gl_lines");
  const [selectedCols, setSelectedCols] = useState<string[]>([]);
  const [groupBy, setGroupBy] = useState("");
  const [datePreset, setDatePreset] = useState<
    "this_month" | "last_month" | "ytd" | "last_90d" | "all"
  >("ytd");
  const [reportName, setReportName] = useState("");
  const [recipientEmail, setRecipientEmail] = useState("");
  const [scheduleEnabled, setScheduleEnabled] = useState(false);
  const [previewData, setPreviewData] = useState<{
    columns: string[];
    rows: Record<string, unknown>[];
    row_count: number;
  } | null>(null);
  const [notice, setNotice] = useState("");

  const schema = useQuery({
    queryKey: [...keys.business(b.id), "saved-reports-schema"],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/saved-reports/schema", {
          signal,
          params: { path: { business_id: b.id } },
        }),
      ) as Promise<{
        datasets: Record<
          DatasetKey,
          {
            columns: { name: string; type: string }[];
            default_columns: string[];
          }
        >;
      }>,
  });

  const saved = useQuery({
    queryKey: [...keys.business(b.id), "saved-reports"],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/saved-reports", {
          signal,
          params: { path: { business_id: b.id } },
        }),
      ) as Promise<{ items: SavedReportItem[] }>,
  });

  const activeSchema = schema.data?.datasets?.[dataset];
  const colsToUse =
    selectedCols.length > 0
      ? selectedCols
      : (activeSchema?.default_columns ?? []);

  const runPreview = useMutation({
    mutationFn: () =>
      result(
        api.POST("/api/v1/businesses/{business_id}/saved-reports/preview", {
          params: { path: { business_id: b.id } },
          body: {
            dataset,
            spec: {
              columns: colsToUse,
              group_by: groupBy || null,
              sort_dir: "desc" as const,
              date_preset: datePreset,
              limit: 200,
            },
          },
        }),
      ) as Promise<{
        columns: string[];
        rows: Record<string, unknown>[];
        row_count: number;
      }>,
    onSuccess: (res) => setPreviewData(res),
  });

  const saveReport = useMutation({
    mutationFn: () =>
      result(
        api.POST("/api/v1/businesses/{business_id}/saved-reports", {
          params: { path: { business_id: b.id } },
          body: {
            name: reportName.trim() || `${dataset} custom report`,
            dataset,
            spec: {
              columns: colsToUse,
              group_by: groupBy || null,
              sort_dir: "desc" as const,
              date_preset: datePreset,
              limit: 500,
            },
            recipients: recipientEmail.trim() ? [recipientEmail.trim()] : [],
            enabled: scheduleEnabled,
            schedule_cron: scheduleEnabled ? "0 8 * * 1" : null,
            format: "csv",
          },
        }),
      ),
    onSuccess: () => {
      setReportName("");
      setNotice("Custom report saved.");
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(b.id), "saved-reports"],
      });
    },
  });

  const downloadSaved = useMutation({
    mutationFn: async (id: string) => {
      const blob = await result(
        api.GET(
          "/api/v1/businesses/{business_id}/saved-reports/{report_id}/export.csv",
          {
            params: { path: { business_id: b.id, report_id: id } },
            parseAs: "blob",
          },
        ),
      );
      const url = URL.createObjectURL(blob as Blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `custom-report-${id.slice(0, 8)}.csv`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    },
  });

  return (
    <section className="panel">
      <h2>Custom Report Builder & Scheduled Delivery</h2>
      <p className="muted">
        Pick any allowlisted dataset, columns, group-by, and date window —
        preview live or schedule weekly email delivery.
      </p>
      <ErrorNotice
        error={
          schema.error ||
          saved.error ||
          runPreview.error ||
          saveReport.error ||
          downloadSaved.error
        }
      />
      {notice && (
        <p className="notice" role="status">
          {notice}
        </p>
      )}
      <div className="form-grid" style={{ marginBottom: "12px" }}>
        <Field label="Dataset">
          <select
            value={dataset}
            onChange={(e) => {
              setDataset(e.target.value as DatasetKey);
              setSelectedCols([]);
              setGroupBy("");
            }}
          >
            <option value="gl_lines">General ledger lines</option>
            <option value="invoices">Sales invoices</option>
            <option value="bills">Supplier bills</option>
            <option value="bank_transactions">Bank transactions</option>
            <option value="projects">Projects</option>
            <option value="inventory">Inventory</option>
          </select>
        </Field>
        <Field label="Date window">
          <select
            value={datePreset}
            onChange={(e) =>
              setDatePreset(
                e.target.value as
                  "this_month" | "last_month" | "ytd" | "last_90d" | "all",
              )
            }
          >
            <option value="this_month">This month</option>
            <option value="last_month">Last month</option>
            <option value="ytd">Year to date</option>
            <option value="last_90d">Last 90 days</option>
            <option value="all">All dates</option>
          </select>
        </Field>
        <Field label="Group by (optional)">
          <select value={groupBy} onChange={(e) => setGroupBy(e.target.value)}>
            <option value="">None (detailed rows)</option>
            {(activeSchema?.columns ?? []).map((c) => (
              <option key={c.name} value={c.name}>
                {c.name}
              </option>
            ))}
          </select>
        </Field>
      </div>

      {activeSchema && (
        <div
          style={{
            display: "flex",
            gap: "10px",
            flexWrap: "wrap",
            marginBottom: "12px",
          }}
        >
          {activeSchema.columns.map((c) => {
            const checked = colsToUse.includes(c.name);
            return (
              <label key={c.name} className="checkbox">
                <input
                  type="checkbox"
                  checked={checked}
                  onChange={(e) => {
                    const next = e.target.checked
                      ? [...colsToUse, c.name]
                      : colsToUse.filter((x) => x !== c.name);
                    setSelectedCols(next);
                  }}
                />{" "}
                {c.name}
              </label>
            );
          })}
        </div>
      )}

      <div
        className="form-grid"
        style={{ alignItems: "end", marginBottom: "12px" }}
      >
        <Field label="Save as report name">
          <input
            value={reportName}
            onChange={(e) => setReportName(e.target.value)}
            placeholder="Weekly AP Summary"
          />
        </Field>
        <Field label="Email recipient (for scheduled delivery)">
          <input
            type="email"
            value={recipientEmail}
            onChange={(e) => setRecipientEmail(e.target.value)}
            placeholder="owner@company.com"
          />
        </Field>
        <label className="checkbox">
          <input
            type="checkbox"
            checked={scheduleEnabled}
            onChange={(e) => setScheduleEnabled(e.target.checked)}
          />{" "}
          Schedule weekly email
        </label>
      </div>

      <div style={{ display: "flex", gap: "8px", marginBottom: "16px" }}>
        <Button
          type="button"
          busy={runPreview.isPending}
          onClick={() => runPreview.mutate()}
        >
          <Play size={14} /> Run preview
        </Button>
        <Button
          type="button"
          variant="secondary"
          busy={saveReport.isPending}
          onClick={() => saveReport.mutate()}
        >
          <Save size={14} /> Save report
        </Button>
      </div>

      {previewData && (
        <div style={{ overflowX: "auto", marginBottom: "16px" }}>
          <p className="muted">Previewing {plural(previewData.row_count, "row")}:</p>
          <table className="data-table">
            <thead>
              <tr>
                {previewData.columns.map((c) => (
                  <th key={c}>{c}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {previewData.rows.slice(0, 50).map((row, idx) => (
                <tr key={idx}>
                  {previewData.columns.map((c) => (
                    <td key={c}>{String(row[c] ?? "")}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {(saved.data?.items.length ?? 0) > 0 && (
        <Table
          caption="Saved custom reports"
          rows={saved.data!.items}
          rowKey={(r) => r.id}
          columns={[
            { label: "Name", render: (r) => <strong>{r.name}</strong> },
            { label: "Dataset", render: (r) => <Badge>{r.dataset}</Badge> },
            {
              label: "Scheduled email",
              render: (r) =>
                r.enabled ? (
                  <Badge tone="good">
                    {r.recipients.join(", ") || "Active"}
                  </Badge>
                ) : (
                  <Badge>Manual</Badge>
                ),
            },
            {
              label: "Export",
              render: (r) => (
                <Button
                  type="button"
                  variant="ghost"
                  busy={downloadSaved.isPending}
                  onClick={() => downloadSaved.mutate(r.id)}
                >
                  <Download size={14} /> CSV
                </Button>
              ),
            },
          ]}
        />
      )}
    </section>
  );
}
