import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Check,
  CheckCircle2,
  Copy,
  Download,
  RefreshCw,
  RotateCcw,
  Search,
  X,
} from "lucide-react";
import {
  adminApi,
  AdminApiError,
  downloadCsv,
  formatDateTime,
  formatRelativeTime,
} from "../api/client";
import { ReasonModal } from "../components/ReasonModal";

const SEVERITY_PILLS = [
  { id: "all", label: "All" },
  { id: "error", label: "5xx Errors" },
  { id: "warning", label: "4xx Warnings" },
];

const RESOLVED_PILLS = [
  { id: "open", label: "Open" },
  { id: "resolved", label: "Resolved" },
  { id: "all", label: "All" },
];

export function ErrorLogsPage() {
  const qc = useQueryClient();
  const [search, setSearch] = useState("");
  const [severity, setSeverity] = useState("all");
  const [feature, setFeature] = useState("all");
  const [resolved, setResolved] = useState("open");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [pendingAction, setPendingAction] = useState<{
    id: string;
    nextResolved: boolean;
  } | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !pendingAction) setSelectedId(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [pendingAction]);

  const listQuery = useQuery({
    queryKey: ["admin-error-logs", search, severity, feature, resolved],
    queryFn: () => adminApi.listErrorLogs(search, severity, feature, resolved, 100, 0),
    refetchInterval: 30_000,
  });

  const detailQuery = useQuery({
    queryKey: ["admin-error-log-detail", selectedId],
    queryFn: () => adminApi.errorLogDetail(selectedId!),
    enabled: !!selectedId,
  });

  const resolveMutation = useMutation({
    mutationFn: ({
      id,
      nextResolved,
      reason,
    }: {
      id: string;
      nextResolved: boolean;
      reason: string;
    }) =>
      nextResolved
        ? adminApi.resolveErrorLog(id, reason)
        : adminApi.reopenErrorLog(id, reason),
    onSuccess: () => {
      setPendingAction(null);
      setActionError(null);
      void qc.invalidateQueries({ queryKey: ["admin-error-logs"] });
      void qc.invalidateQueries({ queryKey: ["admin-open-errors-badge"] });
      void qc.invalidateQueries({ queryKey: ["admin-error-log-detail", selectedId] });
    },
    onError: (err) => {
      setActionError(err instanceof AdminApiError ? err.message : "Action failed.");
    },
  });

  const copyText = async (key: string, value: string) => {
    try {
      await navigator.clipboard.writeText(value);
      setCopiedKey(key);
      window.setTimeout(() => setCopiedKey(null), 1800);
    } catch {
      // ignore
    }
  };

  const summary = listQuery.data?.summary;
  const features = listQuery.data?.features ?? [];
  const items = listQuery.data?.items ?? [];

  return (
    <div className="stack-lg">
      <div className="page-head">
        <div>
          <h2>Error Logs &amp; Failure Inspector</h2>
          <p className="muted">
            Live one-line stream of backend errors with user email, feature, and exact failing file &amp; line. Click any row for the full trace.
          </p>
        </div>
        <div className="badge-row">
          <button
            type="button"
            className="btn ghost"
            onClick={() => listQuery.refetch()}
            disabled={listQuery.isFetching}
          >
            <RefreshCw size={15} />
            Refresh
          </button>
          <button
            type="button"
            className="btn ghost"
            onClick={() =>
              void downloadCsv("/error-logs/export.csv", "platform-error-logs.csv", {
                search,
                severity,
                feature,
                resolved,
              })
            }
          >
            <Download size={15} />
            Export CSV
          </button>
        </div>
      </div>

      {summary && (
        <section className="kpi-grid">
          <div className="kpi-card">
            <span className="kpi-top">Open Errors</span>
            <strong>{summary.open_count}</strong>
            <small>Unresolved incidents</small>
          </div>
          <div className="kpi-card">
            <span className="kpi-top">Errors (24h)</span>
            <strong>{summary.errors_24h}</strong>
            <small>All 4xx + 5xx events</small>
          </div>
          <div className="kpi-card accent">
            <span className="kpi-top">5xx Server Crashes (24h)</span>
            <strong>{summary.critical_5xx_24h}</strong>
            <small>Unhandled / DB failures</small>
          </div>
          <div className="kpi-card">
            <span className="kpi-top">Affected Users (24h)</span>
            <strong>{summary.affected_users_24h}</strong>
            <small>Unique logged-in emails</small>
          </div>
        </section>
      )}

      <div className="toolbar">
        <div className="toolbar-left">
          <div className="search-box">
            <Search size={15} />
            <input
              type="search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search email, support ref, file, route, or message…"
            />
          </div>
          <div className="pill-tabs" role="tablist" aria-label="Severity filter">
            {SEVERITY_PILLS.map((p) => (
              <button
                key={p.id}
                type="button"
                role="tab"
                aria-selected={severity === p.id}
                className={`pill-tab ${severity === p.id ? "is-active" : ""}`}
                onClick={() => setSeverity(p.id)}
              >
                {p.label}
              </button>
            ))}
          </div>
          <div className="pill-tabs" role="tablist" aria-label="Resolution status">
            {RESOLVED_PILLS.map((p) => (
              <button
                key={p.id}
                type="button"
                role="tab"
                aria-selected={resolved === p.id}
                className={`pill-tab ${resolved === p.id ? "is-active" : ""}`}
                onClick={() => setResolved(p.id)}
              >
                {p.label}
              </button>
            ))}
          </div>
          {features.length > 0 && (
            <select
              value={feature}
              onChange={(e) => setFeature(e.target.value)}
              aria-label="Feature filter"
            >
              <option value="all">All features</option>
              {features.map((f) => (
                <option key={f} value={f}>
                  {f}
                </option>
              ))}
            </select>
          )}
        </div>
        <span className="muted">{listQuery.data?.total ?? 0} errors</span>
      </div>

      <section className="panel">
        {listQuery.isPending ? (
          <div className="loading-box">Loading live error logs…</div>
        ) : items.length === 0 ? (
          <div className="empty-state">
            <strong>All clear — zero matching error logs</strong>
            <span>Any API, database, or unhandled runtime error will stream here automatically.</span>
          </div>
        ) : (
          <div className="table-wrap">
            <table className="error-stream-table">
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Status</th>
                  <th>User Email</th>
                  <th>Feature</th>
                  <th>Exact Failure Line</th>
                  <th>Message</th>
                </tr>
              </thead>
              <tbody>
                {items.map((row) => {
                  const loc = row.source_file
                    ? `${row.source_file}${row.source_line ? `:${row.source_line}` : ""}`
                    : `${row.method} ${row.path}`;
                  return (
                    <tr
                      key={row.id}
                      className={`clickable error-sev-${row.severity} ${selectedId === row.id ? "is-selected" : ""}`}
                      onClick={() => setSelectedId(row.id)}
                    >
                      <td className="nowrap muted" title={formatDateTime(row.created_at)}>
                        {formatRelativeTime(row.created_at)}
                      </td>
                      <td className="nowrap">
                        <span
                          className={`badge ${row.status_code >= 500 ? "status-danger" : "status-pending"}`}
                        >
                          {row.status_code} · {row.error_code}
                        </span>
                      </td>
                      <td className="nowrap">
                        <strong>{row.user_email || "Anonymous"}</strong>
                      </td>
                      <td className="nowrap">
                        <span className="badge">{row.feature}</span>
                      </td>
                      <td className="mono nowrap truncate-cell" title={loc}>
                        {loc}
                      </td>
                      <td className="truncate-cell" title={row.message}>
                        {row.message}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {selectedId && (
        <aside className="drawer-backdrop" onClick={() => setSelectedId(null)}>
          <div className="drawer wide" onClick={(e) => e.stopPropagation()}>
            <div className="drawer-head">
              <div>
                <div className="badge-row" style={{ marginBottom: "6px" }}>
                  {detailQuery.data && (
                    <>
                      <span
                        className={`badge ${detailQuery.data.status_code >= 500 ? "status-danger" : "status-pending"}`}
                      >
                        HTTP {detailQuery.data.status_code} · {detailQuery.data.error_code}
                      </span>
                      <span className="badge">{detailQuery.data.feature}</span>
                      <span
                        className={`badge ${detailQuery.data.resolved ? "status-active" : "status-danger"}`}
                      >
                        {detailQuery.data.resolved ? "Resolved" : "Open"}
                      </span>
                    </>
                  )}
                </div>
                <h3>{detailQuery.data?.error_type || "Error details"}</h3>
                <p className="muted">
                  {detailQuery.data ? formatDateTime(detailQuery.data.created_at) : ""}
                </p>
              </div>
              <button
                type="button"
                className="icon-btn"
                onClick={() => setSelectedId(null)}
                aria-label="Close"
              >
                <X size={18} />
              </button>
            </div>

            {detailQuery.isPending || !detailQuery.data ? (
              <div className="loading-box">Loading full error details…</div>
            ) : (
              <div className="stack-lg">
                <div className="action-strip">
                  <button
                    type="button"
                    className={`btn sm ${detailQuery.data.resolved ? "ghost" : "primary"}`}
                    onClick={() =>
                      setPendingAction({
                        id: detailQuery.data.id,
                        nextResolved: !detailQuery.data.resolved,
                      })
                    }
                  >
                    {detailQuery.data.resolved ? (
                      <>
                        <RotateCcw size={14} /> Reopen error
                      </>
                    ) : (
                      <>
                        <CheckCircle2 size={14} /> Mark resolved
                      </>
                    )}
                  </button>
                  {detailQuery.data.request_id && (
                    <button
                      type="button"
                      className="btn ghost sm"
                      onClick={() =>
                        void copyText("ref", detailQuery.data.request_id || "")
                      }
                    >
                      {copiedKey === "ref" ? <Check size={14} /> : <Copy size={14} />}
                      {copiedKey === "ref" ? "Copied ref" : "Copy Support Ref"}
                    </button>
                  )}
                </div>

                <div className="subpanel stack-sm">
                  <h4>Error Message</h4>
                  <p className="error-msg-box">{detailQuery.data.message}</p>
                </div>

                <div className="detail-grid">
                  <div>
                    <span className="muted">User Email</span>
                    <strong>{detailQuery.data.user_email || "Anonymous / Pre-auth"}</strong>
                  </div>
                  <div>
                    <span className="muted">Workspace</span>
                    <strong>{detailQuery.data.workspace_name || "—"}</strong>
                  </div>
                  <div>
                    <span className="muted">Endpoint</span>
                    <strong className="mono">
                      {detailQuery.data.method} {detailQuery.data.path}
                    </strong>
                  </div>
                  <div>
                    <span className="muted">Support Reference</span>
                    <strong className="mono">{detailQuery.data.request_id || "—"}</strong>
                  </div>
                </div>

                <div className="subpanel stack-sm">
                  <h4>Exact Failure Line</h4>
                  <div className="mono">
                    <strong>File:</strong> {detailQuery.data.source_file || "Unavailable"}
                    {detailQuery.data.source_line ? `:${detailQuery.data.source_line}` : ""}
                  </div>
                  {detailQuery.data.source_function && (
                    <div className="mono">
                      <strong>Function:</strong> {detailQuery.data.source_function}()
                    </div>
                  )}
                  {detailQuery.data.code_line && (
                    <pre className="code-snippet">{detailQuery.data.code_line}</pre>
                  )}
                </div>

                {detailQuery.data.traceback_text && (
                  <div className="stack-sm">
                    <div className="row-between">
                      <h4>Full Stack Trace (Scrubbed)</h4>
                      <button
                        type="button"
                        className="btn ghost sm"
                        onClick={() =>
                          void copyText("tb", detailQuery.data.traceback_text || "")
                        }
                      >
                        {copiedKey === "tb" ? <Check size={13} /> : <Copy size={13} />}
                        {copiedKey === "tb" ? "Copied" : "Copy trace"}
                      </button>
                    </div>
                    <pre className="trace-box">{detailQuery.data.traceback_text}</pre>
                  </div>
                )}

                <div className="stack-sm">
                  <h4>Request Context &amp; Diagnostics</h4>
                  <pre className="trace-box">
                    {JSON.stringify(detailQuery.data.details || {}, null, 2)}
                  </pre>
                </div>
              </div>
            )}
          </div>
        </aside>
      )}

      {pendingAction && (
        <ReasonModal
          title={pendingAction.nextResolved ? "Mark error resolved" : "Reopen error"}
          description="Record a short note (e.g. fix commit SHA or root cause) for the Admin Audit Log."
          confirmLabel={pendingAction.nextResolved ? "Resolve" : "Reopen"}
          busy={resolveMutation.isPending}
          error={actionError}
          onClose={() => {
            setPendingAction(null);
            setActionError(null);
          }}
          onConfirm={(reason) =>
            resolveMutation.mutate({
              id: pendingAction.id,
              nextResolved: pendingAction.nextResolved,
              reason,
            })
          }
        />
      )}
    </div>
  );
}
