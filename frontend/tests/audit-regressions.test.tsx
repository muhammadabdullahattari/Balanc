import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { safeHttpsUrl } from "../src/lib/safe-url";
import { Table } from "../src/components/ui";
import { LocaleProvider } from "../src/i18n";
import { AccessContext, BusinessContext } from "../src/features/context";
import { BillingSettings } from "../src/features/billing";
import { api, queryClient } from "../src/api/runtime";

describe("safeHttpsUrl", () => {
  it("allows https URLs and rejects unsafe schemes or malformed strings", () => {
    expect(safeHttpsUrl("https://checkout.stripe.com/pay/cs_123")).toBe(
      "https://checkout.stripe.com/pay/cs_123",
    );
    expect(safeHttpsUrl("javascript:alert(1)")).toBeUndefined();
    expect(safeHttpsUrl("data:text/html,<script>alert(1)</script>")).toBeUndefined();
    expect(safeHttpsUrl("vbscript:msgbox(1)")).toBeUndefined();
    expect(safeHttpsUrl("http://evil.example/phish")).toBeUndefined();
    expect(safeHttpsUrl("/relative/path")).toBeUndefined();
    expect(safeHttpsUrl("")).toBeUndefined();
    expect(safeHttpsUrl(null)).toBeUndefined();
  });

  it("allows http localhost only when explicitly opted in", () => {
    expect(safeHttpsUrl("http://localhost:3000/embed")).toBeUndefined();
    expect(
      safeHttpsUrl("http://localhost:3000/embed", { allowHttpLocalhost: true }),
    ).toBe("http://localhost:3000/embed");
    expect(
      safeHttpsUrl("http://127.0.0.1:3000/embed", { allowHttpLocalhost: true }),
    ).toBe("http://127.0.0.1:3000/embed");
    expect(
      safeHttpsUrl("http://example.com/embed", { allowHttpLocalhost: true }),
    ).toBeUndefined();
  });
});

describe("Table numeric alignment", () => {
  it("right-aligns numeric column headers and cells and respects explicit align", () => {
    render(
      <LocaleProvider initialLocale="en">
        <Table
          caption="Ledger preview"
          rows={[{ id: "1", account: "Cash", amount: "100.00", custom: "42", note: "Total info" }]}
          rowKey={(r) => r.id}
          columns={[
            { label: "Account", render: (r) => r.account },
            { label: "Amount", render: (r) => r.amount },
            { label: "Metric", align: "right", render: (r) => r.custom },
            { label: "Total notes", align: "left", render: (r) => r.note },
          ]}
        />
      </LocaleProvider>,
    );

    expect(screen.getByRole("columnheader", { name: "Account" })).not.toHaveClass("num");
    expect(screen.getByRole("columnheader", { name: "Amount" })).toHaveClass("num");
    expect(screen.getByRole("columnheader", { name: "Metric" })).toHaveClass("num");
    expect(screen.getByRole("columnheader", { name: "Total notes" })).not.toHaveClass("num");
    expect(screen.getByText("100.00")).toHaveClass("num");
    expect(screen.getByText("42")).toHaveClass("num");
  });
});

describe("BillingSettings checkout return race", () => {
  const business = {
    id: "biz-1",
    name: "Acme Trading",
    currency: "USD",
    timezone: "UTC",
    jurisdiction: "US",
    basis: "accrual" as const,
    fiscal_month: 1,
    version: 1,
  };

  beforeEach(() => {
    queryClient.clear();
    window.history.replaceState(
      {},
      "",
      "/settings/billing?billing=success&session_id=cs_test_999",
    );
  });

  afterEach(() => {
    vi.restoreAllMocks();
    window.history.replaceState({}, "", "/");
  });

  it("waits until membership access loads before reconciling Stripe checkout return", async () => {
    const getSpy = vi.spyOn(api, "GET").mockImplementation((async (url: string) => {
      if (url.includes("/billing/plans")) {
        return { data: { plans: [] }, response: new Response(null, { status: 200 }) };
      }
      return {
        data: { status: "inactive", plan: null, customer: null },
        response: new Response(null, { status: 200 }),
      };
    }) as never);
    const postSpy = vi.spyOn(api, "POST").mockResolvedValue({
      data: { reconciled: true },
      response: new Response(null, { status: 200 }),
    } as never);

    const view = render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter>
          <LocaleProvider initialLocale="en">
            <BusinessContext.Provider value={business as never}>
              <AccessContext.Provider value={null}>
                <BillingSettings />
              </AccessContext.Provider>
            </BusinessContext.Provider>
          </LocaleProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    // While access is still loading (null), reconcile must NOT have fired or stripped the URL param
    expect(postSpy).not.toHaveBeenCalled();
    expect(window.location.search).toContain("session_id=cs_test_999");

    // Once membership resolves as owner, reconcile fires with session_id
    view.rerender(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter>
          <LocaleProvider initialLocale="en">
            <BusinessContext.Provider value={business as never}>
              <AccessContext.Provider
                value={{ role: "owner", can_post: true, can_invite: true } as never}
              >
                <BillingSettings />
              </AccessContext.Provider>
            </BusinessContext.Provider>
          </LocaleProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(postSpy).toHaveBeenCalledWith(
        "/api/v1/businesses/{business_id}/billing/reconcile",
        expect.objectContaining({
          params: {
            path: { business_id: "biz-1" },
            query: { session_id: "cs_test_999" },
          },
        }),
      );
    });
    expect(getSpy).toHaveBeenCalled();
  });
});
