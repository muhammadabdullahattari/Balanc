export type AdminRole = "super_admin" | "support_ops" | "billing_viewer";
export type PlanTier = "starter" | "growth" | "enterprise";

export interface AdminProfile {
  id: string;
  email: string;
  name: string;
  role: AdminRole;
  mfa_verified: boolean;
  active: boolean;
  last_login_at: string | null;
  created_at: string;
}

export interface AdminLoginResult {
  status: "mfa_setup_required" | "mfa_required";
  challenge_token: string;
  otpauth_uri?: string | null;
  manual_secret?: string | null;
}

export interface DashboardSnapshot {
  users: {
    total_users: number;
    verified_users: number;
    suspended_users: number;
    signups_7d: number;
    signups_30d: number;
  };
  logins: {
    active_24h: number;
    active_7d: number;
    active_30d: number;
    active_sessions: number;
  };
  workspaces: {
    total_workspaces: number;
    paid_workspaces: number;
    comped_workspaces: number;
    unpaid_workspaces: number;
    starter_count: number;
    growth_count: number;
    enterprise_count: number;
  };
  revenue: {
    total_collected_cents: number;
    pending_checkouts: number;
    paid_checkouts: number;
  };
  daily_trend: Array<{ day: string; signups: number; revenue_cents: number }>;
  recent_logins: Array<{
    id: string;
    user_id: string;
    email: string;
    auth_method: string;
    ip_address: string | null;
    created_at: string;
  }>;
  recent_subscriptions: Array<{
    id: string;
    user_email: string;
    workspace_name: string | null;
    plan: string;
    status: string;
    amount_paid: number | null;
    currency: string;
    created_at: string;
  }>;
}

export interface UserSummary {
  id: string;
  email: string;
  verified: boolean;
  suspended: boolean;
  preferred_locale: string;
  created_at: string;
  mfa_enabled: boolean;
  google_linked: boolean;
  active_sessions: number;
  last_login_at: string | null;
  login_count: number;
  workspace_count: number;
  workspaces: Array<{ id: string; name: string; role: string }>;
}

export interface UserDetail {
  id: string;
  email: string;
  verified: boolean;
  suspended: boolean;
  preferred_locale: string;
  created_at: string;
  mfa_enabled: boolean;
  google_linked: boolean;
  sessions: Array<{
    id: string;
    mfa: boolean;
    last_seen_at: string;
    expires_at: string;
    revoked_at: string | null;
    active: boolean;
  }>;
  login_events: Array<{
    id: string;
    auth_method: string;
    ip_address: string | null;
    user_agent: string | null;
    created_at: string;
  }>;
  workspaces: Array<{
    business_id: string;
    name: string;
    currency: string;
    jurisdiction: string;
    role: string;
    active: boolean;
    plan: string;
    plan_status: string;
  }>;
}

export interface WorkspaceSummary {
  id: string;
  name: string;
  currency: string;
  timezone: string;
  basis: string;
  jurisdiction: string;
  created_at: string;
  owner_email: string;
  member_count: number;
  plan: string;
  plan_status: string;
  last_amount_paid: number | null;
  billing_currency: string;
  ai_spend_mtd_usd: string | number;
  monthly_ai_budget_usd: string | number;
}

export interface WorkspaceDetail {
  id: string;
  name: string;
  currency: string;
  timezone: string;
  basis: string;
  fiscal_month: number;
  jurisdiction: string;
  created_at: string;
  members: Array<{
    user_id: string;
    email: string;
    role: string;
    can_post: boolean;
    can_invite: boolean;
    active: boolean;
    verified: boolean;
    suspended: boolean;
  }>;
  stripe_billing: {
    plan: string | null;
    status: string | null;
    paid_access: boolean;
    subscription_id: string | null;
    current_period_end: string | null;
    latest_invoice_url: string | null;
    latest_invoice_pdf: string | null;
  } | null;
  plan_override: {
    plan: PlanTier;
    status: "active" | "revoked";
    expires_at: string | null;
    reason: string;
    updated_at: string;
  } | null;
  onboarding_subscriptions: Array<{
    checkout_session_id: string;
    plan: string;
    status: string;
    amount_paid: number | null;
    currency: string | null;
    invoice_url: string | null;
    invoice_pdf: string | null;
    created_at: string;
  }>;
  quotas: {
    service_tier: "starter" | "growth" | "enterprise" | "sovereign";
    daily_page_quota: number;
    monthly_ai_budget_usd: number | string;
    storage_quota_gb: number;
    ai_spend_mtd_usd: number | string;
    storage_used_mb: number | string;
    pages_ingested_today: number;
    incident_state: string;
  };
  activity_counts: {
    accounts: number;
    journals: number;
    documents: number;
    ai_runs: number;
  };
}

export interface SubscriptionRow {
  id: string;
  source: string;
  user_id: string | null;
  user_email: string;
  business_id: string | null;
  workspace_name: string;
  plan: string;
  status: string;
  amount_paid_cents: number;
  currency: string;
  subscription_id: string | null;
  invoice_url: string | null;
  invoice_pdf: string | null;
  created_at: string;
}

