import { useEffect, useState } from "react";
import { QueryClient, QueryClientProvider, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  AlertTriangle,
  Building2,
  CreditCard,
  FileClock,
  LayoutDashboard,
  Lock,
  LogOut,
  Menu,
  Moon,
  Shield,
  Sun,
  Users,
  X,
} from "lucide-react";
import { adminApi, type AdminProfile } from "./api/client";
import { LoginPage } from "./pages/LoginPage";
import { DashboardPage } from "./pages/DashboardPage";
import { UsersPage } from "./pages/UsersPage";
import { WorkspacesPage } from "./pages/WorkspacesPage";
import { SubscriptionsPage } from "./pages/SubscriptionsPage";
import { SystemHealthPage } from "./pages/SystemHealthPage";
import { ErrorLogsPage } from "./pages/ErrorLogsPage";
import { AuditLogsPage } from "./pages/AuditLogsPage";
import { AdminTeamPage } from "./pages/AdminTeamPage";

export type ConsoleTab =
  | "dashboard"
  | "users"
  | "workspaces"
  | "subscriptions"
  | "errors"
  | "health"
  | "audit"
  | "team";

const TAB_LABELS: Record<ConsoleTab, string> = {
  dashboard: "Overview",
  users: "Users & Logins",
  workspaces: "Workspaces",
  subscriptions: "Plans & Revenue",
  errors: "Error Logs",
  health: "System Health",
  audit: "Audit Log",
  team: "Admin Team",
};

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: false,
      refetchOnWindowFocus: false,
    },
  },
});

