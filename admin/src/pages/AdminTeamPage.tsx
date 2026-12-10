import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Eye, EyeOff, KeyRound, ShieldCheck, UserPlus } from "lucide-react";
import {
  adminApi,
  AdminApiError,
  formatDateTime,
  formatRelativeTime,
  type AdminProfile,
  type AdminRole,
} from "../api/client";
import { ReasonModal } from "../components/ReasonModal";

interface AdminTeamPageProps {
  currentAdmin: AdminProfile;
}

export function AdminTeamPage({ currentAdmin }: AdminTeamPageProps) {
  const qc = useQueryClient();
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [role, setRole] = useState<AdminRole>("support_ops");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [reason, setReason] = useState("");
  const [notice, setNotice] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  const [pendingAction, setPendingAction] = useState<{
    kind: "toggle" | "reset_mfa";
    target: AdminProfile;
  } | null>(null);
  const [modalError, setModalError] = useState<string | null>(null);

  const query = useQuery({
    queryKey: ["admin-team"],
    queryFn: () => adminApi.listAdmins(),
  });

  const createMutation = useMutation({
    mutationFn: () =>
      adminApi.createAdmin({
        email: email.trim(),
        name: name.trim(),
        role,
        password,
        reason: reason.trim(),
      }),
    onSuccess: (created) => {
      setEmail("");
      setName("");
      setPassword("");
      setReason("");
      setFormError(null);
      setNotice(
        `Added ${created.email} (${created.role}). They will be prompted to set up 2FA on first sign-in.`,
      );
      void qc.invalidateQueries({ queryKey: ["admin-team"] });
    },
    onError: (err) => {
      setFormError(err instanceof AdminApiError ? err.message : "Could not create admin.");
    },
  });

  const memberActionMutation = useMutation({
    mutationFn: async ({
      kind,
      target,
      auditReason,
    }: {
      kind: "toggle" | "reset_mfa";
      target: AdminProfile;
      auditReason: string;
    }) => {
      if (kind === "reset_mfa") {
        return adminApi.resetAdminMfa(target.id, auditReason);
      }
      return adminApi.updateAdmin(target.id, { active: !target.active, reason: auditReason });
    },
    onSuccess: () => {
      setPendingAction(null);
      setModalError(null);
      void qc.invalidateQueries({ queryKey: ["admin-team"] });
    },
    onError: (err) => {
      setModalError(err instanceof AdminApiError ? err.message : "Action failed.");
    },
  });

  const handleCreate = (e: FormEvent) => {
    e.preventDefault();
    setFormError(null);
    createMutation.mutate();
  };

  const admins = query.data?.items ?? [];

  return (
    <div className="stack-lg">
      <div className="page-head">
        <div>
          <h2>Admin Team &amp; Roles</h2>
          <p className="muted">
            Super Admin only. Every new admin must complete TOTP 2FA QR enrollment on their first sign-in.
          </p>
        </div>
      </div>

      {notice && <div className="alert info">{notice}</div>}

      <section className="panel">
        <h3>Add Platform Admin</h3>
        {formError && <div className="alert error">{formError}</div>}
        <form className="stack" onSubmit={handleCreate}>
          <div className="form-row">
            <label className="field">
              <span>Full name</span>
              <input
                type="text"
                required
                minLength={2}
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Ayesha Khan"
              />
            </label>
            <label className="field">
              <span>Email</span>
              <input
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="ops@company.com"
              />
            </label>
            <label className="field">
              <span>Role</span>
              <select value={role} onChange={(e) => setRole(e.target.value as AdminRole)}>
                <option value="support_ops">Support Ops (read + user/quota actions)</option>
                <option value="billing_viewer">Billing Viewer (read-only + CSV export)</option>
                <option value="super_admin">Super Admin (full access)</option>
              </select>
            </label>
          </div>
          <div className="form-row">
            <div className="field">
              <label htmlFor="admin-temp-password">
                Temporary password (15+ chars, upper/lower/digit/symbol)
              </label>
              <div className="input-with-action">
                <input
                  id="admin-temp-password"
                  type={showPassword ? "text" : "password"}
                  required
                  minLength={15}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="Generate a strong temporary password"
                />
                <button
                  type="button"
                  className="input-eye-btn"
                  onClick={() => setShowPassword((prev) => !prev)}
                  aria-label={showPassword ? "Hide password" : "Show password"}
                  tabIndex={-1}
                >
                  {showPassword ? <EyeOff size={16} /> : <Eye size={16} />}
                </button>
              </div>
            </div>
            <label className="field">
              <span>Audit reason (min 5 chars)</span>
              <input
                type="text"
                required
                minLength={5}
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                placeholder="Onboarding support engineer"
              />
            </label>
          </div>
          <div>
            <button
              type="submit"
              className="btn primary"
              disabled={createMutation.isPending || reason.trim().length < 5}
            >
              <UserPlus size={15} />
              {createMutation.isPending ? "Creating…" : "Create Admin"}
            </button>
          </div>
        </form>
      </section>

      <section className="panel">
        <div className="panel-head">
          <h3>Platform Admins ({admins.length})</h3>
        </div>
        {query.isPending ? (
          <div className="loading-box">Loading admin team…</div>
        ) : admins.length === 0 ? (
          <div className="empty-state">
            <ShieldCheck size={28} />
            <strong>No platform admins found</strong>
          </div>
        ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Admin</th>
                <th>Role</th>
                <th>2FA</th>
                <th>Status</th>
                <th>Last Login</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {admins.map((a) => (
                <tr key={a.id}>
                  <td>
                    <div className="user-cell">
                      <span className="avatar-circle" aria-hidden="true">
                        {(a.name || a.email).slice(0, 1).toUpperCase()}
                      </span>
                      <div>
                        <strong>{a.name}</strong>
                        <div className="muted">{a.email}</div>
                      </div>
                    </div>
                  </td>
                  <td>
                    <span className="badge">{a.role}</span>
                  </td>
                  <td>
                    <span className={`badge ${a.mfa_verified ? "status-active" : "status-warn"}`}>
                      {a.mfa_verified ? "Enrolled" : "Pending setup"}
                    </span>
                  </td>
                  <td>
                    <span className={`badge ${a.active ? "status-active" : "status-danger"}`}>
                      {a.active ? "Active" : "Disabled"}
                    </span>
                  </td>
                  <td title={formatDateTime(a.last_login_at)}>
                    {formatRelativeTime(a.last_login_at)}
                  </td>
                  <td>
                    <div className="badge-row">
                      <button
                        type="button"
                        className="btn ghost sm"
                        onClick={() => setPendingAction({ kind: "reset_mfa", target: a })}
                      >
                        <KeyRound size={13} /> Reset 2FA
                      </button>
                      {a.id !== currentAdmin.id && (
                        <button
                          type="button"
                          className={`btn sm ${a.active ? "danger" : "primary"}`}
                          onClick={() => setPendingAction({ kind: "toggle", target: a })}
                        >
                          {a.active ? "Deactivate" : "Reactivate"}
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        )}
      </section>

      {pendingAction && (
        <ReasonModal
          title={
            pendingAction.kind === "reset_mfa"
              ? `Reset 2FA for ${pendingAction.target.email}`
              : `${pendingAction.target.active ? "Deactivate" : "Reactivate"} ${pendingAction.target.email}`
          }
          description="Active sessions for this admin will be immediately revoked and logged."
          confirmLabel="Confirm"
          danger
          busy={memberActionMutation.isPending}
          error={modalError}
          onClose={() => {
            setPendingAction(null);
            setModalError(null);
          }}
          onConfirm={(auditReason) =>
            memberActionMutation.mutate({
              kind: pendingAction.kind,
              target: pendingAction.target,
              auditReason,
            })
          }
        />
      )}
    </div>
  );
}
