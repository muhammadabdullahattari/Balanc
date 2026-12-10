import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, Search, ShieldOff, CheckCircle2, LogOut, X } from "lucide-react";
import {
  adminApi,
  AdminApiError,
  downloadCsv,
  formatDateTime,
  type AdminRole,
} from "../api/client";
import { ReasonModal } from "../components/ReasonModal";

interface UsersPageProps {
  role: AdminRole;
}

type UserActionKind = "suspend" | "unsuspend" | "revoke" | "verify";

export function UsersPage({ role }: UsersPageProps) {
  const qc = useQueryClient();
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("all");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [pendingAction, setPendingAction] = useState<{
    kind: UserActionKind;
    email: string;
    userId: string;
  } | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const canWrite = role === "super_admin" || role === "support_ops";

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

  const items = listQuery.data?.items ?? [];

  return (
    <div className="stack-lg">
      <div className="page-head">
        <div>
          <h2>Users &amp; Login Activity</h2>
          <p className="muted">
            Every registered account, login timestamps, active sessions, 2FA/Google status, and linked workspaces.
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
        <div className="search-box">
          <Search size={15} />
          <input
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Filter by email address…"
          />
        </div>
        <select value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Status filter">
          <option value="all">All users</option>
          <option value="verified">Verified</option>
          <option value="unverified">Unverified</option>
          <option value="suspended">Suspended</option>
          <option value="mfa">2FA enabled</option>
        </select>
        <span className="muted">{listQuery.data?.total ?? 0} total</span>
      </div>

      <section className="panel">
        {listQuery.isPending ? (
          <div className="loading-box">Loading users…</div>
        ) : items.length === 0 ? (
          <p className="muted">No users match this filter.</p>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Email</th>
                  <th>Status</th>
                  <th>Security</th>
                  <th>Workspaces</th>
                  <th>Sessions</th>
                  <th>Last Login</th>
                  <th>Joined</th>
                </tr>
              </thead>
              <tbody>
                {items.map((u) => (
                  <tr
                    key={u.id}
                    className={`clickable ${selectedId === u.id ? "is-selected" : ""}`}
                    onClick={() => setSelectedId(u.id)}
                  >
                    <td>
                      <strong>{u.email}</strong>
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
                        {u.mfa_enabled && <span className="badge">2FA</span>}
                        {u.google_linked && <span className="badge">Google</span>}
                        {!u.mfa_enabled && !u.google_linked && <span className="muted">Password</span>}
                      </div>
                    </td>
                    <td>{u.workspace_count}</td>
                    <td>{u.active_sessions} live</td>
                    <td>{formatDateTime(u.last_login_at)}</td>
                    <td>{formatDateTime(u.created_at)}</td>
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
              <div>
                <h3>{detailQuery.data?.email || "User details"}</h3>
                <p className="muted mono">{selectedId}</p>
              </div>
              <button type="button" className="icon-btn" onClick={() => setSelectedId(null)} aria-label="Close">
                <X size={18} />
              </button>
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

                <div>
                  <h4>Workspaces ({detailQuery.data.workspaces.length})</h4>
                  {detailQuery.data.workspaces.length === 0 ? (
                    <p className="muted">This user has not created or joined a workspace yet.</p>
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
                  )}
                </div>

                <div>
                  <h4>Recent Login History ({detailQuery.data.login_events.length})</h4>
                  {detailQuery.data.login_events.length === 0 ? (
                    <p className="muted">No recorded login events since tracking started.</p>
                  ) : (
                    <div className="table-wrap">
                      <table>
                        <thead>
                          <tr>
                            <th>When</th>
                            <th>Method</th>
                            <th>IP</th>
                          </tr>
                        </thead>
                        <tbody>
                          {detailQuery.data.login_events.map((ev) => (
                            <tr key={ev.id}>
                              <td>{formatDateTime(ev.created_at)}</td>
                              <td>
                                <span className="badge">{ev.auth_method}</span>
                              </td>
                              <td className="mono">{ev.ip_address || "—"}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>

                <div>
                  <h4>Sessions ({detailQuery.data.sessions.length})</h4>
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
                              <span className={`badge ${s.active ? "status-active" : "status-canceled"}`}>
                                {s.active ? "Active" : "Ended"}
                              </span>
                            </td>
                            <td>{s.mfa ? "Yes" : "No"}</td>
                            <td>{formatDateTime(s.last_seen_at)}</td>
                            <td>{formatDateTime(s.expires_at)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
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
          description="This action is immediately applied and permanently logged in the Admin Audit Log."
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
