import {
  Component,
  lazy,
  Suspense,
  useEffect,
  useState,
  useRef,
  type ReactNode,
} from "react";
import { SpeedInsights } from "@vercel/speed-insights/react";
import {
  BrowserRouter,
  Navigate,
  NavLink,
  Route,
  Routes,
  useLocation,
  useNavigate,
} from "react-router-dom";
import {
  QueryClientProvider,
  useMutation,
  useQuery,
} from "@tanstack/react-query";
import {
  LayoutDashboard,
  ArrowLeftRight,
  FileText,
  Users,
  Landmark,
  FolderOpen,
  BarChart3,
  Settings as SettingsIcon,
  BookOpen,
  CheckSquare,
  ListChecks,
  Sun,
  Moon,
  Menu,
  X,
  LogOut,
  ChevronDown,
  FileSearch,
  Search as SearchIcon,
  Download,
  Bot,
  Sparkles,
  ShieldCheck,
  WandSparkles,
  Activity as ActivityIcon,
  Bell,
  Scale,
  CalendarCheck,
  Truck,
  Wallet,
  Gauge,
  DatabaseZap,
  Upload,
  LifeBuoy,
  Network,
  Package,
  Receipt,
  HandCoins,
  Layers,
} from "lucide-react";
import { usePwaInstall } from "./lib/pwa";
import { LocaleProvider, useT, type AppLocale } from "./i18n";
import {
  api,
  ApiError,
  clearSession,
  keys,
  queryClient,
  result,
} from "./api/runtime";
import { Button, ErrorNotice, Loading, Modal } from "./components/ui";
import { rememberReturningDevice, returningDevice } from "./returning";
import { AUTOMATION_PAGE_CONFIG } from "./features/automation-routes";
import { BusinessContext, AccessContext } from "./features/context";
// Signed-in people never need the landing or sign-in screens, so neither is in
// the workspace's first download.
const Auth = lazy(() =>
  import("./features/auth").then((m) => ({ default: m.Auth })),
);
const Landing = lazy(() =>
  import("./features/landing").then((m) => ({ default: m.Landing })),
);
const PublicPayLink = lazy(() =>
  import("./features/public-pay-link").then((m) => ({
    default: m.PublicPayLink,
  })),
);
const BusinessChooser = lazy(() =>
  import("./features/onboarding").then((m) => ({ default: m.BusinessChooser })),
);
const AuditRecipient = lazy(() =>
  import("./features/audit-access").then((m) => ({
    default: m.AuditRecipient,
  })),
);
const Drafts = lazy(() =>
  import("./features/drafts").then((m) => ({ default: m.Drafts })),
);
const Refunds = lazy(() =>
  import("./features/refunds").then((m) => ({ default: m.Refunds })),
);
const Advances = lazy(() =>
  import("./features/advances").then((m) => ({ default: m.Advances })),
);
const Rules = lazy(() =>
  import("./features/rules").then((m) => ({ default: m.Rules })),
);
const Openings = lazy(() =>
  import("./features/openings").then((m) => ({ default: m.Openings })),
);
const Reconciliation = lazy(() =>
  import("./features/reconciliation").then((m) => ({
    default: m.Reconciliation,
  })),
);
const Ledger = lazy(() =>
  import("./features/ledger").then((m) => ({ default: m.Ledger })),
);
const Activity = lazy(() =>
  import("./features/activity").then((m) => ({ default: m.Activity })),
);
const Search = lazy(() =>
  import("./features/activity").then((m) => ({ default: m.Search })),
);
const Dashboard = lazy(() =>
  import("./features/dashboard").then((m) => ({ default: m.Dashboard })),
);
const Accounts = lazy(() =>
  import("./features/directory").then((m) => ({ default: m.Accounts })),
);
const People = lazy(() =>
  import("./features/directory").then((m) => ({ default: m.People })),
);
const Trade = lazy(() =>
  import("./features/trade").then((m) => ({ default: m.Trade })),
);
const Banking = lazy(() =>
  import("./features/banking").then((m) => ({ default: m.Banking })),
);
const Evidence = lazy(() =>
  import("./features/evidence").then((m) => ({ default: m.Evidence })),
);
const Reports = lazy(() =>
  import("./features/reports").then((m) => ({ default: m.Reports })),
);
const Prepaids = lazy(() =>
  import("./features/prepaids").then((m) => ({ default: m.Prepaids })),
);
const Projects = lazy(() =>
  import("./features/projects").then((m) => ({ default: m.Projects })),
);
const Loans = lazy(() =>
  import("./features/loans").then((m) => ({ default: m.Loans })),
);
const Close = lazy(() =>
  import("./features/close").then((m) => ({ default: m.Close })),
);
const Settings = lazy(() =>
  import("./features/settings").then((m) => ({ default: m.Settings })),
);
const P3AutomationHub = lazy(() =>
  import("./features/p3-automation").then((m) => ({
    default: m.P3AutomationHub,
  })),
);
const AICopilotHub = lazy(() =>
  import("./features/ai-copilot").then((m) => ({
    default: m.AICopilotHub,
  })),
);
const FinancialAudit = lazy(() =>
  import("./features/financial-audit").then((m) => ({
    default: m.FinancialAudit,
  })),
);
const ReceiptCapture = lazy(() =>
  import("./features/receipt-capture").then((m) => ({
    default: m.ReceiptCapture,
  })),
);
const PurchaseOrdersAndCollections = lazy(() =>
  import("./features/purchase-orders").then((m) => ({
    default: m.PurchaseOrdersAndCollections,
  })),
);
const PortfolioTriage = lazy(() =>
  import("./features/portfolio-triage").then((m) => ({
    default: m.PortfolioTriage,
  })),
);
const ConnectorsAndApi = lazy(() =>
  import("./features/connectors-and-api").then((m) => ({
    default: m.ConnectorsAndApi,
  })),
);
const SwipeReview = lazy(() =>
  import("./features/swipe-review").then((m) => ({
    default: m.SwipeReview,
  })),
);
const AutonomousOffice = lazy(() =>
  import("./features/autonomous-ops").then((m) => ({
    default: m.AutonomousOffice,
  })),
);
const PublicReceiptUpload = lazy(() =>
  import("./features/public-upload").then((m) => ({
    default: m.PublicReceiptUpload,
  })),
);
const TaxReturns = lazy(() =>
  import("./features/tax-returns").then((m) => ({
    default: m.TaxReturns,
  })),
);
const TraderInventory = lazy(() =>
  import("./features/inventory").then((m) => ({
    default: m.Inventory,
  })),
);
const HelperWidget = lazy(() =>
  import("./features/helper/HelperWidget").then((m) => ({
    default: m.HelperWidget,
  })),
);
/** Download a page's code ahead of the click (hover, focus or idle time). */
const P3_AUTOMATION = () => import("./features/p3-automation");
const ROUTE_CODE: Record<string, () => Promise<unknown>> = {
  "/": () => import("./features/dashboard"),
  "/review": () => import("./features/swipe-review"),
  "/autonomous-office": () => import("./features/autonomous-ops"),
  "/ai-assistant": () => import("./features/ai-copilot"),
  "/financial-audit": () => import("./features/financial-audit"),
  "/drafts": () => import("./features/drafts"),
  "/refunds": () => import("./features/refunds"),
  "/advances": () => import("./features/advances"),
  "/rules": () => import("./features/rules"),
  "/openings": () => import("./features/openings"),
  "/activity": () => import("./features/activity"),
  "/search": () => import("./features/activity"),
  "/reconciliation": () => import("./features/reconciliation"),
  "/ledger": () => import("./features/ledger"),
  "/banking": () => import("./features/banking"),
  "/sales": () => import("./features/trade"),
  "/purchases": () => import("./features/trade"),
  "/people": () => import("./features/directory"),
  "/accounts": () => import("./features/directory"),
  "/loans": () => import("./features/loans"),
  "/evidence": () => import("./features/evidence"),
  "/reports": () => import("./features/reports"),
  "/tax": () => import("./features/tax-returns"),
  "/portfolio": () => import("./features/portfolio-triage"),
  "/projects": () => import("./features/projects"),
  "/prepaids": () => import("./features/prepaids"),
  "/close": () => import("./features/close"),
  "/inventory": () => import("./features/inventory"),
  "/settings": () => import("./features/settings"),
  "/settings/billing": () => import("./features/settings"),
  "/purchase-orders": () => import("./features/purchase-orders"),
  "/collections": () => import("./features/purchase-orders"),
  "/connectors": () => import("./features/connectors-and-api"),
  "/developer-api": () => import("./features/connectors-and-api"),
  "/capture": () => import("./features/receipt-capture"),
};
for (const meta of Object.values(AUTOMATION_PAGE_CONFIG)) {
  if (!ROUTE_CODE[meta.route]) ROUTE_CODE[meta.route] = P3_AUTOMATION;
}
const prefetched = new Set<string>();
function prefetchRoute(path: string) {
  if (prefetched.has(path)) return;
  const load = ROUTE_CODE[path];
  if (!load) return;
  prefetched.add(path);
  load().catch(() => prefetched.delete(path));
}
/** Hover and keyboard focus both start the download before the click lands. */
function prefetchProps(path: string) {
  return {
    onMouseEnter: () => prefetchRoute(path),
    onFocus: () => prefetchRoute(path),
    onTouchStart: () => prefetchRoute(path),
  };
}
const navigation = [
  { to: "/review", label: "Quick review", icon: ListChecks },
  { to: "/autonomous-office", label: "Autonomous office", icon: Bot },
  { to: "/ai-assistant", label: "AI assistant", icon: Sparkles },
  { to: "/financial-audit", label: "Financial audit", icon: ShieldCheck },
  { to: "/drafts", label: "Draft review", icon: FileText },
  { to: "/refunds", label: "Payments & refunds", icon: HandCoins },
  { to: "/advances", label: "Advances", icon: Landmark },
  { to: "/rules", label: "Bank rules", icon: WandSparkles },
  { to: "/openings", label: "Opening balances", icon: BookOpen },
  { to: "/activity", label: "Activity", icon: ActivityIcon },
  { to: "/search", label: "Search", icon: SearchIcon },
  { to: "/reminders", label: "Reminders", icon: Bell },
  { to: "/supplier-portals", label: "Supplier portals", icon: FolderOpen },
  { to: "/supplier-payments", label: "Supplier payments", icon: Wallet },
  { to: "/usage-limits", label: "Usage limits", icon: Gauge },
  { to: "/data-migration", label: "Data migration", icon: DatabaseZap },
  { to: "/bulk-import", label: "Bulk import", icon: Upload },
  { to: "/disaster-recovery", label: "Disaster recovery", icon: LifeBuoy },
  { to: "/inventory", label: "Inventory", icon: Package },
  { to: "/group-reporting", label: "Group reporting", icon: Network },
  { to: "/reconciliation", label: "Reconciliation", icon: Scale },
  { to: "/ledger", label: "General ledger", icon: BookOpen },
  { to: "/", label: "Overview", icon: LayoutDashboard },
  { to: "/banking", label: "Banking", icon: ArrowLeftRight },
  { to: "/sales", label: "Sales", icon: FileText },
  { to: "/purchases", label: "Purchases", icon: Truck },
  { to: "/people", label: "Contacts", icon: Users },
  { to: "/loans", label: "Loans", icon: Landmark },
  { to: "/evidence", label: "Documents", icon: FolderOpen },
  { to: "/reports", label: "Reports", icon: BarChart3 },
  { to: "/tax", label: "Tax returns", icon: Receipt },
  { to: "/portfolio", label: "Firm workspace", icon: Users },
  { to: "/projects", label: "Projects", icon: FolderOpen },
  { to: "/prepaids", label: "Prepaid expenses", icon: CalendarCheck },
  { to: "/accounts", label: "Accounts", icon: Layers },
  { to: "/close", label: "Month-end close", icon: CheckSquare },
];
class ErrorBoundary extends Component<
  { children: ReactNode },
  { failed: boolean }
> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    return this.state.failed ? (
      <main className="fatal">
        <h1>We couldn’t open this view.</h1>
        <p>Your saved records are safe. Reload the workspace to try again.</p>
        <Button onClick={() => window.location.reload()}>
          Reload workspace
        </Button>
      </main>
    ) : (
      this.props.children
    );
  }
}
const OTHER_PAGES: Record<string, string> = {
  "/settings": "Settings",
  "/settings/billing": "Billing",
  "/purchase-orders": "Purchase orders",
  "/collections": "Collections",
  "/connectors": "Connectors",
  "/developer-api": "Developer API",
  "/capture": "Receipt capture",
};
/** The name shown in the header and the browser tab for a page. */
function pageLabel(path: string) {
  return (
    navigation.find((n) => n.to === path)?.label ||
    OTHER_PAGES[path] ||
    Object.values(AUTOMATION_PAGE_CONFIG).find((m) => m.route === path)
      ?.title ||
    "Workspace"
  );
}
/** Keeps navigation usable when one view fails; changing page starts it afresh. */
class ViewErrorBoundary extends Component<
  { children: ReactNode },
  { failed: boolean }
> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    return this.state.failed ? (
      <section className="view-failed" role="alert">
        <h1>This page couldn’t be shown.</h1>
        <p>
          Your saved records are safe. Try again, or choose another page from
          the menu.
        </p>
        <Button onClick={() => this.setState({ failed: false })}>
          Try again
        </Button>
      </section>
    ) : (
      this.props.children
    );
  }
}
function Workspace() {
  const [onboardingReturn, setOnboardingReturn] = useState<{
    sessionId?: string;
    canceled?: boolean;
  }>(() => {
    if (typeof window === "undefined") return {};
    const params = new URLSearchParams(window.location.search);
    const state = params.get("onboarding_checkout");
    if (state === "success") {
      return { sessionId: params.get("session_id") || undefined };
    }
    if (state === "canceled") {
      return { canceled: true };
    }
    return {};
  });
  const [businessId, setBusinessId] = useState<string | undefined>(() => {
    if (typeof window === "undefined") return undefined;
    const params = new URLSearchParams(window.location.search);
    if (params.has("onboarding_checkout")) return undefined;
    const returnedBid = params.get("business_id");
    if (returnedBid && (params.has("billing") || params.has("quickbooks")))
      return returnedBid;
    return undefined;
  });
  const [mobile, setMobile] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [paletteQuery, setPaletteQuery] = useState("");
  const [paletteIndex, setPaletteIndex] = useState(0);
  const pwa = usePwaInstall();
  const [narrow, setNarrow] = useState(
    () =>
      typeof matchMedia !== "undefined" &&
      matchMedia("(max-width: 1023px)").matches,
  );
  useEffect(() => {
    if (typeof matchMedia === "undefined") return;
    const media = matchMedia("(max-width: 1023px)");
    const update = () => setNarrow(media.matches);
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, []);
  useEffect(() => {
    if (!narrow) setMobile(false);
  }, [narrow]);
  const [offline, setOffline] = useState(!navigator.onLine);
  useEffect(() => {
    const update = () => setOffline(!navigator.onLine);
    window.addEventListener("online", update);
    window.addEventListener("offline", update);
    return () => {
      window.removeEventListener("online", update);
      window.removeEventListener("offline", update);
    };
  }, []);
  const [theme, setTheme] = useState(() => {
    try {
      return (
        localStorage.getItem("ledgerpilot-theme") ||
        (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light")
      );
    } catch {
      return "light";
    }
  });
  const sidebarRef = useRef<HTMLElement>(null);
  const menuRef = useRef<HTMLButtonElement>(null);
  const closeNavigation = () => {
    setMobile(false);
    requestAnimationFrame(() => menuRef.current?.focus());
  };
  const location = useLocation();
  const finishNavigation = () => {
    if (!mobile) return;
    setMobile(false);
    requestAnimationFrame(() =>
      document.getElementById("main-content")?.focus(),
    );
  };
  useEffect(() => {
    if (!mobile) return;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const sidebar = sidebarRef.current;
    const links = () =>
      Array.from(
        sidebar?.querySelectorAll<HTMLElement>("a,button,summary") || [],
      ).filter((e) => e.offsetParent !== null);
    links()[0]?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setMobile(false);
        requestAnimationFrame(() => menuRef.current?.focus());
      }
      if (e.key === "Tab") {
        const entries = links(),
          first = entries[0],
          last = entries.at(-1);
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last?.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first?.focus();
        }
      }
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.body.style.overflow = previousOverflow;
      document.removeEventListener("keydown", onKey);
    };
  }, [mobile]);
  const navigate = useNavigate();
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    document
      .querySelector('meta[name="theme-color"]')
      ?.setAttribute(
        "content",
        getComputedStyle(document.documentElement)
          .getPropertyValue("--canvas")
          .trim(),
      );
    try {
      localStorage.setItem("ledgerpilot-theme", theme);
    } catch {
      /* Preference storage is optional. */
    }
  }, [theme]);
  useEffect(() => {
    setMobile(false);
    setPaletteOpen(false);
    document.getElementById("main-content")?.focus();
  }, [location.pathname]);
  useEffect(() => {
    if (!businessId) return;
    const onGlobalKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPaletteOpen((prev) => !prev);
        setPaletteQuery("");
        setPaletteIndex(0);
      }
    };
    window.addEventListener("keydown", onGlobalKey);
    return () => window.removeEventListener("keydown", onGlobalKey);
  }, [businessId]);
  const session = useQuery({
    queryKey: keys.session,
    queryFn: async ({ signal }) => {
      try {
        return await result(api.GET("/api/v1/auth/me", { signal }));
      } catch (error) {
        if (error instanceof ApiError && error.status === 401) return null;
        throw error;
      }
    },
  });
  const business = useQuery({
    queryKey: businessId ? keys.business(businessId) : ["no-business"],
    enabled: !!session.data && !!businessId,
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}", {
          signal,
          params: { path: { business_id: businessId! } },
        }),
      ),
  });
  const membership = useQuery({
    queryKey: ["business", businessId, "membership"],
    staleTime: 0,
    refetchOnWindowFocus: true,
    refetchInterval: 60000,
    enabled: !!session.data && !!businessId,
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/membership", {
          signal,
          params: { path: { business_id: businessId! } },
        }),
      ),
  });
  const activeUserRef = useRef<string | null>(null);
  useEffect(() => {
    const nextUserId = session.data?.id ?? null;
    if (session.data === null) {
      activeUserRef.current = null;
      setBusinessId(undefined);
      return;
    }
    if (
      nextUserId &&
      activeUserRef.current &&
      activeUserRef.current !== nextUserId
    ) {
      setBusinessId(undefined);
      queryClient.removeQueries({
        predicate: (query) =>
          query.queryKey[0] !== "session" &&
          query.queryKey[0] !== "auth-configuration",
      });
    }
    if (nextUserId) activeUserRef.current = nextUserId;
  }, [session.data]);
  useEffect(() => {
    if (
      businessId &&
      membership.error instanceof ApiError &&
      [403, 404].includes(membership.error.status)
    ) {
      void queryClient.cancelQueries({ queryKey: keys.business(businessId) });
      queryClient.removeQueries({ queryKey: keys.business(businessId) });
      setBusinessId(undefined);
      void queryClient.invalidateQueries({ queryKey: keys.businesses });
    }
  }, [businessId, membership.error]);
  const { locale, setLocale, tx } = useT();
  const saveLocale = useMutation({
    mutationFn: (next: AppLocale) =>
      result(
        api.PATCH("/api/v1/auth/me/preferences", {
          body: { preferred_locale: next },
        }),
      ),
    onSuccess: (_data, next) => {
      queryClient.setQueryData(
        keys.session,
        (prev: Record<string, unknown> | null | undefined) =>
          prev ? { ...prev, preferred_locale: next } : prev,
      );
    },
  });
  const handleLocaleChange = (next: AppLocale) => {
    setLocale(next);
    if (session.data) saveLocale.mutate(next);
  };
  useEffect(() => {
    const serverLocale = (
      session.data as { preferred_locale?: string } | undefined
    )?.preferred_locale;
    if (
      serverLocale === "en" ||
      serverLocale === "ur" ||
      serverLocale === "ur-Latn"
    ) {
      setLocale(serverLocale);
    }
  }, [session.data, setLocale]);
  const logout = useMutation({
    mutationFn: () => result(api.POST("/api/v1/auth/logout")),
    onSuccess: () => {
      setBusinessId(undefined);
      clearSession();
      queryClient.setQueryData(keys.session, null);
    },
  });
  useEffect(() => {
    if (session.data) rememberReturningDevice();
  }, [session.data]);
  useEffect(() => {
    if (!businessId) return;
    const connection = (
      navigator as Navigator & { connection?: { saveData?: boolean } }
    ).connection;
    if (connection?.saveData) return;
    const warm = () =>
      ["/", "/sales", "/purchases", "/banking", "/reports"].forEach(
        prefetchRoute,
      );
    const idle = (
      window as Window & {
        requestIdleCallback?: (cb: () => void) => number;
        cancelIdleCallback?: (id: number) => void;
      }
    ).requestIdleCallback;
    if (idle) {
      const id = idle(warm);
      return () => window.cancelIdleCallback?.(id);
    }
    const timer = window.setTimeout(warm, 1500);
    return () => window.clearTimeout(timer);
  }, [businessId]);
  const isPublicUpload = location.pathname.startsWith("/upload/");
  const pageTitle = isPublicUpload
    ? "Upload receipt"
    : !session.data
      ? "Account access"
      : location.pathname === "/audit-access"
        ? "Audit access"
        : !businessId
          ? "Choose a workspace"
          : pageLabel(location.pathname);
  useEffect(() => {
    document.title = tx(pageTitle) + " · LedgerPilot";
  }, [pageTitle, tx]);
  if (isPublicUpload) {
    const rawToken = location.pathname.slice("/upload/".length);
    let token = rawToken;
    try {
      token = decodeURIComponent(rawToken);
    } catch {
      token = rawToken;
    }
    return <PublicReceiptUpload token={token} />;
  }
  if (location.pathname.startsWith("/pay/")) {
    return (
      <Routes>
        <Route path="/pay/:token" element={<PublicPayLink />} />
      </Routes>
    );
  }
  if (session.isPending)
    return (
      <div className="boot">
        <span className="brand-mark">L</span>
        <Loading />
      </div>
    );
  if (session.error)
    return (
      <main className="fatal">
        <h1>Let’s reconnect.</h1>
        <p>We couldn’t reach your finance workspace.</p>
        <ErrorNotice
          error={session.error}
          retry={() => {
            void session.refetch();
          }}
        />
      </main>
    );
  if (!session.data) {
    if (location.pathname === "/" && !returningDevice()) return <Landing />;
    return (
      <Auth
        initialMode={location.pathname === "/sign-up" ? "register" : "login"}
      />
    );
  }
  if (["/sign-in", "/sign-up"].includes(location.pathname))
    return <Navigate to="/" replace />;
  if (location.pathname === "/audit-access")
    return <AuditRecipient accountId={session.data.id} />;
  const clearOnboardingReturn = () => {
    setOnboardingReturn({});
    if (typeof window !== "undefined") {
      const params = new URLSearchParams(window.location.search);
      if (params.has("onboarding_checkout") || params.has("session_id")) {
        params.delete("onboarding_checkout");
        params.delete("session_id");
        const clean = params.toString();
        window.history.replaceState({}, "", "/" + (clean ? `?${clean}` : ""));
      }
    }
  };
  if (!businessId)
    return (
      <BusinessChooser
        identity={session.data}
        onSignOut={() => logout.mutate()}
        signingOut={logout.isPending}
        signOutError={logout.error}
        initialOnboardingSessionId={onboardingReturn.sessionId}
        initialOnboardingCanceled={onboardingReturn.canceled}
        onClearOnboardingReturn={clearOnboardingReturn}
        onChoose={(id) => {
          setBusinessId(id);
          navigate("/");
        }}
      />
    );
  if (business.isPending) return <Loading />;
  if (business.error || !business.data)
    return (
      <main className="fatal">
        <ErrorNotice error={business.error || logout.error} />
        <div style={{ display: "flex", gap: "10px", flexWrap: "wrap" }}>
          <Button onClick={() => setBusinessId(undefined)}>
            Choose another business
          </Button>
          <Button
            variant="secondary"
            busy={logout.isPending}
            onClick={() => logout.mutate()}
          >
            <LogOut size={15} /> Sign out
          </Button>
        </div>
      </main>
    );
  return (
    <AccessContext.Provider value={membership.data?.items[0] || null}>
      <BusinessContext.Provider key={business.data.id} value={business.data}>
        <div className="app-layout">
          <a href="#main-content" className="skip-link">
            {tx("Skip to content")}
          </a>
          {mobile && (
            <button
              className="mobile-shade"
              aria-hidden="true"
              tabIndex={-1}
              onClick={closeNavigation}
            />
          )}
          <aside
            ref={sidebarRef}
            inert={narrow && !mobile}
            aria-hidden={(narrow && !mobile) || undefined}
            className={`sidebar ${mobile ? "is-open" : ""}`}
            id="workspace-navigation"
            aria-label="Primary navigation"
          >
            <div className="sidebar-brand">
              <NavLink className="brand" to="/" onClick={finishNavigation}>
                <span className="brand-mark">L</span>LedgerPilot
              </NavLink>
              <button
                className="icon-button mobile-only"
                aria-label={tx("Close navigation")}
                onClick={closeNavigation}
              >
                <X size={20} />
              </button>
            </div>
            <button
              className="business-switch"
              data-help-id="nav-workspace-switcher"
              onClick={async () => {
                await queryClient.cancelQueries({
                  queryKey: keys.business(businessId),
                });
                queryClient.removeQueries({
                  queryKey: keys.business(businessId),
                });
                setBusinessId(undefined);
              }}
            >
              <span className="business-avatar">
                {business.data.name.slice(0, 1).toUpperCase()}
              </span>
              <span>
                <strong>{business.data.name}</strong>
                <small>{tx("Business workspace")}</small>
              </span>
              <ChevronDown size={16} />
            </button>
            <span className="nav-label">{tx("WORKSPACE")}</span>
            <nav>
              {[
                {
                  title: "Workspace",
                  paths: [
                    "/",
                    "/review",
                    "/banking",
                    "/sales",
                    "/purchases",
                    "/people",
                    ...(business.data.p2_prepaids_available
                      ? ["/prepaids"]
                      : []),
                    ...(business.data.p2_projects_available
                      ? ["/projects"]
                      : []),
                    "/evidence",
                    "/reports",
                    "/tax",
                    "/inventory",
                  ],
                },
                {
                  title: "Accounting",
                  paths: [
                    "/ledger",
                    "/accounts",
                    "/drafts",
                    "/refunds",
                    "/advances",
                    "/loans",
                    "/reconciliation",
                    "/close",
                    "/financial-audit",
                  ],
                },
                {
                  title: "Manage",
                  paths: [
                    "/portfolio",
                    "/ai-assistant",
                    "/autonomous-office",
                    "/rules",
                    "/openings",
                    "/reminders",
                    "/supplier-portals",
                    "/supplier-payments",
                    "/activity",
                    "/search",
                  ],
                },
                {
                  title: "Advanced",
                  paths: [
                    "/usage-limits",
                    "/data-migration",
                    "/bulk-import",
                    "/disaster-recovery",
                    "/group-reporting",
                  ],
                },
              ].map((group) => (
                <div key={group.title} className="nav-group">
                  {group.title === "Workspace" ? (
                    group.paths.map((path) => {
                      const n = navigation.find((n) => n.to === path)!;
                      return (
                        <NavLink
                          end={path === "/"}
                          to={path}
                          key={path}
                          onClick={finishNavigation}
                          {...prefetchProps(path)}
                        >
                          <n.icon size={18} />
                          {tx(n.label)}
                        </NavLink>
                      );
                    })
                  ) : (
                    <details
                      open={
                        group.paths.includes(location.pathname) ||
                        (group.title === "Advanced" &&
                          ["/encryption-keys", "/enterprise-sso"].includes(
                            location.pathname,
                          ))
                      }
                    >
                      <summary>
                        {tx(group.title)}
                        <ChevronDown size={14} />
                      </summary>
                      {group.paths.map((path) => {
                        const n = navigation.find((n) => n.to === path)!;
                        return (
                          <NavLink
                            to={path}
                            key={path}
                            onClick={finishNavigation}
                            {...prefetchProps(path)}
                          >
                            <n.icon size={18} />
                            {tx(n.label)}
                          </NavLink>
                        );
                      })}
                    </details>
                  )}
                </div>
              ))}
            </nav>
            <div className="sidebar-bottom">
              <NavLink
                to="/settings"
                onClick={finishNavigation}
                {...prefetchProps("/settings")}
              >
                <SettingsIcon size={18} />
                {tx("Settings")}
              </NavLink>
            </div>
          </aside>
          <div className="workspace" inert={mobile}>
            <header className="workspace-header">
              <div className="breadcrumb">
                <button
                  className="icon-button mobile-only"
                  ref={menuRef}
                  aria-label={tx("Open navigation")}
                  aria-expanded={mobile}
                  aria-controls="workspace-navigation"
                  onClick={() => setMobile(true)}
                >
                  <Menu size={21} />
                </button>
                <span>{tx("Workspace")}</span>
                <span className="divider">/</span>
                <strong>{tx(pageLabel(location.pathname))}</strong>
              </div>
              <div className="header-actions">
                <button
                  type="button"
                  className="command-palette-trigger"
                  data-help-id="nav-command-palette"
                  aria-label={`${tx("Jump to…")} Ctrl+K`}
                  onClick={() => {
                    setPaletteOpen(true);
                    setPaletteQuery("");
                    setPaletteIndex(0);
                  }}
                >
                  <SearchIcon size={15} />
                  <span>{tx("Jump to…")}</span>
                  <kbd>Ctrl+K</kbd>
                </button>
                <NavLink
                  to="/search"
                  className="icon-button"
                  aria-label={tx("Search records")}
                  title={tx("Search records")}
                >
                  <FileSearch size={18} />
                </NavLink>
                {pwa.canInstall && (
                  <button
                    type="button"
                    className="button secondary"
                    onClick={() => void pwa.promptInstall()}
                  >
                    <Download size={15} />
                    {tx("Install app")}
                  </button>
                )}
                <select
                  aria-label="Language"
                  className="locale-select"
                  data-help-id="nav-language-select"
                  value={locale}
                  onChange={(e) =>
                    handleLocaleChange(e.target.value as AppLocale)
                  }
                >
                  <option value="en">EN</option>
                  <option value="ur">اردو</option>
                  <option value="ur-Latn">Roman Urdu</option>
                </select>
                <button
                  className="icon-button"
                  data-help-id="nav-theme-toggle"
                  aria-label={tx(
                    theme === "light"
                      ? "Switch to dark mode"
                      : "Switch to light mode",
                  )}
                  onClick={() => setTheme(theme === "light" ? "dark" : "light")}
                >
                  {theme === "light" ? <Moon size={18} /> : <Sun size={18} />}
                </button>
                <span
                  className="user-avatar"
                  title={session.data.email}
                  aria-label={session.data.email}
                >
                  {session.data.email.slice(0, 1).toUpperCase()}
                </span>
                <button
                  className="icon-button"
                  data-help-id="nav-sign-out"
                  aria-label={tx("Sign out")}
                  disabled={logout.isPending}
                  onClick={() => logout.mutate()}
                >
                  <LogOut size={18} />
                </button>
              </div>
            </header>
            <main id="main-content" className="main-content" tabIndex={-1}>
              {offline && (
                <p className="notice" role="status">
                  {tx("You’re offline. Reconnect before saving changes.")}
                </p>
              )}
              <ErrorNotice error={logout.error} />
              {/* The Suspense boundary stays mounted across pages, so while the
                  next page's code loads the current page stays on screen
                  (navigation runs in a transition) instead of flashing a
                  skeleton. The error boundary still resets per page. */}
              <Suspense fallback={<Loading />}>
                <ViewErrorBoundary key={location.pathname}>
                  <Routes>
                    <Route path="/drafts" element={<Drafts />} />
                    <Route path="/refunds" element={<Refunds />} />
                    <Route path="/advances" element={<Advances />} />
                    <Route path="/rules" element={<Rules />} />
                    <Route path="/openings" element={<Openings />} />
                    <Route path="/activity" element={<Activity />} />
                    <Route path="/search" element={<Search />} />
                    <Route
                      path="/reconciliation"
                      element={<Reconciliation />}
                    />
                    <Route path="/ledger" element={<Ledger />} />
                    <Route path="/" element={<Dashboard />} />
                    <Route path="/banking" element={<Banking />} />
                    <Route
                      path="/sales"
                      element={<Trade key="sales" kind="invoice" />}
                    />
                    <Route
                      path="/purchases"
                      element={<Trade key="purchases" kind="bill" />}
                    />
                    <Route path="/people" element={<People />} />
                    <Route path="/loans" element={<Loans />} />
                    <Route path="/evidence" element={<Evidence />} />
                    <Route path="/reports" element={<Reports />} />
                    <Route path="/tax" element={<TaxReturns />} />
                    <Route path="/projects" element={<Projects />} />
                    <Route path="/prepaids" element={<Prepaids />} />
                    <Route path="/accounts" element={<Accounts />} />
                    <Route path="/close" element={<Close />} />
                    <Route
                      path="/financial-audit"
                      element={<FinancialAudit />}
                    />
                    <Route path="/ai-assistant" element={<AICopilotHub />} />
                    <Route path="/review" element={<SwipeReview />} />
                    <Route
                      path="/autonomous-office"
                      element={<AutonomousOffice />}
                    />
                    {/* legacy-redirects */}
                    <Route
                      path="/p4-operations"
                      element={<Navigate to="/usage-limits" replace />}
                    />
                    <Route
                      path="/p4-migrations"
                      element={<Navigate to="/data-migration" replace />}
                    />
                    <Route
                      path="/p4-bulk-ingestion"
                      element={<Navigate to="/bulk-import" replace />}
                    />
                    <Route
                      path="/p4-disaster-recovery"
                      element={<Navigate to="/disaster-recovery" replace />}
                    />
                    <Route
                      path="/p4-inventory"
                      element={<Navigate to="/inventory" replace />}
                    />
                    <Route
                      path="/p4-group-consolidation"
                      element={<Navigate to="/group-reporting" replace />}
                    />
                    <Route
                      path="/ai-copilot"
                      element={<Navigate to="/ai-assistant" replace />}
                    />
                    <Route
                      path="/reminders"
                      element={
                        <P3AutomationHub
                          initialTab="reminders"
                          standalone
                          onRouteChange={navigate}
                        />
                      }
                    />
                    <Route
                      path="/supplier-portals"
                      element={
                        <P3AutomationHub
                          initialTab="portals"
                          standalone
                          onRouteChange={navigate}
                        />
                      }
                    />
                    <Route
                      path="/supplier-payments"
                      element={
                        <P3AutomationHub
                          initialTab="payments"
                          standalone
                          onRouteChange={navigate}
                        />
                      }
                    />
                    <Route
                      path="/reconciliation-sla"
                      element={
                        <P3AutomationHub
                          initialTab="sla"
                          standalone
                          onRouteChange={navigate}
                        />
                      }
                    />
                    <Route
                      path="/payout-reconciliation"
                      element={
                        <P3AutomationHub
                          initialTab="payouts"
                          standalone
                          onRouteChange={navigate}
                        />
                      }
                    />
                    <Route
                      path="/voice-instructions"
                      element={
                        <P3AutomationHub
                          initialTab="voice"
                          standalone
                          onRouteChange={navigate}
                        />
                      }
                    />
                    <Route
                      path="/encryption-keys"
                      element={
                        <P3AutomationHub
                          initialTab="encryption"
                          standalone
                          onRouteChange={navigate}
                        />
                      }
                    />
                    <Route
                      path="/ai-benchmarks"
                      element={
                        <P3AutomationHub
                          initialTab="ai-benchmarks"
                          standalone
                          onRouteChange={navigate}
                        />
                      }
                    />
                    <Route
                      path="/accounting-expansion"
                      element={
                        <P3AutomationHub
                          initialTab="accounting-expansion"
                          standalone
                          onRouteChange={navigate}
                        />
                      }
                    />
                    <Route
                      path="/enterprise-sso"
                      element={
                        <P3AutomationHub
                          initialTab="enterprise-sso"
                          standalone
                          onRouteChange={navigate}
                        />
                      }
                    />
                    <Route
                      path="/usage-limits"
                      element={
                        <P3AutomationHub
                          initialTab="p4-operations"
                          standalone
                          onRouteChange={navigate}
                        />
                      }
                    />
                    <Route
                      path="/data-migration"
                      element={
                        <P3AutomationHub
                          initialTab="p4-migrations"
                          standalone
                          onRouteChange={navigate}
                        />
                      }
                    />
                    <Route
                      path="/bulk-import"
                      element={
                        <P3AutomationHub
                          initialTab="p4-bulk-ingestion"
                          standalone
                          onRouteChange={navigate}
                        />
                      }
                    />
                    <Route
                      path="/disaster-recovery"
                      element={
                        <P3AutomationHub
                          initialTab="p4-disaster-recovery"
                          standalone
                          onRouteChange={navigate}
                        />
                      }
                    />
                    <Route path="/inventory" element={<TraderInventory />} />
                    <Route
                      path="/group-reporting"
                      element={
                        <P3AutomationHub
                          initialTab="p4-group-consolidation"
                          standalone
                          onRouteChange={navigate}
                        />
                      }
                    />
                    <Route path="/settings" element={<Settings />} />
                    <Route
                      path="/settings/billing"
                      element={<Settings initialSection="billing" />}
                    />
                    <Route path="/capture" element={<ReceiptCapture />} />
                    <Route
                      path="/purchase-orders"
                      element={
                        <PurchaseOrdersAndCollections initialSection="po" />
                      }
                    />
                    <Route
                      path="/collections"
                      element={
                        <PurchaseOrdersAndCollections initialSection="collections" />
                      }
                    />
                    <Route path="/portfolio" element={<PortfolioTriage />} />
                    <Route
                      path="/connectors"
                      element={<ConnectorsAndApi initialTab="connectors" />}
                    />
                    <Route
                      path="/developer-api"
                      element={<ConnectorsAndApi initialTab="developer" />}
                    />
                    <Route
                      path="*"
                      element={
                        <section className="empty">
                          <h1>{tx("This page isn’t here.")}</h1>
                          <NavLink to="/">{tx("Back to overview")}</NavLink>
                        </section>
                      }
                    />
                  </Routes>
                </ViewErrorBoundary>
              </Suspense>
              <footer className="workspace-footer">
                <span>LedgerPilot · {tx("Your finance office")}</span>
                <span>
                  {business.data.currency} · {business.data.timezone}
                </span>
              </footer>
              {paletteOpen &&
                (() => {
                  const paletteItems = [
                    ...navigation
                      .filter(
                        (item) =>
                          (item.to !== "/prepaids" ||
                            business.data.p2_prepaids_available) &&
                          (item.to !== "/projects" ||
                            business.data.p2_projects_available),
                      )
                      .map((item) => ({
                        id: item.to,
                        label: item.label,
                        hint: "Page",
                        run: () => navigate(item.to),
                      })),
                    {
                      id: "quick-new-invoice",
                      label: "Create a sales invoice",
                      hint: "Page",
                      run: () => navigate("/sales"),
                    },
                    {
                      id: "quick-new-bill",
                      label: "Record a supplier bill",
                      hint: "Page",
                      run: () => navigate("/purchases"),
                    },
                    {
                      id: "quick-new-journal",
                      label: "Post a journal entry",
                      hint: "Page",
                      run: () => navigate("/ledger"),
                    },
                    {
                      id: "quick-ask-books",
                      label: "View financial reports",
                      hint: "Page",
                      run: () => navigate("/reports"),
                    },
                    {
                      id: "quick-dispatch-reminder",
                      label: "Send a WhatsApp or Slack reminder",
                      hint: "Page",
                      run: () => navigate("/reminders"),
                    },
                    {
                      id: "/reconciliation-sla",
                      label: "Daily reconciliation",
                      hint: "Page",
                      run: () => navigate("/reconciliation-sla"),
                    },
                    {
                      id: "/payout-reconciliation",
                      label: "Bank feed and payouts",
                      hint: "Page",
                      run: () => navigate("/payout-reconciliation"),
                    },
                    {
                      id: "/voice-instructions",
                      label: "Voice notes",
                      hint: "Page",
                      run: () => navigate("/voice-instructions"),
                    },
                    {
                      id: "/encryption-keys",
                      label: "Data encryption",
                      hint: "Page",
                      run: () => navigate("/encryption-keys"),
                    },
                    {
                      id: "/ai-benchmarks",
                      label: "Document scanning",
                      hint: "Page",
                      run: () => navigate("/ai-benchmarks"),
                    },
                    {
                      id: "/accounting-expansion",
                      label: "Revenue and payroll",
                      hint: "Page",
                      run: () => navigate("/accounting-expansion"),
                    },
                    {
                      id: "/enterprise-sso",
                      label: "Single sign-on and data region",
                      hint: "Page",
                      run: () => navigate("/enterprise-sso"),
                    },
                    {
                      id: "/capture",
                      label: "Snap a mobile receipt",
                      hint: "Page",
                      run: () => navigate("/capture"),
                    },
                    {
                      id: "/purchase-orders",
                      label: "Purchase orders and price checks",
                      hint: "Page",
                      run: () => navigate("/purchase-orders"),
                    },
                    {
                      id: "/collections",
                      label: "Customer follow-up and call queue",
                      hint: "Page",
                      run: () => navigate("/collections"),
                    },
                    {
                      id: "/connectors",
                      label: "Connected feeds, Xero, Shopify and cloud folders",
                      hint: "Page",
                      run: () => navigate("/connectors"),
                    },
                    {
                      id: "/developer-api",
                      label: "Developer API keys and webhooks",
                      hint: "Page",
                      run: () => navigate("/developer-api"),
                    },
                    {
                      id: "/settings",
                      label: "Settings and integrations",
                      hint: "Page",
                      run: () => navigate("/settings"),
                    },
                    {
                      id: "/settings/billing",
                      label: "Billing and subscription",
                      hint: "Page",
                      run: () => navigate("/settings/billing"),
                    },
                    {
                      id: "action-ask-pilo",
                      label: "Ask Pilo — App Guide",
                      hint: "Ctrl+/",
                      run: () => {
                        window.dispatchEvent(
                          new CustomEvent("ledgerpilot:open-pilo"),
                        );
                      },
                    },
                    {
                      id: "action-theme",
                      label:
                        theme === "light"
                          ? "Switch to Dark Mode"
                          : "Switch to Light Mode",
                      hint: "Appearance",
                      run: () => setTheme(theme === "light" ? "dark" : "light"),
                    },
                    {
                      id: "action-switch-business",
                      label: "Switch workspace",
                      hint: business.data.name,
                      run: () => {
                        void (async () => {
                          await queryClient.cancelQueries({
                            queryKey: keys.business(businessId),
                          });
                          queryClient.removeQueries({
                            queryKey: keys.business(businessId),
                          });
                          setBusinessId(undefined);
                        })();
                      },
                    },
                  ].filter((item) => {
                    const q = paletteQuery.trim().toLowerCase();
                    if (!q) return true;
                    return (
                      item.label.toLowerCase().includes(q) ||
                      tx(item.label).toLowerCase().includes(q) ||
                      item.hint.toLowerCase().includes(q) ||
                      tx(item.hint).toLowerCase().includes(q)
                    );
                  });
                  const activeIdx =
                    paletteItems.length > 0
                      ? Math.min(paletteIndex, paletteItems.length - 1)
                      : 0;
                  const activeOptionId = paletteItems[activeIdx]
                    ? `command-palette-option-${activeIdx}`
                    : undefined;
                  return (
                    <Modal
                      open={true}
                      title="Quick Command Palette"
                      description="Filter and jump to any workspace view or action."
                      onClose={() => setPaletteOpen(false)}
                    >
                      <div className="command-palette">
                        <input
                          type="search"
                          role="combobox"
                          aria-expanded={true}
                          aria-controls="command-palette-listbox"
                          aria-activedescendant={activeOptionId}
                          aria-autocomplete="list"
                          aria-label={tx("Filter workspace commands")}
                          placeholder={tx(
                            "Jump to any view or action (e.g. Supplier payments, WhatsApp, Reconciliation)…",
                          )}
                          value={paletteQuery}
                          autoFocus
                          onChange={(e) => {
                            setPaletteQuery(e.target.value);
                            setPaletteIndex(0);
                          }}
                          onKeyDown={(e) => {
                            if (e.key === "ArrowDown") {
                              e.preventDefault();
                              setPaletteIndex((i) =>
                                paletteItems.length
                                  ? (i + 1) % paletteItems.length
                                  : 0,
                              );
                            } else if (e.key === "ArrowUp") {
                              e.preventDefault();
                              setPaletteIndex((i) =>
                                paletteItems.length
                                  ? (i - 1 + paletteItems.length) %
                                    paletteItems.length
                                  : 0,
                              );
                            } else if (
                              e.key === "Enter" &&
                              paletteItems[activeIdx]
                            ) {
                              e.preventDefault();
                              const chosen = paletteItems[activeIdx];
                              setPaletteOpen(false);
                              chosen.run();
                            }
                          }}
                        />
                        <div
                          id="command-palette-listbox"
                          className="command-palette-list"
                          role="listbox"
                          aria-label={tx("Workspace commands")}
                        >
                          {paletteItems.length === 0 ? (
                            <p className="muted" style={{ padding: "12px" }}>
                              {tx("No matching workspace views or commands.")}
                            </p>
                          ) : (
                            paletteItems.map((item, idx) => (
                              <button
                                type="button"
                                key={item.id}
                                id={`command-palette-option-${idx}`}
                                role="option"
                                aria-selected={idx === activeIdx}
                                className={`command-palette-item ${idx === activeIdx ? "is-active" : ""}`}
                                onMouseEnter={() => setPaletteIndex(idx)}
                                onClick={() => {
                                  setPaletteOpen(false);
                                  item.run();
                                }}
                              >
                                <span>{tx(item.label)}</span>
                                <small>{tx(item.hint)}</small>
                              </button>
                            ))
                          )}
                        </div>
                      </div>
                    </Modal>
                  );
                })()}
            </main>
          </div>
        </div>
        <Suspense fallback={null}>
          <HelperWidget />
        </Suspense>
      </BusinessContext.Provider>
    </AccessContext.Provider>
  );
}
export default function App() {
  return (
    <ErrorBoundary>
      <LocaleProvider>
        <QueryClientProvider client={queryClient}>
          <BrowserRouter>
            <Suspense fallback={<Loading />}>
              <Workspace />
            </Suspense>
          </BrowserRouter>
        </QueryClientProvider>
      </LocaleProvider>
      <SpeedInsights />
    </ErrorBoundary>
  );
}
