import { useQuery } from "@tanstack/react-query";
import {
  Activity,
  ArrowRight,
  Building2,
  CreditCard,
  RefreshCw,
  Users,
} from "lucide-react";
import {
  adminApi,
  formatDateTime,
  formatMoney,
  formatRelativeTime,
} from "../api/client";
import type { ConsoleTab } from "../App";

interface DashboardPageProps {
  canSeeOps?: boolean;
  onNavigate?: (tab: ConsoleTab) => void;
}

export function DashboardPage({ canSeeOps = true, onNavigate }: DashboardPageProps) {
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
  const sumSignups30 = d.daily_trend.reduce((acc, x) => acc + x.signups, 0);
  const sumRevenue30 = d.daily_trend.reduce((acc, x) => acc + x.revenue_cents, 0);

  const totalPlanActive = Math.max(
    1,
    d.workspaces.starter_count + d.workspaces.growth_count + d.workspaces.enterprise_count,
  );
  const starterPct = (d.workspaces.starter_count / totalPlanActive) * 100;
  const growthPct = (d.workspaces.growth_count / totalPlanActive) * 100;
  const entPct = (d.workspaces.enterprise_count / totalPlanActive) * 100;

  return (
    <div className="stack-lg">
      <div className="page-head">
        <div>
          <h2>Executive Overview</h2>
          <p className="muted">
            Live adoption, customer logins, created workspaces, and collected subscription revenue.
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
        <button
          type="button"
          className="kpi-card"
          onClick={() => canSeeOps && onNavigate?.("users")}
          disabled={!canSeeOps}
        >
          <div className="kpi-top">
            <span>Total Users</span>
            <span className="kpi-icon">
              <Users size={15} />
            </span>
          </div>
          <strong>{d.users.total_users.toLocaleString()}</strong>
          <small>
            {d.users.verified_users} verified · +{d.users.signups_7d} in 7d ·{" "}
            {d.users.suspended_users} suspended
          </small>
        </button>

        <button
          type="button"
          className="kpi-card"
          onClick={() => canSeeOps && onNavigate?.("users")}
          disabled={!canSeeOps}
        >
          <div className="kpi-top">
            <span>Active Logins (24h)</span>
            <span className="kpi-icon">
              <Activity size={15} />
            </span>
          </div>
          <strong>{d.logins.active_24h.toLocaleString()}</strong>
          <small>
            {d.logins.active_7d} active in 7d · {d.logins.active_sessions} live sessions
          </small>
        </button>

        <button
          type="button"
          className="kpi-card"
          onClick={() => onNavigate?.("workspaces")}
        >
          <div className="kpi-top">
            <span>Workspaces</span>
            <span className="kpi-icon">
              <Building2 size={15} />
            </span>
          </div>
          <strong>{d.workspaces.total_workspaces.toLocaleString()}</strong>
          <small>
            {d.workspaces.paid_workspaces} paid · {d.workspaces.comped_workspaces} comped ·{" "}
            {d.workspaces.unpaid_workspaces} free/unpaid
          </small>
        </button>

        <button
          type="button"
          className="kpi-card accent"
          onClick={() => onNavigate?.("subscriptions")}
        >
          <div className="kpi-top">
            <span>Collected Revenue</span>
            <span className="kpi-icon">
              <CreditCard size={15} />
            </span>
          </div>
          <strong>{formatMoney(d.revenue.total_collected_cents)}</strong>
          <small>
            {d.revenue.paid_checkouts} paid · {d.revenue.pending_checkouts} pending checkouts
          </small>
        </button>
      </section>

      <section className="panel">
        <div className="row-between">
          <div>
            <h3>Active Plan Mix</h3>
            <p className="muted">Distribution across active paid and comped workspaces</p>
          </div>
          {onNavigate && (
            <button
              type="button"
              className="link-btn"
              onClick={() => onNavigate("subscriptions")}
            >
              View all plans <ArrowRight size={14} />
            </button>
          )}
        </div>
        <div className="plan-mix-bar" aria-label="Active plan distribution">
          <div className="mix-seg starter" style={{ width: `${starterPct}%` }} />
          <div className="mix-seg growth" style={{ width: `${growthPct}%` }} />
          <div className="mix-seg enterprise" style={{ width: `${entPct}%` }} />
        </div>
        <div className="mix-legend">
          <span className="legend-item">
            <span className="legend-dot" style={{ background: "#0f766e" }} />
            Starter: <strong>{d.workspaces.starter_count}</strong>
          </span>
          <span className="legend-item">
            <span className="legend-dot" style={{ background: "#6b1d28" }} />
            Growth: <strong>{d.workspaces.growth_count}</strong>
          </span>
          <span className="legend-item">
            <span className="legend-dot" style={{ background: "#f0b43c" }} />
            Enterprise: <strong>{d.workspaces.enterprise_count}</strong>
          </span>
        </div>
      </section>

      <div className="two-col">
        <section className="panel">
          <div className="chart-head">
            <div>
              <h3>30-Day User Signups</h3>
              <p className="muted">Daily new accounts registered</p>
            </div>
            <span className="chart-total">+{sumSignups30}</span>
          </div>
          <div className="bar-chart" role="img" aria-label="Daily user signups over 30 days">
            {d.daily_trend.map((pt) => (
              <div
                key={pt.day}
                className="bar-col"
                title={`${pt.day}: ${pt.signups} signup(s)`}
              >
                <div
                  className="bar-fill"
                  style={{ height: `${Math.max(5, (pt.signups / maxSignups) * 100)}%` }}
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
          <div className="chart-head">
            <div>
              <h3>30-Day Collected Revenue</h3>
              <p className="muted">Confirmed Stripe checkout receipts</p>
            </div>
            <span className="chart-total">{formatMoney(sumRevenue30)}</span>
          </div>
          <div className="bar-chart" role="img" aria-label="Daily revenue over 30 days">
            {d.daily_trend.map((pt) => (
              <div
                key={pt.day}
                className="bar-col"
                title={`${pt.day}: ${formatMoney(pt.revenue_cents)}`}
              >
                <div
                  className="bar-fill gold"
                  style={{ height: `${Math.max(5, (pt.revenue_cents / maxRevenue) * 100)}%` }}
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
          <div className="row-between">
            <h3>Recent User Logins</h3>
            {canSeeOps && onNavigate && (
              <button type="button" className="link-btn" onClick={() => onNavigate("users")}>
                All users <ArrowRight size={14} />
              </button>
            )}
          </div>
          {d.recent_logins.length === 0 ? (
            <div className="empty-state">
              <strong>No logins recorded yet</strong>
              <span>Customer sign-ins will stream here automatically.</span>
            </div>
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
                      <td>
                        <div className="row-center">
                          <span className="avatar-circle">{row.email.slice(0, 1)}</span>
                          <span>{row.email}</span>
                        </div>
                      </td>
                      <td>
                        <span className="badge">{row.auth_method.replace("_", " + ")}</span>
                      </td>
                      <td className="mono muted">{row.ip_address || "—"}</td>
                      <td title={formatDateTime(row.created_at)}>
                        {formatRelativeTime(row.created_at)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <section className="panel">
          <div className="row-between">
            <h3>Recent Plan Checkouts</h3>
            {onNavigate && (
              <button
                type="button"
                className="link-btn"
                onClick={() => onNavigate("subscriptions")}
              >
                All plans <ArrowRight size={14} />
              </button>
            )}
          </div>
          {d.recent_subscriptions.length === 0 ? (
            <div className="empty-state">
              <strong>No checkouts yet</strong>
              <span>Workspace subscription purchases will appear here.</span>
            </div>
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
                        <strong>{sub.workspace_name || "(Pending workspace)"}</strong>
                        <div className="muted">{sub.user_email}</div>
                      </td>
                      <td>
                        <span className="badge">{sub.plan}</span>
                      </td>
                      <td>
                        <span className={`badge status-${sub.status}`}>{sub.status}</span>
                      </td>
                      <td className="num">
                        <strong>{formatMoney(sub.amount_paid, sub.currency)}</strong>
                      </td>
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
