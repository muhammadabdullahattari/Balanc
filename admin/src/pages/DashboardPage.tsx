import { useQuery } from "@tanstack/react-query";
import {
  Activity,
  Building2,
  CreditCard,
  RefreshCw,
  Users,
} from "lucide-react";
import { adminApi, formatDateTime, formatMoney } from "../api/client";

export function DashboardPage() {
  const query = useQuery({
    queryKey: ["admin-dashboard"],
    queryFn: () => adminApi.dashboard(),
    staleTime: 30_000,
  });

  if (query.isPending) {
    return <div className="panel loading-box">Loading platform metrics…</div>;
  }
  if (query.error || !query.data) {
    return (
      <div className="alert error">
        Could not load dashboard metrics.{" "}
        <button type="button" className="btn ghost sm" onClick={() => query.refetch()}>
          Retry
        </button>
      </div>
    );
  }

  const d = query.data;
  const maxSignups = Math.max(1, ...d.daily_trend.map((x) => x.signups));
  const maxRevenue = Math.max(1, ...d.daily_trend.map((x) => x.revenue_cents));

  return (
    <div className="stack-lg">
      <div className="page-head">
        <div>
          <h2>Executive Overview</h2>
          <p className="muted">
            Live platform adoption, active logins, workspaces, and collected subscription revenue (metadata only).
          </p>
        </div>
        <button
          type="button"
          className="btn ghost"
          onClick={() => query.refetch()}
          disabled={query.isFetching}
        >
          <RefreshCw size={15} />
          Refresh
        </button>
      </div>

      <section className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-top">
            <span>Total Users</span>
            <Users size={16} />
          </div>
          <strong>{d.users.total_users.toLocaleString()}</strong>
          <small>
            {d.users.verified_users} verified · +{d.users.signups_7d} in 7d ·{" "}
            {d.users.suspended_users} suspended
          </small>
        </div>

        <div className="kpi-card">
          <div className="kpi-top">
            <span>Active Logins</span>
            <Activity size={16} />
          </div>
          <strong>{d.logins.active_24h.toLocaleString()}</strong>
          <small>
            Last 24h · {d.logins.active_7d} in 7d · {d.logins.active_sessions} live sessions
          </small>
        </div>

        <div className="kpi-card">
          <div className="kpi-top">
            <span>Workspaces</span>
            <Building2 size={16} />
          </div>
          <strong>{d.workspaces.total_workspaces.toLocaleString()}</strong>
          <small>
            {d.workspaces.paid_workspaces} paid · {d.workspaces.comped_workspaces} comped ·{" "}
            {d.workspaces.unpaid_workspaces} unpaid
          </small>
        </div>

        <div className="kpi-card accent">
          <div className="kpi-top">
            <span>Collected Revenue</span>
            <CreditCard size={16} />
          </div>
          <strong>{formatMoney(d.revenue.total_collected_cents)}</strong>
          <small>
            {d.revenue.paid_checkouts} paid · {d.revenue.pending_checkouts} pending checkouts
          </small>
        </div>
      </section>

      <section className="plan-strip panel">
        <div className="plan-pill">
          <span className="muted">Starter active</span>
          <strong>{d.workspaces.starter_count}</strong>
        </div>
        <div className="plan-pill">
          <span className="muted">Growth active</span>
          <strong>{d.workspaces.growth_count}</strong>
        </div>
        <div className="plan-pill">
          <span className="muted">Enterprise active</span>
          <strong>{d.workspaces.enterprise_count}</strong>
        </div>
      </section>

      <div className="two-col">
        <section className="panel">
          <h3>30-Day User Signups</h3>
          <div className="bar-chart" role="img" aria-label="Daily user signups over 30 days">
            {d.daily_trend.map((pt) => (
              <div
                key={pt.day}
                className="bar-col"
                title={`${pt.day}: ${pt.signups} signup(s)`}
              >
                <div
                  className="bar-fill"
                  style={{ height: `${Math.max(4, (pt.signups / maxSignups) * 100)}%` }}
                />
              </div>
            ))}
          </div>
          <div className="chart-axis">
            <span>{d.daily_trend[0]?.day ?? ""}</span>
            <span>{d.daily_trend[d.daily_trend.length - 1]?.day ?? ""}</span>
          </div>
        </section>

        <section className="panel">
          <h3>30-Day Collected Revenue</h3>
          <div className="bar-chart" role="img" aria-label="Daily revenue over 30 days">
            {d.daily_trend.map((pt) => (
              <div
                key={pt.day}
                className="bar-col"
                title={`${pt.day}: ${formatMoney(pt.revenue_cents)}`}
              >
                <div
                  className="bar-fill gold"
                  style={{ height: `${Math.max(4, (pt.revenue_cents / maxRevenue) * 100)}%` }}
                />
              </div>
            ))}
          </div>
          <div className="chart-axis">
            <span>{d.daily_trend[0]?.day ?? ""}</span>
            <span>{d.daily_trend[d.daily_trend.length - 1]?.day ?? ""}</span>
          </div>
        </section>
      </div>

      <div className="two-col">
        <section className="panel">
          <h3>Recent User Logins</h3>
          {d.recent_logins.length === 0 ? (
            <p className="muted">No customer login events recorded yet.</p>
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>User</th>
                    <th>Method</th>
                    <th>IP</th>
                    <th>When</th>
                  </tr>
                </thead>
                <tbody>
                  {d.recent_logins.map((row) => (
                    <tr key={row.id}>
                      <td>{row.email}</td>
                      <td>
                        <span className="badge">{row.auth_method}</span>
                      </td>
                      <td className="mono">{row.ip_address || "—"}</td>
                      <td>{formatDateTime(row.created_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <section className="panel">
          <h3>Recent Plan Checkouts</h3>
          {d.recent_subscriptions.length === 0 ? (
            <p className="muted">No subscription checkouts yet.</p>
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Workspace / Buyer</th>
                    <th>Plan</th>
                    <th>Status</th>
                    <th className="num">Amount</th>
                  </tr>
                </thead>
                <tbody>
                  {d.recent_subscriptions.map((sub) => (
                    <tr key={sub.id}>
                      <td>
                        <div>{sub.workspace_name || "(Pending workspace)"}</div>
                        <small className="muted">{sub.user_email}</small>
                      </td>
                      <td>
                        <span className="badge">{sub.plan}</span>
                      </td>
                      <td>
                        <span className={`badge status-${sub.status}`}>{sub.status}</span>
                      </td>
                      <td className="num">{formatMoney(sub.amount_paid, sub.currency)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
