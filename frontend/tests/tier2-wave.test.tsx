import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { Landing } from "../src/features/landing";

vi.mock("../src/api/runtime", () => ({
  api: {
    GET: vi.fn(async () => ({
      data: {
        plans: [
          {
            id: "starter",
            name: "Starter",
            tagline: "Essential bookkeeping",
            price_display: "$200",
            monthly_equivalent: "$16.67/mo billed yearly",
            badge: "",
            features: ["Double-entry ledger", "Bank imports"],
          },
        ],
      },
      response: new Response(null, { status: 200 }),
    })),
  },
  result: async (p: Promise<{ data: unknown }>) => (await p).data,
}));

describe("Tier 2 GTM Landing Page", () => {
  it("highlights Pakistan/Gulf bank parsers, WhatsApp, Raast/Stripe links, and ZATCA tax", async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <Landing />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(screen.getByText(/Books you can trust, closed on time\./i)).toBeInTheDocument();
    expect(screen.getByText(/Local bank statement parsers/i)).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: /Run your books from WhatsApp/i }),
    ).toBeInTheDocument();
    expect(screen.getByText(/Approve payment runs with your code/i)).toBeInTheDocument();
    expect(screen.getByText(/Forward a receipt, get a draft bill/i)).toBeInTheDocument();
    expect(screen.getByText(/Get paid via Stripe and Raast/i)).toBeInTheDocument();
    expect(screen.getByText(/Pakistan tax, Gulf VAT and ZATCA/i)).toBeInTheDocument();
  });
});
