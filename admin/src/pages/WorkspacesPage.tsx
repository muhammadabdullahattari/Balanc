import { useEffect, useState, type FormEvent } from "react";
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

type WsDrawerTab = "overview" | "plan" | "quotas";

const PLAN_PILLS = [
  { id: "all", label: "All" },
  { id: "paid", label: "Paid / Comped" },
  { id: "unpaid", label: "Unpaid" },
  { id: "starter", label: "Starter" },
  { id: "growth", label: "Growth" },
  { id: "enterprise", label: "Enterprise" },
];

export function WorkspacesPage({ role }: WorkspacesPageProps) {
  const qc = useQueryClient();
  const [search, setSearch] = useState("");
  const [planFilter, setPlanFilter] = useState("all");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [drawerTab, setDrawerTab] = useState<WsDrawerTab>("overview");

  const [overridePlan, setOverridePlan] = useState<PlanTier>("growth");
  const [overrideStatus, setOverrideStatus] = useState<"active" | "revoked">("active");
  const [overrideReason, setOverrideReason] = useState("");

  const [quotaTier, setQuotaTier] = useState<
    "starter" | "growth" | "enterprise" | "sovereign"
  >("growth");
  const [quotaPages, setQuotaPages] = useState(50000);
  const [quotaAi, setQuotaAi] = useState(500);
  const [quotaStorage, setQuotaStorage] = useState(250);
  const [quotaReason, setQuotaReason] = useState("");
  const [feedback, setFeedback] = useState<string | null>(null);

  const isSuper = role === "super_admin";
  const canEditQuotas = role === "super_admin" || role === "support_ops";

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setSelectedId(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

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
            Every created business, owner, team roster, purchased plan, and usage totals (zero private accounting figures).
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
        <div className="toolbar-left">
          <div className="search-box">
            <Search size={15} />
            <input
              type="search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search workspace name or owner email…"
            />
          </div>
          <div className="pill-tabs" role="tablist" aria-label="Plan filter">
            {PLAN_PILLS.map((pill) => (
              <button
                key={pill.id}
                type="button"
                role="tab"
                aria-selected={planFilter === pill.id}
                className={`pill-tab ${planFilter === pill.id ? "is-active" : ""}`}
                onClick={() => setPlanFilter(pill.id)}
              >
                {pill.label}
              </button>
            ))}
          </div>
        </div>
        <span className="muted">{listQuery.data?.total ?? 0} workspaces</span>
      </div>

      <section className="panel">
        {listQuery.isPending ? (
          <div className="loading-box">Loading workspaces…</div>
        ) : items.length === 0 ? (
          <div className="empty-state">
            <strong>No workspaces match this filter</strong>
            <span>Try switching back to All plans or clearing the search box.</span>
          </div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Workspace</th>
                  <th>Owner</th>
                  <th>Team</th>
                  <th>Plan</th>
                  <th>Status</th>
                  <th>AI Spend</th>
                  <th className="num">Last Paid</th>
                  <th>Created</th>
                </tr>
              </thead>
              <tbody>
                {items.map((w) => {
                  const spend = Number(w.ai_spend_mtd_usd || 0);
                  const budget = Math.max(1, Number(w.monthly_ai_budget_usd || 500));
                  const pct = Math.min(100, (spend / budget) * 100);
                  return (
                    <tr
                      key={w.id}
                      className={`clickable ${selectedId === w.id ? "is-selected" : ""}`}
                      onClick={() => {
                        setFeedback(null);
                        setDrawerTab("overview");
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
                        {w.last_amount_paid
                          ? formatMoney(w.last_amount_paid, w.billing_currency)
                          : "—"}
                      </td>
                      <td className="muted">{formatDateTime(w.created_at)}</td>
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
                <h3>{detailQuery.data?.name || "Workspace details"}</h3>
                <p className="muted mono">{selectedId}</p>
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

                <div className="drawer-tabs" role="tablist">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={drawerTab === "overview"}
                    className={`drawer-tab ${drawerTab === "overview" ? "is-active" : ""}`}
                    onClick={() => setDrawerTab("overview")}
                  >
                    Team ({detailQuery.data.members.length})
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={drawerTab === "plan"}
                    className={`drawer-tab ${drawerTab === "plan" ? "is-active" : ""}`}
                    onClick={() => setDrawerTab("plan")}
                  >
                    Plan &amp; Override
                  </button>
                  {canEditQuotas && (
                    <button
                      type="button"
                      role="tab"
                      aria-selected={drawerTab === "quotas"}
                      className={`drawer-tab ${drawerTab === "quotas" ? "is-active" : ""}`}
                      onClick={() => setDrawerTab("quotas")}
                    >
                      Quotas &amp; AI Budget
                    </button>
                  )}
                </div>

                {drawerTab === "overview" && (
                  <div className="table-wrap">
                    <table>
                      <thead>
                        <tr>
                          <th>Member</th>
                          <th>Role</th>
                          <th>Posting</th>
                          <th>State</th>
                        </tr>
                      </thead>
                      <tbody>
                        {detailQuery.data.members.map((m) => (
                          <tr key={m.user_id}>
                            <td>
                              <div className="row-center">
                                <span className="avatar-circle">{m.email.slice(0, 1)}</span>
                                <span>{m.email}</span>
                              </div>
                            </td>
                            <td>
                              <span className="badge">{m.role}</span>
                            </td>
                            <td>{m.can_post ? "Allowed" : "View only"}</td>
                            <td>
                              <span
                                className={`badge ${m.active ? "status-active" : "status-canceled"}`}
                              >
                                {m.active ? "Active" : "Inactive"}
                              </span>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}

                {drawerTab === "plan" && (
                  <div className="stack">
                    <div className="detail-grid">
                      <div>
                        <span className="muted">Stripe Plan</span>
                        <strong>
                          {detailQuery.data.stripe_billing?.plan || "No active Stripe subscription"}
                        </strong>
                      </div>
                      <div>
                        <span className="muted">Stripe Status</span>
                        <strong>{detailQuery.data.stripe_billing?.status || "Unlinked"}</strong>
                      </div>
                      <div>
                        <span className="muted">Admin Override</span>
                        <strong>
                          {detailQuery.data.plan_override
                            ? `${detailQuery.data.plan_override.plan} (${detailQuery.data.plan_override.status})`
                            : "None"}
                        </strong>
                      </div>
                      <div>
                        <span className="muted">Checkouts</span>
                        <strong>{detailQuery.data.onboarding_subscriptions.length}</strong>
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
                        <div>
                          <button
                            type="submit"
                            className="btn primary sm"
                            disabled={
                              overrideMutation.isPending || overrideReason.trim().length < 5
                            }
                          >
                            {overrideMutation.isPending ? "Saving…" : "Save plan override"}
                          </button>
                        </div>
                      </form>
                    )}
                  </div>
                )}

                {drawerTab === "quotas" && canEditQuotas && (
                  <form className="subpanel stack" onSubmit={submitQuota}>
                    <h4>Workspace Quotas &amp; AI Budget</h4>
                    <div className="form-row">
                      <label className="field">
                        <span>Service tier</span>
                        <select
                          value={quotaTier}
                          onChange={(e) =>
                            setQuotaTier(
                              e.target.value as
                                | "starter"
                                | "growth"
                                | "enterprise"
                                | "sovereign",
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
                    <div>
                      <button
                        type="submit"
                        className="btn primary sm"
                        disabled={quotaMutation.isPending || quotaReason.trim().length < 5}
                      >
                        {quotaMutation.isPending ? "Updating…" : "Update quotas"}
                      </button>
                    </div>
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