export interface SubscriptionsResponse {
  total: number;
  summary: {
    total_collected_cents: number;
    active_paid_count: number;
    comped_count: number;
    pending_count: number;
    canceled_count: number;
  };
  items: SubscriptionRow[];
}

export interface SystemHealthResponse {
  background_jobs: {
    queued: number;
    running: number;
    succeeded: number;
    failed: number;
    dead_letter: number;
  };
  recent_failed_jobs: Array<{
    id: string;
    workspace_name: string | null;
    kind: string;
    state: string;
    attempts: number;
    error_code: string;
    updated_at: string;
  }>;
  email_outbox: {
    queued: number;
    sent: number;
    failed: number;
    suppressed: number;
  };
  channels: {
    configured_workspaces: number;
    whatsapp_configured: number;
    slack_configured: number;
  };
  ai_usage_leaders: Array<{
    business_id: string;
    workspace_name: string;
    service_tier: string;
    ai_spend_mtd_usd: number | string;
    monthly_ai_budget_usd: number | string;
    pages_ingested_today: number;
    daily_page_quota: number;
    incident_state: string;
  }>;
  total_ai_runs_30d: number;
}

export interface AuditLogRow {
  id: string;
  admin_id: string | null;
  admin_email: string;
  admin_role: string;
  action: string;
  target_type: string;
  target_id: string | null;
  reason: string;
  details: Record<string, unknown>;
  ip_address: string | null;
  created_at: string;
}

export interface ErrorLogSummaryRow {
  id: string;
  request_id: string | null;
  severity: "error" | "warning";
  status_code: number;
  error_code: string;
  error_type: string;
  message: string;
  feature: string;
  method: string;
  path: string;
  user_id: string | null;
  user_email: string | null;
  business_id: string | null;
  workspace_name: string | null;
  source_file: string | null;
  source_line: number | null;
  source_function: string | null;
  code_line: string | null;
  resolved: boolean;
  resolved_at: string | null;
  created_at: string;
}

export interface ErrorLogListResponse {
  total: number;
  summary: {
    open_count: number;
    errors_24h: number;
    critical_5xx_24h: number;
    affected_users_24h: number;
  };
  features: string[];
  items: ErrorLogSummaryRow[];
}

export interface ErrorLogDetail extends ErrorLogSummaryRow {
  traceback_text: string | null;
  details: Record<string, unknown>;
  resolved_by_email: string | null;
}

