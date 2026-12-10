import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Download, ExternalLink } from "lucide-react";
import { adminApi, downloadCsv, formatDateTime, formatMoney } from "../api/client";

function safeExternalUrl(raw: string | null | undefined): string | null {
  if (!raw) return null;
  try {
    const parsed = new URL(raw);
    return parsed.protocol === "https:" ? parsed.toString() : null;
  } catch {
    return null;
  }
}

const PLAN_TABS = [
  { id: "all", label: "All Plans" },
  { id: "starter", label: "Starter" },
  { id: "growth", label: "Growth" },
  { id: "enterprise", label: "Enterprise" },
];

export function SubscriptionsPage() {
  const [plan, setPlan] = useState("all");
  const [status, setStatus] = useState("all");

  const query = useQuery({
    queryKey: ["admin-subscriptions", plan, status],
    queryFn: () => adminApi.listSubscriptions(plan, status, 100, 0),
  });

  const summary = query.data?.summary;
  const items = query.data?.items ?? [];

  return (
    <div className="stack-lg">
      <div className="page-head">
        <div>
          <h2>Subscriptions, Plans &amp; Revenue</h2>
          <p className="muted">
            Every workspace plan purchased via Stripe or granted via Super Admin override, with direct invoice PDF links.
          </p>
        </div>
        <button
          type="button"
          className="btn ghost"
          onClick={() =>
            void downloadCsv("/subscriptions/export.csv", "platform-subscriptions.csv", {
              plan,
              status,
            })
          }
        >
          <Download size={15} />
          Export CSV
        </button>
      </div>

      {summary && (
        <section className="kpi-grid">
          <div className="kpi-card accent">
            <span className="kpi-top">Total Collected</span>
            <strong>{formatMoney(summary.total_collected_cents)}</strong>
            <small>Confirmed paid &amp; claimed checkouts</small>
          </div>
          <div className="kpi-card">
            <span className="kpi-top">Active Paid</span>
            <strong>{summary.active_paid_count}</strong>
            <small>Live Stripe subscriptions</small>
          </div>
          <div className="kpi-card">
            <span className="kpi-top">Admin Comped</span>
            <strong>{summary.comped_count}</strong>
            <small>Manual Super Admin overrides</small>
          </div>
          <div className="kpi-card">
            <span className="kpi-top">Pending / Canceled</span>
            <strong>
              {summary.pending_count} / {summary.canceled_count}
            </strong>
            <small>Unfinished or ended checkouts</small>
          </div>
        </section>
      )}

      <div className="toolbar">
        <div className="toolbar-left">
          <div className="pill-tabs" role="tablist" aria-label="Filter by plan">
            {PLAN_TABS.map((t) => (
              <button
                key={t.id}
                type="button"
                role="tab"
                aria-selected={plan === t.id}
                className={`pill-tab ${plan === t.id ? "is-active" : ""}`}
                onClick={() => setPlan(t.id)}
              >
                {t.label}
              </button>
            ))}
          </div>
          <select
            value={status}
            onChange={(e) => setStatus(e.target.value)}
            aria-label="Filter by status"
          >
            <option value="all">All statuses</option>
            <option value="claimed">Claimed</option>
            <option value="paid">Paid</option>
            <option value="comped">Comped (Override)</option>
            <option value="pending">Pending</option>
            <option value="canceled">Canceled</option>
            <option value="expired">Expired</option>
          </select>
        </div>
        <span className="muted">{query.data?.total ?? 0} records</span>
      </div>

      <section className="panel">
        {query.isPending ? (
          <div className="loading-box">Loading subscriptions…</div>
        ) : items.length === 0 ? (
          <div className="empty-state">
            <strong>No subscription records match these filters</strong>
            <span>Paid checkouts and Super Admin comped plans will appear here.</span>
          </div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Workspace</th>
                  <th>Buyer / Owner</th>
                  <th>Plan</th>
                  <th>Source</th>
                  <th>Status</th>
                  <th className="num">Amount Paid</th>
                  <th>Invoice</th>
                  <th>Date</th>
                </tr>
              </thead>
              <tbody>
                {items.map((row) => {
                  const pdf = safeExternalUrl(row.invoice_pdf) || safeExternalUrl(row.invoice_url);
                  return (
                    <tr key={row.id}>
                      <td>
                        <strong>{row.workspace_name}</strong>
                      </td>
                      <td>{row.user_email || "—"}</td>
                      <td>
                        <span className="badge">{row.plan}</span>
                      </td>
                      <td>
                        <span className="muted">
                          {row.source === "admin_override" ? "Admin Comp" : "Stripe"}
                        </span>
                      </td>
                      <td>
                        <span className={`badge status-${row.status}`}>{row.status}</span>
                      </td>
                      <td className="num">
                        <strong>
                          {row.amount_paid_cents > 0
                            ? formatMoney(row.amount_paid_cents, row.currency)
                            : "—"}
                        </strong>
                      </td>
                      <td>
                        {pdf ? (
                          <a
                            href={pdf}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="link-btn"
                          >
                            PDF <ExternalLink size={13} />
                          </a>
                        ) : (
                          "—"
                        )}
                      </td>
                      <td className="muted">{formatDateTime(row.created_at)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
