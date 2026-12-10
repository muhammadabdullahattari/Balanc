import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ConsoleShell } from "../src/App";
import { adminApi, AdminApiError } from "../src/api/client";

vi.mock("qrcode", () => ({
  default: {
    toString: vi.fn().mockResolvedValue("<svg data-testid='mock-qr'></svg>"),
  },
}));

function renderConsole() {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={qc}>
      <ConsoleShell />
    </QueryClientProvider>,
  );
}

describe("Platform Admin Console UI", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("guides first-login admin through password -> QR 2FA setup -> Executive Dashboard", async () => {
    vi.spyOn(adminApi, "me").mockRejectedValue(
      new AdminApiError(404, "ERR_NOT_FOUND", "Record not found."),
    );
    vi.spyOn(adminApi, "login").mockResolvedValue({
      status: "mfa_setup_required",
      challenge_token: "challenge-token-1234567890",
      otpauth_uri: "otpauth://totp/LedgerPilot%20Console:founder@example.com?secret=JBSWY3DPEHPK3PXP",
      manual_secret: "JBSWY3DPEHPK3PXP",
    });
    vi.spyOn(adminApi, "enrollVerifyMfa").mockResolvedValue({
      id: "admin-1",
      email: "founder@example.com",
      name: "Founder Admin",
      role: "super_admin",
      mfa_verified: true,
      active: true,
      last_login_at: "2026-12-10T10:00:00Z",
      created_at: "2026-12-01T10:00:00Z",
    });
    vi.spyOn(adminApi, "dashboard").mockResolvedValue({
      users: {
        total_users: 42,
        verified_users: 39,
        suspended_users: 1,
        signups_7d: 8,
        signups_30d: 25,
      },
      logins: { active_24h: 12, active_7d: 28, active_30d: 35, active_sessions: 14 },
      workspaces: {
        total_workspaces: 30,
        paid_workspaces: 18,
        comped_workspaces: 2,
        unpaid_workspaces: 10,
        starter_count: 10,
        growth_count: 7,
        enterprise_count: 3,
      },
      revenue: { total_collected_cents: 1850000, pending_checkouts: 2, paid_checkouts: 18 },
      daily_trend: [{ day: "2026-12-10", signups: 3, revenue_cents: 120000 }],
      recent_logins: [
        {
          id: "ev-1",
          user_id: "u-1",
          email: "owner@carshop.pk",
          auth_method: "password_mfa",
          ip_address: "10.0.0.1",
          created_at: "2026-12-10T09:50:00Z",
        },
      ],
      recent_subscriptions: [
        {
          id: "cs_1",
          user_email: "owner@carshop.pk",
          workspace_name: "The car shop",
          plan: "growth",
          status: "claimed",
          amount_paid: 49900,
          currency: "usd",
          created_at: "2026-12-09T12:00:00Z",
        },
      ],
    });
    vi.spyOn(adminApi, "listErrorLogs").mockResolvedValue({
      total: 0,
      summary: { open_count: 0, errors_24h: 0, critical_5xx_24h: 0, affected_users_24h: 0 },
      features: [],
      items: [],
    });

    renderConsole();

    await waitFor(() => {
      expect(screen.getByLabelText(/Admin email/i)).toBeInTheDocument();
    });

    fireEvent.change(screen.getByLabelText(/Admin email/i), {
      target: { value: "founder@example.com" },
    });
    fireEvent.change(screen.getByLabelText(/^Password$/i), {
      target: { value: "SuperSecretAdmin!2026" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Continue to 2FA/i }));

    await waitFor(() => {
      expect(screen.getByText("First-login 2FA setup required")).toBeInTheDocument();
      expect(screen.getByText("JBSWY3DPEHPK3PXP")).toBeInTheDocument();
    });

    fireEvent.change(screen.getByLabelText(/6-digit verification code/i), {
      target: { value: "654321" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Verify & enter Console/i }));

    await waitFor(() => {
      expect(screen.getByText("Executive Overview")).toBeInTheDocument();
      expect(screen.getByText("$18,500.00")).toBeInTheDocument();
      expect(screen.getByText("The car shop")).toBeInTheDocument();
      expect(screen.getByRole("button", { name: /Admin Team/i })).toBeInTheDocument();
    });
  });

  it("enforces RBAC navigation hiding for billing_viewer role", async () => {
    vi.spyOn(adminApi, "me").mockResolvedValue({
      id: "admin-2",
      email: "finance@example.com",
      name: "Finance Viewer",
      role: "billing_viewer",
      mfa_verified: true,
      active: true,
      last_login_at: "2026-12-10T10:00:00Z",
      created_at: "2026-12-01T10:00:00Z",
    });
    vi.spyOn(adminApi, "dashboard").mockResolvedValue({
      users: { total_users: 5, verified_users: 5, suspended_users: 0, signups_7d: 1, signups_30d: 5 },
      logins: { active_24h: 2, active_7d: 4, active_30d: 5, active_sessions: 2 },
      workspaces: {
        total_workspaces: 4,
        paid_workspaces: 2,
        comped_workspaces: 0,
        unpaid_workspaces: 2,
        starter_count: 2,
        growth_count: 0,
        enterprise_count: 0,
      },
      revenue: { total_collected_cents: 59800, pending_checkouts: 0, paid_checkouts: 2 },
      daily_trend: [],
      recent_logins: [],
      recent_subscriptions: [],
    });

    renderConsole();

    await waitFor(() => {
      expect(screen.getByText("Executive Overview")).toBeInTheDocument();
    });

    const nav = within(screen.getByRole("navigation", { name: /Admin Console/i }));
    expect(nav.getByRole("button", { name: /Workspaces/i })).toBeInTheDocument();
    expect(nav.getByRole("button", { name: /Plans & Revenue/i })).toBeInTheDocument();
    expect(nav.queryByRole("button", { name: /Users & Logins/i })).not.toBeInTheDocument();
    expect(nav.queryByRole("button", { name: /Error Logs/i })).not.toBeInTheDocument();
    expect(nav.queryByRole("button", { name: /System Health/i })).not.toBeInTheDocument();
    expect(nav.queryByRole("button", { name: /Audit Log/i })).not.toBeInTheDocument();
    expect(nav.queryByRole("button", { name: /Admin Team/i })).not.toBeInTheDocument();
  });

  it("lists one-line error logs with email, feature & file:line and opens full stack trace on click", async () => {
    vi.spyOn(adminApi, "me").mockResolvedValue({
      id: "admin-1",
      email: "founder@example.com",
      name: "Founder Admin",
      role: "super_admin",
      mfa_verified: true,
      active: true,
      last_login_at: "2026-12-10T10:00:00Z",
      created_at: "2026-12-01T10:00:00Z",
    });
    vi.spyOn(adminApi, "dashboard").mockResolvedValue({
      users: { total_users: 5, verified_users: 5, suspended_users: 0, signups_7d: 1, signups_30d: 5 },
      logins: { active_24h: 2, active_7d: 4, active_30d: 5, active_sessions: 2 },
      workspaces: {
        total_workspaces: 4,
        paid_workspaces: 2,
        comped_workspaces: 0,
        unpaid_workspaces: 2,
        starter_count: 2,
        growth_count: 0,
        enterprise_count: 0,
      },
      revenue: { total_collected_cents: 59800, pending_checkouts: 0, paid_checkouts: 2 },
      daily_trend: [],
      recent_logins: [],
      recent_subscriptions: [],
    });
    vi.spyOn(adminApi, "listErrorLogs").mockResolvedValue({
      total: 1,
      summary: { open_count: 1, errors_24h: 1, critical_5xx_24h: 1, affected_users_24h: 1 },
      features: ["Payments & Refunds"],
      items: [
        {
          id: "err-1",
          request_id: "2efbe1c1-566a-4b07-9c17-37b5406e90a0",
          severity: "error",
          status_code: 500,
          error_code: "ERR_INTERNAL",
          error_type: "KeyError",
          message: "KeyError: 'credit_note_id'",
          feature: "Payments & Refunds",
          method: "POST",
          path: "/api/v1/businesses/biz-1/refunds",
          user_id: "u-1",
          user_email: "owner@carshop.pk",
          business_id: "biz-1",
          workspace_name: "The car shop",
          source_file: "ledgerpilot/trade/router.py",
          source_line: 412,
          source_function: "record_refund",
          code_line: "cid = payload['credit_note_id']",
          resolved: false,
          resolved_at: null,
          created_at: "2026-12-10T10:15:00Z",
        },
      ],
    });
    vi.spyOn(adminApi, "errorLogDetail").mockResolvedValue({
      id: "err-1",
      request_id: "2efbe1c1-566a-4b07-9c17-37b5406e90a0",
      severity: "error",
      status_code: 500,
      error_code: "ERR_INTERNAL",
      error_type: "KeyError",
      message: "KeyError: 'credit_note_id'",
      feature: "Payments & Refunds",
      method: "POST",
      path: "/api/v1/businesses/biz-1/refunds",
      user_id: "u-1",
      user_email: "owner@carshop.pk",
      business_id: "biz-1",
      workspace_name: "The car shop",
      source_file: "ledgerpilot/trade/router.py",
      source_line: 412,
      source_function: "record_refund",
      code_line: "cid = payload['credit_note_id']",
      traceback_text: "Traceback (most recent call last):\n  File \"ledgerpilot/trade/router.py\", line 412\nKeyError: 'credit_note_id'",
      details: { ip_address: "10.0.0.5" },
      resolved: false,
      resolved_at: null,
      resolved_by_email: null,
      created_at: "2026-12-10T10:15:00Z",
    });

    renderConsole();

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Error Logs/i })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("button", { name: /Error Logs/i }));

    await waitFor(() => {
      expect(screen.getByText("owner@carshop.pk")).toBeInTheDocument();
      expect(screen.getByText("ledgerpilot/trade/router.py:412")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByText("ledgerpilot/trade/router.py:412"));

    await waitFor(() => {
      expect(
        screen.getByRole("heading", { name: "Exact Failure Line" }),
      ).toBeInTheDocument();
      expect(screen.getByText("Full Stack Trace (Scrubbed)")).toBeInTheDocument();
      expect(screen.getByText("cid = payload['credit_note_id']")).toBeInTheDocument();
    });
  });
});