export class AdminApiError extends Error {
  status: number;
  code: string;
  constructor(status: number, code: string, message: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

const API_ORIGIN = (import.meta.env.VITE_ADMIN_API_ORIGIN || "").replace(/\/$/, "");
const API_PREFIX = (import.meta.env.VITE_ADMIN_API_PREFIX || "/_platform/v1").replace(/\/$/, "");

let cachedCsrf: string | null = null;

function buildUrl(path: string, query?: Record<string, string | number | undefined>) {
  const full = `${API_ORIGIN}${API_PREFIX}${path}`;
  if (!query) return full;
  const params = new URLSearchParams();
  for (const [k, v] of Object.entries(query)) {
    if (v !== undefined && v !== "") params.set(k, String(v));
  }
  const qs = params.toString();
  return qs ? `${full}?${qs}` : full;
}

async function ensureCsrf(): Promise<string> {
  if (cachedCsrf) return cachedCsrf;
  const res = await fetch(buildUrl("/auth/csrf"), {
    method: "GET",
    credentials: "include",
  });
  if (!res.ok) {
    throw new AdminApiError(res.status, "ERR_CSRF_INIT", "Unable to initialize console security token.");
  }
  const body = (await res.json()) as { csrf_token: string };
  cachedCsrf = body.csrf_token;
  return cachedCsrf;
}

export function clearCachedCsrf() {
  cachedCsrf = null;
}

async function request<T>(
  method: "GET" | "POST" | "PATCH",
  path: string,
  options?: { body?: unknown; query?: Record<string, string | number | undefined> },
): Promise<T> {
  const headers: Record<string, string> = {};
  if (method !== "GET") {
    const token = await ensureCsrf();
    headers["X-Admin-CSRF-Token"] = token;
    headers["Content-Type"] = "application/json";
  }
  const res = await fetch(buildUrl(path, options?.query), {
    method,
    credentials: "include",
    headers,
    body: options?.body !== undefined ? JSON.stringify(options.body) : undefined,
  });
  if (!res.ok) {
    if (res.status === 403) cachedCsrf = null;
    const errBody = await res.json().catch(() => null);
    const code = errBody?.error?.code || "ERR_HTTP";
    const msg = errBody?.error?.message || `Request failed (${res.status})`;
    throw new AdminApiError(res.status, code, msg);
  }
  return (await res.json()) as T;
}

export async function downloadCsv(
  path: string,
  filename: string,
  query?: Record<string, string | number | undefined>,
) {
  const res = await fetch(buildUrl(path, query), {
    method: "GET",
    credentials: "include",
  });
  if (!res.ok) {
    throw new AdminApiError(res.status, "ERR_EXPORT", "Unable to export CSV.");
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export const adminApi = {
  me: () => request<AdminProfile>("GET", "/auth/me"),
  login: (email: string, password: string) =>
    request<AdminLoginResult>("POST", "/auth/login", { body: { email, password } }),
  enrollVerifyMfa: (challenge_token: string, code: string) =>
    request<AdminProfile>("POST", "/auth/mfa/enroll-verify", {
      body: { challenge_token, code },
    }),
  verifyMfa: (challenge_token: string, code: string) =>
    request<AdminProfile>("POST", "/auth/mfa/verify", {
      body: { challenge_token, code },
    }),
  logout: async () => {
    await request<{ status: string }>("POST", "/auth/logout");
    clearCachedCsrf();
  },

  dashboard: () => request<DashboardSnapshot>("GET", "/dashboard"),

  listUsers: (search: string, status: string, limit = 50, offset = 0) =>
    request<{ total: number; items: UserSummary[] }>("GET", "/users", {
      query: { search, status, limit, offset },
    }),
  userDetail: (id: string) => request<UserDetail>("GET", `/users/${id}`),
  suspendUser: (id: string, reason: string) =>
    request("POST", `/users/${id}/suspend`, { body: { reason } }),
  unsuspendUser: (id: string, reason: string) =>
    request("POST", `/users/${id}/unsuspend`, { body: { reason } }),
  revokeUserSessions: (id: string, reason: string) =>
    request("POST", `/users/${id}/revoke-sessions`, { body: { reason } }),
  verifyUserEmail: (id: string, reason: string) =>
    request("POST", `/users/${id}/verify-email`, { body: { reason } }),

  listWorkspaces: (search: string, plan: string, limit = 50, offset = 0) =>
    request<{ total: number; items: WorkspaceSummary[] }>("GET", "/workspaces", {
      query: { search, plan, limit, offset },
    }),
  workspaceDetail: (id: string) => request<WorkspaceDetail>("GET", `/workspaces/${id}`),
  overridePlan: (
    id: string,
    payload: { plan: PlanTier; status: "active" | "revoked"; expires_at?: string | null; reason: string },
  ) => request("POST", `/workspaces/${id}/plan-override`, { body: payload }),
  updateQuotas: (
    id: string,
    payload: {
      service_tier: "starter" | "growth" | "enterprise" | "sovereign";
      daily_page_quota: number;
      monthly_ai_budget_usd: number;
      storage_quota_gb: number;
      reason: string;
    },
  ) => request("PATCH", `/workspaces/${id}/quotas`, { body: payload }),

  listSubscriptions: (plan: string, status: string, limit = 50, offset = 0) =>
    request<SubscriptionsResponse>("GET", "/subscriptions", {
      query: { plan, status, limit, offset },
    }),

  systemHealth: () => request<SystemHealthResponse>("GET", "/system-health"),

  listErrorLogs: (
    search: string,
    severity: string,
    feature: string,
    resolved: string,
    limit = 80,
    offset = 0,
  ) =>
    request<ErrorLogListResponse>("GET", "/error-logs", {
      query: { search, severity, feature, resolved, limit, offset },
    }),
  errorLogDetail: (id: string) => request<ErrorLogDetail>("GET", `/error-logs/${id}`),
  resolveErrorLog: (id: string, reason: string) =>
    request("POST", `/error-logs/${id}/resolve`, { body: { reason } }),
  reopenErrorLog: (id: string, reason: string) =>
    request("POST", `/error-logs/${id}/reopen`, { body: { reason } }),

  auditLogs: (q: string, limit = 80, offset = 0) =>
    request<{ total: number; items: AuditLogRow[] }>("GET", "/audit-logs", {
      query: { q, limit, offset },
    }),

  listAdmins: () => request<{ items: AdminProfile[] }>("GET", "/admins"),
  createAdmin: (payload: {
    email: string;
    name: string;
    role: AdminRole;
    password: string;
    reason: string;
  }) => request<AdminProfile>("POST", "/admins", { body: payload }),
  updateAdmin: (
    id: string,
    payload: { name?: string; role?: AdminRole; active?: boolean; reason: string },
  ) => request<AdminProfile>("PATCH", `/admins/${id}`, { body: payload }),
  resetAdminMfa: (id: string, reason: string) =>
    request<AdminProfile>("POST", `/admins/${id}/reset-mfa`, { body: { reason } }),
};

export function formatMoney(cents: number | null | undefined, currency = "usd"): string {
  const value = (cents ?? 0) / 100;
  try {
    return new Intl.NumberFormat("en-US", {
      style: "currency",
      currency: (currency || "usd").toUpperCase(),
      maximumFractionDigits: 2,
    }).format(value);
  } catch {
    return `${(currency || "USD").toUpperCase()} ${value.toFixed(2)}`;
  }
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function formatRelativeTime(iso: string | null | undefined): string {
  if (!iso) return "Never";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const diffSec = Math.round((Date.now() - d.getTime()) / 1000);
  if (diffSec < 45) return "Just now";
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
  if (diffSec < 86400 * 7) return `${Math.floor(diffSec / 86400)}d ago`;
  return formatDateTime(iso);
}
