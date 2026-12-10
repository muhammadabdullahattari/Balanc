import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  Copy,
  Check,
  Download,
  LogOut,
  Search,
  ShieldOff,
  X,
} from "lucide-react";
import {
  adminApi,
  AdminApiError,
  downloadCsv,
  formatDateTime,
  formatRelativeTime,
  type AdminRole,
} from "../api/client";
import { ReasonModal } from "../components/ReasonModal";

interface UsersPageProps {
  role: AdminRole;
}

type UserActionKind = "suspend" | "unsuspend" | "revoke" | "verify";
type UserDrawerTab = "workspaces" | "logins" | "sessions";

const STATUS_PILLS = [
  { id: "all", label: "All" },
  { id: "verified", label: "Verified" },
  { id: "unverified", label: "Unverified" },
  { id: "suspended", label: "Suspended" },
  { id: "mfa", label: "2FA Enabled" },
];

export function UsersPage({ role }: UsersPageProps) {
  const qc = useQueryClient();
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("all");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [drawerTab, setDrawerTab] = useState<UserDrawerTab>("workspaces");
  const [copied, setCopied] = useState(false);
  const [pendingAction, setPendingAction] = useState<{
    kind: UserActionKind;
    email: string;
    userId: string;
  } | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const canWrite = role === "super_admin" || role === "support_ops";

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !pendingAction) setSelectedId(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [pendingAction]);

  const listQuery = useQuery({
    queryKey: ["admin-users", search, status],
    queryFn: () => adminApi.listUsers(search, status, 100, 0),
  });

  const detailQuery = useQuery({
    queryKey: ["admin-user-detail", selectedId],
    queryFn: () => adminApi.userDetail(selectedId!),
    enabled: !!selectedId,
  });

  const actionMutation = useMutation({
    mutationFn: async ({
      kind,
      userId,
      reason,
    }: {
      kind: UserActionKind;
      userId: string;
      reason: string;
    }) => {
      if (kind === "suspend") return adminApi.suspendUser(userId, reason);
      if (kind === "unsuspend") return adminApi.unsuspendUser(userId, reason);
      if (kind === "revoke") return adminApi.revokeUserSessions(userId, reason);
      return adminApi.verifyUserEmail(userId, reason);
    },
    onSuccess: () => {
      setPendingAction(null);
      setActionError(null);
      void qc.invalidateQueries({ queryKey: ["admin-users"] });
      void qc.invalidateQueries({ queryKey: ["admin-user-detail", selectedId] });
      void qc.invalidateQueries({ queryKey: ["admin-dashboard"] });
    },
    onError: (err) => {
      setActionError(err instanceof AdminApiError ? err.message : "Action failed.");
    },
  });

  const copyEmail = async (email: string) => {
    try {
      await navigator.clipboard.writeText(email);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      // ignore
    }
  };

  const items = listQuery.data?.items ?? [];

  return (
    <div className="stack-lg">
      <div className="page-head">
        <div>
          <h2>Users &amp; Login Activity</h2>
          <p className="muted">
            Every registered person, login history, active sessions, 2FA/Google status, and linked workspaces.
          </p>
        </div>
        <button
          type="button"
          className="btn ghost"
          onClick={() =>
            void downloadCsv("/users/export.csv", "platform-users.csv", { search, status })
          }
        >
          <Download size={15} />
          Export CSV
        </button>
      </div>

      <div className="toolbar">
        <div className="toolbar-left">
          <div className="search-box">
            <Search size={15} />
            <input
              type="search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search user email…"
            />
          </div>
          <div className="pill-tabs" role="tablist" aria-label="Status filter">
            {STATUS_PILLS.map((pill) => (
              <button
                key={pill.id}
                type="button"
                role="tab"
                aria-selected={status === pill.id}
                className={`pill-tab ${status === pill.id ? "is-active" : ""}`}
                onClick={() => setStatus(pill.id)}
              >
                {pill.label}
              </button>
            ))}
          </div>
        </div>
        <span className="muted">{listQuery.data?.total ?? 0} users</span>
      </div>

      <section className="panel">
        {listQuery.isPending ? (
          <div className="loading-box">Loading users…</div>
        ) : items.length === 0 ? (
          <div className="empty-state">
            <strong>No matching users</strong>
            <span>Try clearing your search or switching the status filter.</span>
          </div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>User</th>
                  <th>Status</th>
                  <th>Auth &amp; Security</th>
                  <th>Workspaces</th>
                  <th>Sessions</th>
                  <th>Last Active</th>
                  <th>Joined</th>
                </tr>
              </thead>
              <tbody>
                {items.map((u) => (
                  <tr
                    key={u.id}
                    className={`clickable ${selectedId === u.id ? "is-selected" : ""}`}
                    onClick={() => {
                      setDrawerTab("workspaces");
                      setSelectedId(u.id);
                    }}
                  >
                    <td>
                      <div className="row-center">
                        <span className="avatar-circle">{u.email.slice(0, 1)}</span>
                        <strong>{u.email}</strong>
                      </div>
                    </td>
                    <td>
                      {u.suspended ? (
                        <span className="badge status-danger">Suspended</span>
                      ) : u.verified ? (
                        <span className="badge status-active">Verified</span>
                      ) : (
                        <span className="badge status-pending">Unverified</span>
                      )}
                    </td>
                    <td>
                      <div className="badge-row">
                        {u.mfa_enabled && <span className="badge status-active">2FA</span>}
                        {u.google_linked && <span className="badge">Google</span>}
                        {!u.mfa_enabled && !u.google_linked && (
                          <span className="muted">Password</span>
                        )}
                      </div>
                    </td>
                    <td>{u.workspace_count}</td>
                    <td>
                      {u.active_sessions > 0 ? (
                        <span className="badge status-active">{u.active_sessions} live</span>
                      ) : (
                        <span className="muted">0 live</span>
                      )}
                    </td>
                    <td title={formatDateTime(u.last_login_at)}>
                      {formatRelativeTime(u.last_login_at)}
                    </td>
                    <td className="muted" title={formatDateTime(u.created_at)}>
                      {formatDateTime(u.created_at)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {selectedId && (
        <aside className="drawer-backdrop" onClick={() => setSelectedId(null)}>
          <div className="drawer" onClick={(e) => e.stopPropagation()}>
            <div className="drawer-head">
              <div className="row-center">
                <span className="avatar-circle">
                  {(detailQuery.data?.email || "?").slice(0, 1)}
                </span>
                <div>
                  <h3>{detailQuery.data?.email || "User details"}</h3>
                  <p className="muted mono">{selectedId}</p>
                </div>
              </div>
              <div className="badge-row">
                {detailQuery.data?.email && (
                  <button
                    type="button"
                    className="btn ghost sm"
                    onClick={() => void copyEmail(detailQuery.data!.email)}
                  >
                    {copied ? <Check size={13} /> : <Copy size={13} />}
                    {copied ? "Copied" : "Copy email"}
                  </button>
                )}
                <button
                  type="button"
                  className="icon-btn"
                  onClick={() => setSelectedId(null)}
                  aria-label="Close"
                >
                  <X size={17} />
                </button>
              </div>
            </div>

            {detailQuery.isPending || !detailQuery.data ? (
              <div className="loading-box">Loading account activity…</div>
            ) : (
              <div className="stack-lg">
                {canWrite && (
                  <div className="action-strip">
                    {!detailQuery.data.verified && (
                      <button
                        type="button"
                        className="btn ghost sm"
                        onClick={() =>
                          setPendingAction({
                            kind: "verify",
                            userId: detailQuery.data.id,
                            email: detailQuery.data.email,
                          })
                        }
                      >
                        <CheckCircle2 size={14} /> Verify email
                      </button>
                    )}
                    <button
                      type="button"
                      className="btn ghost sm"
                      onClick={() =>
                        setPendingAction({
                          kind: "revoke",
                          userId: detailQuery.data.id,
                          email: detailQuery.data.email,
                        })
                      }
                    >
                      <LogOut size={14} /> Force sign-out
                    </button>
                    <button
                      type="button"
                      className={`btn sm ${detailQuery.data.suspended ? "primary" : "danger"}`}
                      onClick={() =>
                        setPendingAction({
                          kind: detailQuery.data.suspended ? "unsuspend" : "suspend",
                          userId: detailQuery.data.id,
                          email: detailQuery.data.email,
                        })
                      }
                    >
                      <ShieldOff size={14} />
                      {detailQuery.data.suspended ? "Unsuspend user" : "Suspend user"}
                    </button>
                  </div>
                )}

                <div className="drawer-tabs" role="tablist">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={drawerTab === "workspaces"}
                    className={`drawer-tab ${drawerTab === "workspaces" ? "is-active" : ""}`}
                    onClick={() => setDrawerTab("workspaces")}
                  >
                    Workspaces ({detailQuery.data.workspaces.length})
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={drawerTab === "logins"}
                    className={`drawer-tab ${drawerTab === "logins" ? "is-active" : ""}`}
                    onClick={() => setDrawerTab("logins")}
                  >
                    Login History ({detailQuery.data.login_events.length})
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={drawerTab === "sessions"}
                    className={`drawer-tab ${drawerTab === "sessions" ? "is-active" : ""}`}
                    onClick={() => setDrawerTab("sessions")}
                  >
                    Sessions ({detailQuery.data.sessions.length})
                  </button>
                </div>

                {drawerTab === "workspaces" &&
                  (detailQuery.data.workspaces.length === 0 ? (
                    <div className="empty-state">
                      <strong>No workspaces yet</strong>
                      <span>This user hasn&apos;t created or joined any business workspace.</span>
                    </div>
                  ) : (
                    <div className="table-wrap">
                      <table>
                        <thead>
                          <tr>
                            <th>Workspace</th>
                            <th>Role</th>
                            <th>Plan</th>
                            <th>Status</th>
                          </tr>
                        </thead>
                        <tbody>
                          {detailQuery.data.workspaces.map((w) => (
                            <tr key={w.business_id}>
                              <td>
                                <strong>{w.name}</strong>
                                <div className="muted">
                                  {w.currency} · {w.jurisdiction}
                                </div>
                              </td>
                              <td>
                                <span className="badge">{w.role}</span>
                              </td>
                              <td>
                                <span className="badge">{w.plan}</span>
                              </td>
                              <td>
                                <span className={`badge status-${w.plan_status}`}>
                                  {w.plan_status}
                                </span>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ))}

                {drawerTab === "logins" &&
                  (detailQuery.data.login_events.length === 0 ? (
                    <div className="empty-state">
                      <strong>No login events yet</strong>
                      <span>Sign-ins after login tracking was enabled appear here.</span>
                    </div>
                  ) : (
                    <div className="table-wrap">
                      <table>
                        <thead>
                          <tr>
                            <th>When</th>
                            <th>Method</th>
                            <th>IP Address</th>
                          </tr>
                        </thead>
                        <tbody>
                          {detailQuery.data.login_events.map((ev) => (
                            <tr key={ev.id}>
                              <td title={formatDateTime(ev.created_at)}>
                                {formatRelativeTime(ev.created_at)}
                              </td>
                              <td>
                                <span className="badge">
                                  {ev.auth_method.replace("_", " + ")}
                                </span>
                              </td>
                              <td className="mono muted">{ev.ip_address || "—"}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ))}

                {drawerTab === "sessions" && (
                  <div className="table-wrap">
                    <table>
                      <thead>
                        <tr>
                          <th>State</th>
                          <th>MFA</th>
                          <th>Last Seen</th>
                          <th>Expires</th>
                        </tr>
                      </thead>
                      <tbody>
                        {detailQuery.data.sessions.map((s) => (
                          <tr key={s.id}>
                            <td>
                              <span
                                className={`badge ${s.active ? "status-active" : "status-canceled"}`}
                              >
                                {s.active ? "Active" : "Ended"}
                              </span>
                            </td>
                            <td>{s.mfa ? "Yes" : "No"}</td>
                            <td title={formatDateTime(s.last_seen_at)}>
                              {formatRelativeTime(s.last_seen_at)}
                            </td>
                            <td className="muted">{formatDateTime(s.expires_at)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            )}
          </div>
        </aside>
      )}

      {pendingAction && (
        <ReasonModal
          title={
            pendingAction.kind === "suspend"
              ? `Suspend ${pendingAction.email}`
              : pendingAction.kind === "unsuspend"
                ? `Unsuspend ${pendingAction.email}`
                : pendingAction.kind === "revoke"
                  ? `Force sign-out ${pendingAction.email}`
                  : `Verify email for ${pendingAction.email}`
          }
          description="This action takes effect immediately and is permanently written to the Admin Audit Log."
          confirmLabel="Confirm action"
          danger={pendingAction.kind === "suspend" || pendingAction.kind === "revoke"}
          busy={actionMutation.isPending}
          error={actionError}
          onClose={() => {
            setPendingAction(null);
            setActionError(null);
          }}
          onConfirm={(reason) =>
            actionMutation.mutate({
              kind: pendingAction.kind,
              userId: pendingAction.userId,
              reason,
            })
          }
        />
      )}
    </div>
  );
}
