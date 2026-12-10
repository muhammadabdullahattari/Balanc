import { useEffect, useState } from "react";
import { QueryClient, QueryClientProvider, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  AlertTriangle,
  Building2,
  CreditCard,
  FileClock,
  LayoutDashboard,
  LogOut,
  Moon,
  Shield,
  Sun,
  Users,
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

type ConsoleTab =
  | "dashboard"
  | "users"
  | "workspaces"
  | "subscriptions"
  | "errors"
  | "health"
  | "audit"
  | "team";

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

  if (meQuery.isPending) {
    return (
      <div className="auth-shell">
        <div className="panel loading-box">Checking console session…</div>
      </div>
    );
  }

  const profile: AdminProfile | undefined = meQuery.data;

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

  const canSeeOps = profile.role === "super_admin" || profile.role === "support_ops";
  const isSuper = profile.role === "super_admin";

  const navItems: Array<{ id: ConsoleTab; label: string; icon: typeof LayoutDashboard; show: boolean }> = [
    { id: "dashboard", label: "Overview", icon: LayoutDashboard, show: true },
    { id: "users", label: "Users & Logins", icon: Users, show: canSeeOps },
    { id: "workspaces", label: "Workspaces", icon: Building2, show: true },
    { id: "subscriptions", label: "Plans & Revenue", icon: CreditCard, show: true },
    { id: "errors", label: "Error Logs", icon: AlertTriangle, show: canSeeOps },
    { id: "health", label: "System Health", icon: Activity, show: canSeeOps },
    { id: "audit", label: "Audit Log", icon: FileClock, show: canSeeOps },
    { id: "team", label: "Admin Team", icon: Shield, show: isSuper },
  ];

  const handleLogout = async () => {
    try {
      await adminApi.logout();
    } finally {
      qc.clear();
      qc.setQueryData(["admin-me"], undefined);
      void qc.invalidateQueries({ queryKey: ["admin-me"] });
    }
  };

  return (
    <div className="console-layout">
      <aside className="console-sidebar">
        <div className="sidebar-brand">
          <div className="brand-badge">L</div>
          <div>
            <strong>Platform Console</strong>
            <small>LedgerPilot Internal</small>
          </div>
        </div>

        <nav className="sidebar-nav" aria-label="Admin Console">
          {navItems
            .filter((item) => item.show)
            .map((item) => {
              const Icon = item.icon;
              return (
                <button
                  key={item.id}
                  type="button"
                  className={`nav-btn ${tab === item.id ? "is-active" : ""}`}
                  onClick={() => setTab(item.id)}
                >
                  <Icon size={17} />
                  <span>{item.label}</span>
                </button>
              );
            })}
        </nav>

        <div className="sidebar-foot">
          <div className="admin-chip">
            <strong>{profile.name}</strong>
            <small>{profile.email}</small>
            <span className="role-pill">{profile.role.replace("_", " ")}</span>
          </div>
        </div>
      </aside>

      <div className="console-main">
        <header className="console-topbar">
          <div className="topbar-left">
            <span className="privacy-pill">Metadata &amp; Billing Only · Zero Ledger Access</span>
          </div>
          <div className="topbar-actions">
            <button
              type="button"
              className="icon-btn"
              onClick={() => setTheme(theme === "light" ? "dark" : "light")}
              aria-label="Toggle dark mode"
            >
              {theme === "light" ? <Moon size={17} /> : <Sun size={17} />}
            </button>
            <button type="button" className="btn ghost sm" onClick={() => void handleLogout()}>
              <LogOut size={15} />
              Sign out
            </button>
          </div>
        </header>

        <main className="console-content">
          {tab === "dashboard" && <DashboardPage />}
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
