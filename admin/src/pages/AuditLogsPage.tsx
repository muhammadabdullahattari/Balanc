import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ScrollText, Search } from "lucide-react";
import { adminApi, formatDateTime, formatRelativeTime } from "../api/client";

export function AuditLogsPage() {
  const [q, setQ] = useState("");
  const query = useQuery({
    queryKey: ["admin-audit-logs", q],
    queryFn: () => adminApi.auditLogs(q, 100, 0),
  });

  const items = query.data?.items ?? [];

  return (
    <div className="stack-lg">
      <div className="page-head">
        <div>
          <h2>Admin Audit Log</h2>
          <p className="muted">
            Immutable, append-only trail of every admin sign-in, CSV export, and support or billing action.
          </p>
        </div>
      </div>

      <div className="toolbar">
        <div className="search-box">
          <Search size={15} />
          <input
            type="search"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Filter by action, admin email, or reason…"
          />
        </div>
        <span className="muted">{query.data?.total ?? 0} entries</span>
      </div>

      <section className="panel">
        {query.isPending ? (
          <div className="loading-box">Loading audit history…</div>
        ) : items.length === 0 ? (
          <div className="empty-state">
            <ScrollText size={28} />
            <strong>No audit log entries match this filter</strong>
            <span className="muted">Try clearing your search query.</span>
          </div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>When</th>
                  <th>Admin</th>
                  <th>Action</th>
                  <th>Target</th>
                  <th>Reason</th>
                  <th>IP</th>
                </tr>
              </thead>
              <tbody>
                {items.map((log) => (
                  <tr key={log.id}>
                    <td title={formatDateTime(log.created_at)}>
                      <div>{formatRelativeTime(log.created_at)}</div>
                      <small className="muted">{formatDateTime(log.created_at)}</small>
                    </td>
                    <td>
                      <div>{log.admin_email}</div>
                      <small className="muted">{log.admin_role}</small>
                    </td>
                    <td>
                      <span className="badge mono">{log.action}</span>
                    </td>
                    <td className="mono">
                      {log.target_type}
                      {log.target_id ? ` · ${log.target_id.slice(0, 8)}` : ""}
                    </td>
                    <td>{log.reason || "—"}</td>
                    <td className="mono">{log.ip_address || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
