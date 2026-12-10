import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, Search, X } from "lucide-react";
import {
  adminApi,
  AdminApiError,
  downloadCsv,
  formatDateTime,
  formatMoney,
  type AdminRole,
  type PlanTier,
} from "../api/client";

interface WorkspacesPageProps {
  role: AdminRole;
}

export function WorkspacesPage({ role }: WorkspacesPageProps) {
  const qc = useQueryClient();
  const [search, setSearch] = useState("");
  const [planFilter, setPlanFilter] = useState("all");
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const [overridePlan, setOverridePlan] = useState<PlanTier>("growth");
  const [overrideStatus, setOverrideStatus] = useState<"active" | "revoked">("active");
  const [overrideReason, setOverrideReason] = useState("");

  const [quotaTier, setQuotaTier] = useState<"starter" | "growth" | "enterprise" | "sovereign">("growth");
  const [quotaPages, setQuotaPages] = useState(50000);
  const [quotaAi, setQuotaAi] = useState(500);
  const [quotaStorage, setQuotaStorage] = useState(250);
  const [quotaReason, setQuotaReason] = useState("");
  const [feedback, setFeedback] = useState<string | null>(null);

  const isSuper = role === "super_admin";
  const canEditQuotas = role === "super_admin" || role === "support_ops";

  const listQuery = useQuery({
    queryKey: ["admin-workspaces", search, planFilter],
    queryFn: () => adminApi.listWorkspaces(search, planFilter, 100, 0),
  });

  const detailQuery = useQuery({
    queryKey: ["admin-workspace-detail", selectedId],
    queryFn: async () => {
      const res = await adminApi.workspaceDetail(selectedId!);
      setQuotaTier(res.quotas.service_tier);
      setQuotaPages(res.quotas.daily_page_quota);
      setQuotaAi(Number(res.quotas.monthly_ai_budget_usd));
      setQuotaStorage(res.quotas.storage_quota_gb);
      if (res.plan_override) {
        setOverridePlan(res.plan_override.plan);
        setOverrideStatus(res.plan_override.status);
      }
      return res;
    },
    enabled: !!selectedId,
  });

  const overrideMutation = useMutation({
    mutationFn: () =>
      adminApi.overridePlan(selectedId!, {
        plan: overridePlan,
        status: overrideStatus,
        reason: overrideReason.trim(),
      }),
    onSuccess: () => {
      setOverrideReason("");
      setFeedback("Workspace plan override saved and logged.");
      void qc.invalidateQueries({ queryKey: ["admin-workspaces"] });
      void qc.invalidateQueries({ queryKey: ["admin-workspace-detail", selectedId] });
      void qc.invalidateQueries({ queryKey: ["admin-subscriptions"] });
    },
    onError: (err) => {
      setFeedback(err instanceof AdminApiError ? err.message : "Failed to save plan override.");
    },
  });

  const quotaMutation = useMutation({
    mutationFn: () =>
      adminApi.updateQuotas(selectedId!, {
        service_tier: quotaTier,
        daily_page_quota: Number(quotaPages),
        monthly_ai_budget_usd: Number(quotaAi),
        storage_quota_gb: Number(quotaStorage),
        reason: quotaReason.trim(),
      }),
    onSuccess: () => {
      setQuotaReason("");
      setFeedback("Workspace quotas updated and logged.");
      void qc.invalidateQueries({ queryKey: ["admin-workspace-detail", selectedId] });
      void qc.invalidateQueries({ queryKey: ["admin-workspaces"] });
    },
    onError: (err) => {
      setFeedback(err instanceof AdminApiError ? err.message : "Failed to update quotas.");
    },
  });

  const submitOverride = (e: FormEvent) => {
    e.preventDefault();
    if (overrideReason.trim().length < 5) return;
    overrideMutation.mutate();
  };

  const submitQuota = (e: FormEvent) => {
    e.preventDefault();
    if (quotaReason.trim().length < 5) return;
    quotaMutation.mutate();
  };

  const items = listQuery.data?.items ?? [];

  return (
    <div className="stack-lg">
      <div className="page-head">
        <div>
          <h2>Workspaces &amp; Teams</h2>
          <p className="muted">
            All created businesses, owners, member rosters, purchased plans, and usage counts (zero private accounting figures).
          </p>
        </div>
        <button
          type="button"
          className="btn ghost"
          onClick={() =>
            void downloadCsv("/workspaces/export.csv", "platform-workspaces.csv", {
              search,
              plan: planFilter,
            })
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
            placeholder="Search workspace name or owner email…"
          />
        </div>
        <select
          value={planFilter}
          onChange={(e) => setPlanFilter(e.target.value)}
          aria-label="Plan filter"
        >
          <option value="all">All plans</option>
          <option value="paid">Paid / Comped</option>
          <option value="unpaid">Unpaid / Free</option>
          <option value="starter">Starter</option>
          <option value="growth">Growth</option>
          <option value="enterprise">Enterprise</option>
        </select>
        <span className="muted">{listQuery.data?.total ?? 0} workspaces</span>
      </div>

      <section className="panel">
        {listQuery.isPending ? (
          <div className="loading-box">Loading workspaces…</div>
        ) : items.length === 0 ? (
          <p className="muted">No workspaces found.</p>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Workspace</th>
                  <th>Owner</th>
                  <th>Members</th>
                  <th>Plan</th>
                  <th>Status</th>
                  <th className="num">Last Paid</th>
                  <th>Created</th>
                </tr>
              </thead>
              <tbody>
                {items.map((w) => (
                  <tr
                    key={w.id}
                    className={`clickable ${selectedId === w.id ? "is-selected" : ""}`}
                    onClick={() => {
                      setFeedback(null);
                      setSelectedId(w.id);
                    }}
                  >
                    <td>
                      <strong>{w.name}</strong>
                      <div className="muted">
                        {w.currency} · {w.jurisdiction} · {w.basis}
                      </div>
                    </td>
                    <td>{w.owner_email || "—"}</td>
                    <td>{w.member_count}</td>
                    <td>
                      <span className="badge">{w.plan}</span>
                    </td>
                    <td>
                      <span className={`badge status-${w.plan_status}`}>{w.plan_status}</span>
                    </td>
                    <td className="num">
                      {w.last_amount_paid ? formatMoney(w.last_amount_paid, w.billing_currency) : "—"}
                    </td>
                    <td>{formatDateTime(w.created_at)}</td>
                  </tr>
                ))}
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
                <h3>{detailQuery.data?.name || "Workspace details"}</h3>
                <p className="muted mono">{selectedId}</p>
              </div>
              <button type="button" className="icon-btn" onClick={() => setSelectedId(null)} aria-label="Close">
                <X size={18} />
              </button>
            </div>

            {feedback && <div className="alert info">{feedback}</div>}

            {detailQuery.isPending || !detailQuery.data ? (
              <div className="loading-box">Loading workspace metadata…</div>
            ) : (
              <div className="stack-lg">
                <div className="mini-kpis">
                  <div className="mini-kpi">
                    <span>Accounts</span>
                    <strong>{detailQuery.data.activity_counts.accounts}</strong>
                  </div>
                  <div className="mini-kpi">
                    <span>Journals</span>
                    <strong>{detailQuery.data.activity_counts.journals}</strong>
                  </div>
                  <div className="mini-kpi">
                    <span>Documents</span>
                    <strong>{detailQuery.data.activity_counts.documents}</strong>
                  </div>
                  <div className="mini-kpi">
                    <span>AI Runs</span>
                    <strong>{detailQuery.data.activity_counts.ai_runs}</strong>
                  </div>
                </div>

                <div>
                  <h4>Team Members ({detailQuery.data.members.length})</h4>
                  <div className="table-wrap">
                    <table>
                      <thead>
                        <tr>
                          <th>Email</th>
                          <th>Role</th>
                          <th>Posting</th>
                          <th>State</th>
                        </tr>
                      </thead>
                      <tbody>
                        {detailQuery.data.members.map((m) => (
                          <tr key={m.user_id}>
                            <td>{m.email}</td>
                            <td>
                              <span className="badge">{m.role}</span>
                            </td>
                            <td>{m.can_post ? "Allowed" : "No"}</td>
                            <td>
                              <span className={`badge ${m.active ? "status-active" : "status-canceled"}`}>
                                {m.active ? "Active" : "Inactive"}
                              </span>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>

                {isSuper && (
                  <form className="subpanel stack" onSubmit={submitOverride}>
                    <h4>Grant / Override Plan (Super Admin)</h4>
                    <div className="form-row">
                      <label className="field">
                        <span>Plan tier</span>
                        <select
                          value={overridePlan}
                          onChange={(e) => setOverridePlan(e.target.value as PlanTier)}
                        >
                          <option value="starter">Starter</option>
                          <option value="growth">Growth</option>
                          <option value="enterprise">Enterprise</option>
                        </select>
                      </label>
                      <label className="field">
                        <span>Override status</span>
                        <select
                          value={overrideStatus}
                          onChange={(e) =>
                            setOverrideStatus(e.target.value as "active" | "revoked")
                          }
                        >
                          <option value="active">Active (Comp / Grant)</option>
                          <option value="revoked">Revoked</option>
                        </select>
                      </label>
                    </div>
                    <label className="field">
                      <span>Audit reason (min 5 chars)</span>
                      <input
                        type="text"
                        required
                        minLength={5}
                        value={overrideReason}
                        onChange={(e) => setOverrideReason(e.target.value)}
                        placeholder="e.g. Founding customer 1-year Growth comp"
                      />
                    </label>
                    <button
                      type="submit"
                      className="btn primary sm"
                      disabled={overrideMutation.isPending || overrideReason.trim().length < 5}
                    >
                      {overrideMutation.isPending ? "Saving…" : "Save plan override"}
                    </button>
                  </form>
                )}

                {canEditQuotas && (
                  <form className="subpanel stack" onSubmit={submitQuota}>
                    <h4>Workspace Quotas &amp; AI Budget</h4>
                    <div className="form-row">
                      <label className="field">
                        <span>Service tier</span>
                        <select
                          value={quotaTier}
                          onChange={(e) =>
                            setQuotaTier(
                              e.target.value as "starter" | "growth" | "enterprise" | "sovereign",
                            )
                          }
                        >
                          <option value="starter">Starter</option>
                          <option value="growth">Growth</option>
                          <option value="enterprise">Enterprise</option>
                          <option value="sovereign">Sovereign</option>
                        </select>
                      </label>
                      <label className="field">
                        <span>Monthly AI budget (USD)</span>
                        <input
                          type="number"
                          min={1}
                          step="1"
                          value={quotaAi}
                          onChange={(e) => setQuotaAi(Number(e.target.value))}
                        />
                      </label>
                      <label className="field">
                        <span>Daily page quota</span>
                        <input
                          type="number"
                          min={100}
                          value={quotaPages}
                          onChange={(e) => setQuotaPages(Number(e.target.value))}
                        />
                      </label>
                      <label className="field">
                        <span>Storage quota (GB)</span>
                        <input
                          type="number"
                          min={1}
                          value={quotaStorage}
                          onChange={(e) => setQuotaStorage(Number(e.target.value))}
                        />
                      </label>
                    </div>
                    <label className="field">
                      <span>Audit reason (min 5 chars)</span>
                      <input
                        type="text"
                        required
                        minLength={5}
                        value={quotaReason}
                        onChange={(e) => setQuotaReason(e.target.value)}
                        placeholder="e.g. Increased AI budget for year-end close"
                      />
                    </label>
                    <button
                      type="submit"
                      className="btn ghost sm"
                      disabled={quotaMutation.isPending || quotaReason.trim().length < 5}
                    >
                      {quotaMutation.isPending ? "Updating…" : "Update quotas"}
                    </button>
                  </form>
                )}
              </div>
            )}
          </div>
        </aside>
      )}
    </div>
  );
}