export function ConsoleShell() {
  const qc = useQueryClient();
  const [tab, setTab] = useState<ConsoleTab>("dashboard");
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [theme, setTheme] = useState<"light" | "dark">(() => {
    try {
      return window.localStorage.getItem("lp_console_theme") === "dark" ? "dark" : "light";
    } catch {
      return "light";
    }
  });

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try {
      window.localStorage.setItem("lp_console_theme", theme);
    } catch {
      // ignore
    }
  }, [theme]);

  const meQuery = useQuery({
    queryKey: ["admin-me"],
    queryFn: () => adminApi.me(),
    retry: false,
  });

  const profile: AdminProfile | undefined = meQuery.data;
  const canSeeOps =
    profile?.role === "super_admin" || profile?.role === "support_ops";
  const isSuper = profile?.role === "super_admin";

  // Live open error badge count for Ops & Super Admins.
  const openErrorsQuery = useQuery({
    queryKey: ["admin-open-errors-badge"],
    queryFn: () => adminApi.listErrorLogs("", "all", "all", "open", 1, 0),
    enabled: Boolean(profile && canSeeOps),
    staleTime: 30_000,
    refetchInterval: 45_000,
  });

  if (meQuery.isPending) {
    return (
      <div className="auth-shell">
        <div className="auth-card" style={{ textAlign: "center" }}>
          <div className="row-center" style={{ justifyContent: "center" }}>
            <div className="brand-badge">L</div>
            <strong>Platform Console</strong>
          </div>
          <p className="muted">Checking console session…</p>
        </div>
      </div>
    );
  }

  if (!profile) {
    return (
      <LoginPage
        onAuthenticated={(nextProfile) => {
          qc.setQueryData(["admin-me"], nextProfile);
          setTab("dashboard");
        }}
      />
    );
  }

  const openErrorCount = openErrorsQuery.data?.summary?.open_count ?? 0;

  const navGroups: Array<{
    label: string;
    items: Array<{
      id: ConsoleTab;
      label: string;
      icon: typeof LayoutDashboard;
      show: boolean;
      badge?: number;
    }>;
  }> = [
    {
      label: "Monitoring",
      items: [
        { id: "dashboard", label: "Overview", icon: LayoutDashboard, show: true },
        {
          id: "errors",
          label: "Error Logs",
          icon: AlertTriangle,
          show: canSeeOps,
          badge: openErrorCount,
        },
        { id: "health", label: "System Health", icon: Activity, show: canSeeOps },
      ],
    },
    {
      label: "Customers & Billing",
      items: [
        { id: "users", label: "Users & Logins", icon: Users, show: canSeeOps },
        { id: "workspaces", label: "Workspaces", icon: Building2, show: true },
        { id: "subscriptions", label: "Plans & Revenue", icon: CreditCard, show: true },
      ],
    },
    {
      label: "Governance",
      items: [
        { id: "audit", label: "Audit Log", icon: FileClock, show: canSeeOps },
        { id: "team", label: "Admin Team", icon: Shield, show: isSuper },
      ],
    },
  ];

  const selectTab = (next: ConsoleTab) => {
    setTab(next);
    setMobileNavOpen(false);
  };

  const handleLogout = async () => {
    try {
      await adminApi.logout();
    } finally {
      qc.clear();
      qc.setQueryData(["admin-me"], undefined);
      void qc.invalidateQueries({ queryKey: ["admin-me"] });
    }
  };

  const initials = (profile.name || profile.email)
    .split(/\s+/)
    .map((p) => p[0])
    .join("")
    .slice(0, 2);

  return (
    <div className="console-layout">
      {mobileNavOpen && (
        <div
          className="sidebar-scrim"
          onClick={() => setMobileNavOpen(false)}
          aria-hidden="true"
        />
      )}

      <aside className={`console-sidebar ${mobileNavOpen ? "is-open" : ""}`}>
        <div className="sidebar-brand">
          <div className="sidebar-brand-left">
            <div className="brand-badge">L</div>
            <div>
              <strong>Platform Console</strong>
              <small>LedgerPilot Internal</small>
            </div>
          </div>
          <button
            type="button"
            className="icon-btn mobile-close-btn"
            onClick={() => setMobileNavOpen(false)}
            aria-label="Close navigation"
          >
            <X size={16} />
          </button>
        </div>

        <nav className="sidebar-nav" aria-label="Admin Console">
          {navGroups.map((group) => {
            const visible = group.items.filter((i) => i.show);
            if (!visible.length) return null;
            return (
              <div key={group.label} className="nav-group">
                <div className="nav-group-label">{group.label}</div>
                {visible.map((item) => {
                  const Icon = item.icon;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      className={`nav-btn ${tab === item.id ? "is-active" : ""}`}
                      onClick={() => selectTab(item.id)}
                    >
                      <span className="nav-btn-left">
                        <Icon size={16} />
                        <span>{item.label}</span>
                      </span>
                      {item.badge !== undefined && item.badge > 0 && (
                        <span className="nav-count-badge" title={`${item.badge} open errors`}>
                          {item.badge > 99 ? "99+" : item.badge}
                        </span>
                      )}
                    </button>
                  );
                })}
              </div>
            );
          })}
        </nav>

        <div className="sidebar-foot">
          <div className="admin-chip">
            <span className="avatar-circle on-dark">{initials}</span>
            <div className="admin-chip-meta">
              <strong>{profile.name}</strong>
              <small>{profile.email}</small>
              <span className="role-pill">{profile.role.replace("_", " ")}</span>
            </div>
          </div>
        </div>
      </aside>

      <div className="console-main">
        <header className="console-topbar">
          <div className="topbar-left">
            <button
              type="button"
              className="icon-btn mobile-menu-btn"
              onClick={() => setMobileNavOpen(true)}
              aria-label="Open navigation"
            >
              <Menu size={18} />
            </button>
            <div className="breadcrumb">
              <span>Platform Console</span>
              <span>/</span>
              <strong>{TAB_LABELS[tab]}</strong>
            </div>
            <span className="privacy-pill">
              <Lock size={12} />
              Metadata &amp; Billing Only
            </span>
          </div>

          <div className="topbar-actions">
            <button
              type="button"
              className="icon-btn"
              onClick={() => setTheme(theme === "light" ? "dark" : "light")}
              aria-label="Toggle dark mode"
              title={theme === "light" ? "Switch to dark mode" : "Switch to light mode"}
            >
              {theme === "light" ? <Moon size={16} /> : <Sun size={16} />}
            </button>
            <button
              type="button"
              className="btn ghost sm"
              onClick={() => void handleLogout()}
            >
              <LogOut size={15} />
              Sign out
            </button>
          </div>
        </header>

        <main className="console-content">
          {tab === "dashboard" && (
            <DashboardPage
              canSeeOps={canSeeOps}
              onNavigate={selectTab}
            />
          )}
          {tab === "users" && canSeeOps && <UsersPage role={profile.role} />}
          {tab === "workspaces" && <WorkspacesPage role={profile.role} />}
          {tab === "subscriptions" && <SubscriptionsPage />}
          {tab === "errors" && canSeeOps && <ErrorLogsPage />}
          {tab === "health" && canSeeOps && <SystemHealthPage />}
          {tab === "audit" && canSeeOps && <AuditLogsPage />}
          {tab === "team" && isSuper && <AdminTeamPage currentAdmin={profile} />}
        </main>
      </div>
    </div>
  );
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <ConsoleShell />
    </QueryClientProvider>
  );
}
