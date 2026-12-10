import { useQuery } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { adminApi, formatDateTime } from "../api/client";

export function SystemHealthPage() {
  const query = useQuery({
    queryKey: ["admin-system-health"],
    queryFn: () => adminApi.systemHealth(),
  });

  if (query.isPending) {
    return <div className="panel loading-box">Loading operational health…</div>;
  }
  if (query.error || !query.data) {
    return <div className="alert error">Failed to load system health metrics.</div>;
  }

  const h = query.data;

  return (
    <div className="stack-lg">
      <div className="page-head">
        <div>
          <h2>System Health &amp; Usage Ops</h2>
          <p className="muted">
            Background worker queue, email outbox health, messaging channels, and workspace AI spend caps.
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
          <span>Background Jobs</span>
          <strong>
            {h.background_jobs.queued} queued · {h.background_jobs.running} running
          </strong>
          <small>
            {h.background_jobs.succeeded} succeeded · {h.background_jobs.failed} failed ·{" "}
            {h.background_jobs.dead_letter} dead-letter
          </small>
        </div>

        <div className="kpi-card">
          <span>Email Outbox</span>
          <strong>{h.email_outbox.sent} sent</strong>
          <small>
            {h.email_outbox.queued} queued · {h.email_outbox.failed} failed ·{" "}
            {h.email_outbox.suppressed} suppressed
          </small>
        </div>

        <div className="kpi-card">
          <span>Messaging Channels</span>
          <strong>{h.channels.configured_workspaces} workspaces</strong>
          <small>
            {h.channels.whatsapp_configured} WhatsApp · {h.channels.slack_configured} Slack
          </small>
        </div>

        <div className="kpi-card accent">
          <span>AI Runs (30 Days)</span>
          <strong>{h.total_ai_runs_30d.toLocaleString()}</strong>
          <small>Across all workspaces</small>
        </div>
      </section>

      <div className="two-col">
        <section className="panel">
          <h3>Top Workspaces by AI Spend &amp; Quotas</h3>
          {h.ai_usage_leaders.length === 0 ? (
            <p className="muted">No workspace quota records yet.</p>
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Workspace</th>
                    <th>Tier</th>
                    <th className="num">AI Spend / Budget</th>
                    <th className="num">Pages Today</th>
                    <th>State</th>
                  </tr>
                </thead>
                <tbody>
                  {h.ai_usage_leaders.map((row) => (
                    <tr key={row.business_id}>
                      <td>
                        <strong>{row.workspace_name}</strong>
                      </td>
                      <td>
                        <span className="badge">{row.service_tier}</span>
                      </td>
                      <td className="num">
                        ${Number(row.ai_spend_mtd_usd).toFixed(2)} / $
                        {Number(row.monthly_ai_budget_usd).toFixed(0)}
                      </td>
                      <td className="num">
                        {row.pages_ingested_today} / {row.daily_page_quota}
                      </td>
                      <td>
                        <span
                          className={`badge ${row.incident_state === "healthy" ? "status-active" : "status-danger"}`}
                        >
                          {row.incident_state}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <section className="panel">
          <h3>Recent Failed / Dead-Letter Jobs</h3>
          {h.recent_failed_jobs.length === 0 ? (
            <p className="muted">All clear — zero failed background jobs.</p>
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Workspace</th>
                    <th>Kind</th>
                    <th>State</th>
                    <th>Error Code</th>
                    <th>Updated</th>
                  </tr>
                </thead>
                <tbody>
                  {h.recent_failed_jobs.map((job) => (
                    <tr key={job.id}>
                      <td>{job.workspace_name || "—"}</td>
                      <td className="mono">{job.kind}</td>
                      <td>
                        <span className="badge status-danger">{job.state}</span>
                      </td>
                      <td className="mono">{job.error_code}</td>
                      <td>{formatDateTime(job.updated_at)}</td>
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
