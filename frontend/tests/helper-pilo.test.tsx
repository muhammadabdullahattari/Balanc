import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { LocaleProvider } from "../src/i18n";
import { BusinessContext } from "../src/features/context";
import { HelperWidget, OPEN_PILO_EVENT } from "../src/features/helper/HelperWidget";
import { api, queryClient } from "../src/api/runtime";

const business = {
  id: "biz-pilo-1",
  name: "Car Shop",
  currency: "PKR",
  timezone: "Asia/Karachi",
  jurisdiction: "PK",
  basis: "accrual" as const,
  fiscal_month: 7,
  created_at: "2026-01-01T00:00:00Z",
};

function renderWidget(initialRoute = "/sales") {
  return render(
    <QueryClientProvider client={queryClient}>
      <LocaleProvider initialLocale="en">
        <MemoryRouter initialEntries={[initialRoute]}>
          <BusinessContext.Provider value={business}>
            <div>
              <button type="button" data-help-id="trade-new-document">
                New invoice
              </button>
              <button type="button" data-help-id="nav-command-palette">
                Jump to…
              </button>
              <HelperWidget />
            </div>
          </BusinessContext.Provider>
        </MemoryRouter>
      </LocaleProvider>
    </QueryClientProvider>,
  );
}

describe("Pilo animated helper widget", () => {
  beforeEach(() => {
    window.localStorage.clear();
    queryClient.clear();
    Element.prototype.scrollIntoView = vi.fn();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("opens on launcher click, loads suggestions, answers a question, and runs a spotlight tour", async () => {
    const getSpy = vi.spyOn(api, "GET").mockResolvedValue({
      data: {
        route: "/sales",
        suggestions: ["How do I create a sales invoice?"],
        quick_tour_title: "Sales & Invoices",
        quick_tour: [
          {
            target: "trade-new-document",
            route: "/sales",
            title: "Create a sales invoice",
            body: "Click New invoice to add a customer, line items, and post.",
          },
        ],
      },
      error: undefined,
      response: new Response(null, { status: 200 }),
    } as never);

    const postSpy = vi.spyOn(api, "POST").mockResolvedValue({
      data: {
        answer: "Use Sales to create and post customer invoices.",
        steps: [
          "Open Sales in the left sidebar.",
          "Click New invoice and fill in the customer and line items.",
        ],
        links: [{ label: "Open Sales", route: "/sales" }],
        tour: [
          {
            target: "trade-new-document",
            route: "/sales",
            title: "Create a sales invoice",
            body: "Click New invoice to begin.",
          },
          {
            target: "nav-command-palette",
            route: "/sales",
            title: "Quick jump anywhere",
            body: "Use Ctrl+K to jump between pages.",
          },
        ],
        tour_title: "Sales & Invoices",
        sources: ["sales-invoices"],
        mood: "happy",
        grounded: true,
        used_llm: false,
      },
      error: undefined,
      response: new Response(null, { status: 200 }),
    } as never);

    renderWidget("/sales");

    const launcher = screen.getByTestId("pilo-launcher");
    fireEvent.click(launcher);

    await waitFor(() => {
      expect(screen.getByTestId("pilo-panel")).toBeInTheDocument();
      expect(
        screen.getByText("How do I create a sales invoice?"),
      ).toBeInTheDocument();
    });
    expect(getSpy).toHaveBeenCalled();

    // Click suggested question
    fireEvent.click(screen.getByText("How do I create a sales invoice?"));

    await waitFor(() => {
      expect(
        screen.getByText("Use Sales to create and post customer invoices."),
      ).toBeInTheDocument();
      expect(screen.getByText("Guide me: Sales & Invoices (2)")).toBeInTheDocument();
    });
    expect(postSpy).toHaveBeenCalled();

    // Launch spotlight walkthrough
    fireEvent.click(screen.getByText("Guide me: Sales & Invoices (2)"));

    await waitFor(() => {
      expect(screen.getByText("Create a sales invoice")).toBeInTheDocument();
      expect(screen.getByText("Sales & Invoices · Step 1 / 2")).toBeInTheDocument();
    });

    // Advance to step 2 and finish
    fireEvent.click(screen.getByRole("button", { name: /Next/i }));
    await waitFor(() => {
      expect(screen.getByText("Quick jump anywhere")).toBeInTheDocument();
      expect(screen.getByText("Sales & Invoices · Step 2 / 2")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /Done/i }));
    await waitFor(() => {
      expect(screen.queryByText("Quick jump anywhere")).not.toBeInTheDocument();
    });
  });

  it("opens via custom event even after being hidden", async () => {
    vi.spyOn(api, "GET").mockResolvedValue({
      data: { route: "/sales", suggestions: [], quick_tour: [] },
      error: undefined,
      response: new Response(null, { status: 200 }),
    } as never);

    renderWidget("/sales");

    fireEvent.click(screen.getByTestId("pilo-launcher"));
    await waitFor(() => {
      expect(screen.getByTestId("pilo-panel")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /Hide Pilo button/i }));
    expect(screen.queryByTestId("pilo-launcher")).not.toBeInTheDocument();

    window.dispatchEvent(new CustomEvent(OPEN_PILO_EVENT));
    await waitFor(() => {
      expect(screen.getByTestId("pilo-panel")).toBeInTheDocument();
    });
  });
});
