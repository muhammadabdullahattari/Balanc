import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { api } from "../src/api/runtime";
import {
  AccessContext,
  BusinessContext,
  type Business,
} from "../src/features/context";
import { Refunds } from "../src/features/refunds";

const bid = "42132f25-4948-45c0-9142-8def637b0a9c";
const partyId = "11111111-1111-4111-8111-111111111111";
const bankId = "22222222-2222-4222-8222-222222222222";
const controlId = "33333333-3333-4333-8333-333333333333";
const paymentId = "0fe1f131-c747-47f1-afdd-2f5ddf79e063";
const billId = "44444444-4444-4444-8444-444444444444";
const creditNoteId = "55555555-5555-4555-8555-555555555555";

const business = {
  id: bid,
  name: "The car shop",
  currency: "PKR",
  currency_precision: 2,
  timezone: "UTC",
  basis: "accrual",
  version: 5,
  policy_version: 1,
  fiscal_month: 1,
  jurisdiction: "PK",
  p2_projects_available: true,
  p2_insights_available: true,
  p2_retention_available: true,
  p2_audit_available: true,
  p2_reconciliation_available: true,
  p2_micro_close_available: true,
  p2_prepaids_available: true,
} as Business;

function renderRefunds() {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <AccessContext.Provider
          value={{
            user_id: "d1c40361-f7c0-47c2-8df2-c4acb6ebfab6",
            role: "owner",
            can_post: true,
            can_invite: true,
          }}
        >
          <BusinessContext.Provider value={business}>
            <Refunds />
          </BusinessContext.Provider>
        </AccessContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.restoreAllMocks());

describe("Payments and refunds", () => {
  it("selects an issued credit note UUID from dropdown and posts a valid refund payload", async () => {
    const user = userEvent.setup();
    const postedBodies: unknown[] = [];

    vi.spyOn(api, "GET").mockImplementation(((
      url: string,
      opts?: { params?: { query?: { kind?: string } } },
    ) => {
      if (url.endsWith("/payments")) {
        return Promise.resolve({
          data: {
            items: [
              {
                id: paymentId,
                kind: "payment",
                party_id: partyId,
                accounting_date: "2026-12-06",
                bank_account_id: bankId,
                control_account_id: controlId,
                total: "300.00",
                fee_amount: "0.00",
                fee_account_id: null,
                journal_id: "66666666-6666-4666-8666-666666666666",
                original_payment_id: null,
                allocations: [{ document_id: billId, amount: "300.00" }],
              },
            ],
            next_cursor: null,
          },
          response: new Response(null, { status: 200 }),
        });
      }
      if (url.endsWith("/parties")) {
        return Promise.resolve({
          data: {
            items: [{ id: partyId, name: "Robertson & Associates", roles: ["supplier"] }],
            next_cursor: null,
          },
          response: new Response(null, { status: 200 }),
        });
      }
      if (url.endsWith("/accounts")) {
        return Promise.resolve({
          data: { items: [], next_cursor: null },
          response: new Response(null, { status: 200 }),
        });
      }
      if (url.endsWith("/trade-documents")) {
        const kind = opts?.params?.query?.kind;
        if (kind === "vendor_credit") {
          return Promise.resolve({
            data: {
              items: [
                {
                  id: creditNoteId,
                  kind: "vendor_credit",
                  number: "VCN-2026-01",
                  party_id: partyId,
                  accounting_date: "2026-12-07",
                  total: "100.00",
                  original_id: billId,
                },
              ],
              next_cursor: null,
            },
            response: new Response(null, { status: 200 }),
          });
        }
        return Promise.resolve({
          data: {
            items: [
              {
                id: billId,
                kind: "bill",
                number: "BILL-QB-90",
                party_id: partyId,
                accounting_date: "2026-12-01",
                total: "300.00",
                original_id: null,
              },
            ],
            next_cursor: null,
          },
          response: new Response(null, { status: 200 }),
        });
      }
      return Promise.resolve({
        data: business,
        response: new Response(null, { status: 200 }),
      });
    }) as never);

    vi.spyOn(api, "POST").mockImplementation(((
      _url: string,
      opts?: { body?: unknown },
    ) => {
      postedBodies.push(opts?.body);
      return Promise.resolve({
        data: {
          id: "77777777-7777-4777-8777-777777777777",
          journal_id: "88888888-8888-4888-8888-888888888888",
        },
        response: new Response(null, { status: 201 }),
      });
    }) as never);

    renderRefunds();

    expect(await screen.findByText("Robertson & Associates")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Record refund" }));

    // Credit note dropdown loads and auto-selects #VCN-2026-01 with its real UUID value
    const creditSelect = (await screen.findByLabelText(
      /Issued supplier credit note/i,
    )) as HTMLSelectElement;
    expect(creditSelect.value).toBe(creditNoteId);
    expect(creditSelect).toHaveTextContent("#VCN-2026-01");

    const amountInput = screen.getByLabelText(/Refund amount/i);
    await user.clear(amountInput);
    await user.type(amountInput, "100");

    await user.click(screen.getByRole("button", { name: "Review refund" }));

    expect(await screen.findByText(/#VCN-2026-01/i)).toBeInTheDocument();
    await user.click(
      screen.getByRole("button", { name: "Approve refund record" }),
    );

    await waitFor(() => expect(postedBodies).toHaveLength(1));
    const body = postedBodies[0] as {
      kind: string;
      allocations: Array<{ document_id: string; credit_note_id: string; amount: string }>;
    };
    expect(body.kind).toBe("vendor_refund");
    expect(body.allocations[0]).toEqual({
      document_id: billId,
      credit_note_id: creditNoteId,
      amount: "100",
    });
  });

  it("guides the user to issue a credit note first when none exists and blocks invalid submission", async () => {
    const user = userEvent.setup();

    vi.spyOn(api, "GET").mockImplementation(((url: string) => {
      if (url.endsWith("/payments")) {
        return Promise.resolve({
          data: {
            items: [
              {
                id: paymentId,
                kind: "payment",
                party_id: partyId,
                accounting_date: "2026-12-06",
                bank_account_id: bankId,
                control_account_id: controlId,
                total: "300.00",
                fee_amount: "0.00",
                fee_account_id: null,
                journal_id: "66666666-6666-4666-8666-666666666666",
                original_payment_id: null,
                allocations: [{ document_id: billId, amount: "300.00" }],
              },
            ],
            next_cursor: null,
          },
          response: new Response(null, { status: 200 }),
        });
      }
      if (url.endsWith("/parties")) {
        return Promise.resolve({
          data: {
            items: [{ id: partyId, name: "Robertson & Associates", roles: ["supplier"] }],
            next_cursor: null,
          },
          response: new Response(null, { status: 200 }),
        });
      }
      return Promise.resolve({
        data: { items: [], next_cursor: null },
        response: new Response(null, { status: 200 }),
      });
    }) as never);

    renderRefunds();
    await user.click(await screen.findByRole("button", { name: "Record refund" }));

    expect(
      await screen.findByText(/No supplier credit note has been issued/i),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", {
        name: /Go to Purchases to issue a supplier credit/i,
      }),
    ).toHaveAttribute("href", "/purchases");
    expect(
      screen.getByRole("button", { name: "Review refund" }),
    ).toBeDisabled();
  });
});
