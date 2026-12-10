import { useQuery } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { adminApi, formatDateTime, formatRelativeTime } from "../api/client";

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
            Background worker queue, email outbox delivery, WhatsApp/Slack channels, and workspace AI spend caps.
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
          <span className="kpi-top">Background Jobs</span>
          <strong>
            {h.background_jobs.queued} queued · {h.background_jobs.running} active
          </strong>
          <small>
            {h.background_jobs.succeeded} succeeded · {h.background_jobs.failed} failed ·{" "}
            {h.background_jobs.dead_letter} dead-letter
          </small>
        </div>

        <div className="kpi-card">
          <span className="kpi-top">Email Outbox</span>
          <strong>{h.email_outbox.sent.toLocaleString()} sent</strong>
          <small>
            {h.email_outbox.queued} queued · {h.email_outbox.failed} failed ·{" "}
            {h.email_outbox.suppressed} suppressed
          </small>
        </div>

        <div className="kpi-card">
          <span className="kpi-top">Messaging Channels</span>
          <strong>{h.channels.configured_workspaces} workspaces</strong>
          <small>
            {h.channels.whatsapp_configured} WhatsApp · {h.channels.slack_configured} Slack
          </small>
        </div>

        <div className="kpi-card accent">
          <span className="kpi-top">AI Runs (30 Days)</span>
          <strong>{h.total_ai_runs_30d.toLocaleString()}</strong>
          <small>Across all workspaces</small>
        </div>
      </section>

      <div className="two-col">
        <section className="panel">
          <h3>Top Workspaces by AI Spend &amp; Quotas</h3>
          {h.ai_usage_leaders.length === 0 ? (
            <div className="empty-state">
              <strong>No quota records yet</strong>
              <span>Workspace AI spend and ingestion usage will appear here.</span>
            </div>
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Workspace</th>
                    <th>Tier</th>
                    <th>AI Budget Usage</th>
                    <th className="num">Pages Today</th>
                    <th>State</th>
                  </tr>
                </thead>
                <tbody>
                  {h.ai_usage_leaders.map((row) => {
                    const spend = Number(row.ai_spend_mtd_usd || 0);
                    const budget = Math.max(1, Number(row.monthly_ai_budget_usd || 500));
                    const pct = Math.min(100, (spend / budget) * 100);
                    return (
                      <tr key={row.business_id}>
                        <td>
                          <strong>{row.workspace_name}</strong>
                        </td>
                        <td>
                          <span className="badge">{row.service_tier}</span>
                        </td>
                        <td>
                          <div className="meter-wrap">
                            <small className="muted">
                              ${spend.toFixed(2)} / ${budget.toFixed(0)}
                            </small>
                            <div className="meter-track">
                              <div
                                className={`meter-fill ${pct > 90 ? "danger" : pct > 70 ? "warn" : ""}`}
                                style={{ width: `${pct}%` }}
                              />
                            </div>
                          </div>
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
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>

        <section className="panel">
          <h3>Recent Failed / Dead-Letter Jobs</h3>
          {h.recent_failed_jobs.length === 0 ? (
            <div className="empty-state">
              <strong>All workers healthy</strong>
              <span>Zero failed or dead-letter background jobs.</span>
            </div>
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
                      <td className="muted" title={formatDateTime(job.updated_at)}>
                        {formatRelativeTime(job.updated_at)}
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
