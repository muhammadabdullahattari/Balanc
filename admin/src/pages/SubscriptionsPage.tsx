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
            Every workspace plan purchased via Stripe or granted via Super Admin override, with invoice PDF links.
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
            <span>Total Collected</span>
            <strong>{formatMoney(summary.total_collected_cents)}</strong>
            <small>Confirmed paid &amp; claimed checkouts</small>
          </div>
          <div className="kpi-card">
            <span>Active Paid</span>
            <strong>{summary.active_paid_count}</strong>
            <small>Live Stripe subscriptions</small>
          </div>
          <div className="kpi-card">
            <span>Admin Comped</span>
            <strong>{summary.comped_count}</strong>
            <small>Manual plan overrides</small>
          </div>
          <div className="kpi-card">
            <span>Pending / Canceled</span>
            <strong>
              {summary.pending_count} / {summary.canceled_count}
            </strong>
            <small>Unfinished or ended checkouts</small>
          </div>
        </section>
      )}

      <div className="toolbar">
        <select value={plan} onChange={(e) => setPlan(e.target.value)} aria-label="Filter by plan">
          <option value="all">All plans</option>
          <option value="starter">Starter</option>
          <option value="growth">Growth</option>
          <option value="enterprise">Enterprise</option>
        </select>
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
        <span className="muted">{query.data?.total ?? 0} records</span>
      </div>

      <section className="panel">
        {query.isPending ? (
          <div className="loading-box">Loading subscriptions…</div>
        ) : items.length === 0 ? (
          <p className="muted">No subscription records match these filters.</p>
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
                        {row.amount_paid_cents > 0
                          ? formatMoney(row.amount_paid_cents, row.currency)
                          : "—"}
                      </td>
                      <td>
                        {pdf ? (
                          <a
                            href={pdf}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="link-btn"
                          >
                            Invoice <ExternalLink size={13} />
                          </a>
                        ) : (
                          "—"
                        )}
                      </td>
                      <td>{formatDateTime(row.created_at)}</td>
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
