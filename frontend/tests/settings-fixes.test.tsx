import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { api } from "../src/api/runtime";
import {
  AccessContext,
  BusinessContext,
  type Business,
} from "../src/features/context";
import { checkShare } from "../src/features/audit-access";
import { CleanupControls } from "../src/features/cleanup";
import { openPickersOnClick } from "../src/pickers";

const me = "d1c40361-f7c0-47c2-8df2-c4acb6ebfab6";
const other = "9b2e7d5a-1c0e-4f84-8a6d-3f2b8c1e4a6d";
const business = {
  id: "42132f25-4948-45c0-9142-8def637b0a9c",
  name: "Meridian Studio",
  currency: "PKR",
  currency_precision: 2,
  timezone: "UTC",
  basis: "accrual",
  version: 2,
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

afterEach(() => vi.restoreAllMocks());

describe("Sharing audit workpapers", () => {
  it("explains an email or a word instead of sending them", () => {
    const found = checkShare("someone@example.com", "one");
    expect(found.recipient).toMatch(/not their email/);
    expect(found.reports).toMatch(/aren't report references: one/);
  });
  it("accepts proper references", () => {
    expect(checkShare(other, `${me}\n${other}`)).toEqual({});
  });
});

describe("Date fields", () => {
  it("open the calendar from a click anywhere in the field", () => {
    openPickersOnClick(document);
    const field = document.createElement("input");
    field.type = "date";
    const showPicker = vi.fn();
    Object.defineProperty(field, "showPicker", { value: showPicker });
    document.body.append(field);
    field.click();
    expect(showPicker).toHaveBeenCalledTimes(1);
    field.disabled = true;
    field.click();
    expect(showPicker).toHaveBeenCalledTimes(1);
    field.remove();
  });
});

describe("Cleanup policy approval", () => {
  it("tells the creator a second reviewer must approve instead of a dead button", async () => {
    vi.spyOn(api, "GET").mockImplementation(((url: string) =>
      Promise.resolve({
        data: url.endsWith("/policies")
          ? [
              {
                id: "p1",
                record_type: "document_payload",
                location: "local_evidence",
                retention_days: 1,
                approval_role: "owner",
                reference: "mine",
                created_by: me,
                approved_by: null,
                approved_at: null,
                created_at: "2026-12-01T10:00:00Z",
              },
              {
                id: "p2",
                record_type: "document_payload",
                location: "local_evidence",
                retention_days: 7,
                approval_role: "owner",
                reference: "theirs",
                created_by: other,
                approved_by: null,
                approved_at: null,
                created_at: "2026-12-01T10:00:00Z",
              },
            ]
          : [],
        response: new Response(null, { status: 200 }),
      })) as never);
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter>
          <AccessContext.Provider
            value={{
              user_id: me,
              role: "owner",
              can_post: true,
              can_invite: true,
            }}
          >
            <BusinessContext.Provider value={business}>
              <CleanupControls />
            </BusinessContext.Provider>
          </AccessContext.Provider>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(
      await screen.findByText("Waiting for a second reviewer"),
    ).toBeTruthy();
    expect(
      screen.getAllByRole("button", { name: "Approve policy" }),
    ).toHaveLength(1);
  });
});
