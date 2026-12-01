import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { api } from "../src/api/runtime";
import {
  AccessContext,
  BusinessContext,
  type Business,
} from "../src/features/context";
import { Accounts, People } from "../src/features/directory";

const workspace: Business = {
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
};

const clients: QueryClient[] = [];

function mount(node: React.ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  clients.push(client);
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <AccessContext.Provider
          value={{
            user_id: "d1c40361-f7c0-47c2-8df2-c4acb6ebfab6",
            role: "owner",
            active: true,
            can_post: true,
            can_invite: true,
            version: 1,
          }}
        >
          <BusinessContext.Provider value={workspace}>
            {node}
          </BusinessContext.Provider>
        </AccessContext.Provider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  vi.restoreAllMocks();
  clients.forEach((c) => c.clear());
  clients.length = 0;
});

function ok(data: unknown, status = 200) {
  return { data, response: new Response(null, { status }) };
}

const cash = {
  id: "a1",
  code: "1000",
  name: "Cash",
  kind: "asset",
  control: null,
  active: true,
  version: 0,
  in_use: true,
};
const rent = {
  ...cash,
  id: "a2",
  code: "5200",
  name: "Rent",
  kind: "expense",
  in_use: false,
};

describe("Chart of accounts with AI", () => {
  it("drafts accounts from a sentence, lets you edit and remove rows, then creates them together", async () => {
    vi.spyOn(api, "GET").mockResolvedValue(
      ok({ items: [cash], next_cursor: null }) as never,
    );
    const post = vi.spyOn(api, "POST").mockImplementation(((url: string) =>
      Promise.resolve(
        url.endsWith("/ai/form-drafts")
          ? ok({
              form: "accounts",
              draft: {
                accounts: [
                  {
                    code: "1100",
                    name: "Meezan bank",
                    kind: "asset",
                    control: null,
                  },
                  {
                    code: "4000",
                    name: "Sales",
                    kind: "income",
                    control: null,
                  },
                  {
                    code: "5100",
                    name: "Salaries",
                    kind: "expense",
                    control: null,
                  },
                ],
              },
              notes: ["Left out 1000 Cash: code 1000 is already used by Cash."],
            })
          : ok({ ids: ["n1", "n2"] }, 201),
      )) as never);
    const user = userEvent.setup();
    mount(<Accounts />);

    await user.click(
      await screen.findByRole("button", { name: /create with ai/i }),
    );
    const dialog = await screen.findByRole("dialog");
    await user.type(
      within(dialog).getByLabelText(/what should the ai fill in/i),
      "Cash, Meezan bank, sales and salaries",
    );
    await user.click(
      within(dialog).getByRole("button", { name: /draft with ai/i }),
    );

    expect(
      await within(dialog).findByText(/already used by cash/i),
    ).toBeTruthy();
    expect(
      within(dialog).getByRole("heading", { name: /review 3 accounts/i }),
    ).toBeTruthy();
    // Nothing is created by drafting.
    expect(post).toHaveBeenCalledTimes(1);

    const name = within(dialog).getByLabelText("Name for code 4000");
    await user.clear(name);
    await user.type(name, "Product sales");
    await user.click(
      within(dialog).getByRole("button", { name: "Remove 5100 Salaries" }),
    );
    await user.click(
      within(dialog).getByRole("button", {
        name: /confirm and create 2 accounts/i,
      }),
    );

    await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
    const [url, options] = post.mock.calls[1] as unknown as [
      string,
      { body: { accounts: { code: string; name: string }[] } },
    ];
    expect(url).toBe("/api/v1/businesses/{business_id}/accounts/batch");
    expect(options.body.accounts.map((a) => `${a.code} ${a.name}`)).toEqual([
      "1100 Meezan bank",
      "4000 Product sales",
    ]);
  });

  it("locks the definition of an account that is used, but not one that isn't", async () => {
    vi.spyOn(api, "GET").mockResolvedValue(
      ok({ items: [cash, rent], next_cursor: null }) as never,
    );
    const user = userEvent.setup();
    mount(<Accounts />);

    expect(await screen.findByText("In use")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Edit 1000 Cash" }));
    let dialog = await screen.findByRole("dialog");
    expect(
      (within(dialog).getByLabelText("Account name") as HTMLInputElement)
        .disabled,
    ).toBe(true);
    expect(
      (within(dialog).getByLabelText(/^active/i) as HTMLInputElement).disabled,
    ).toBe(false);
    await user.keyboard("{Escape}");

    await user.click(screen.getByRole("button", { name: "Edit 5200 Rent" }));
    dialog = await screen.findByRole("dialog");
    expect(
      (within(dialog).getByLabelText("Account name") as HTMLInputElement)
        .disabled,
    ).toBe(false);
  });
});

describe("Contacts", () => {
  it("starts with one relationship and fills the form from an AI draft", async () => {
    vi.spyOn(api, "GET").mockResolvedValue(
      ok({ items: [], next_cursor: null }) as never,
    );
    vi.spyOn(api, "POST").mockResolvedValue(
      ok({
        form: "contact",
        draft: {
          name: "Acme Cloud",
          email: "billing@acme.example",
          roles: ["supplier"],
        },
        notes: [],
      }) as never,
    );
    const user = userEvent.setup();
    mount(<People />);

    await user.click(
      await screen.findByRole("button", { name: /add contact/i }),
    );
    const dialog = await screen.findByRole("dialog");
    const customer = within(dialog).getByRole("checkbox", {
      name: /customer/i,
    }) as HTMLInputElement;
    const supplier = within(dialog).getByRole("checkbox", {
      name: /supplier/i,
    }) as HTMLInputElement;
    expect(customer.checked && !supplier.checked).toBe(true);

    await user.click(within(dialog).getByText(/fill in with ai/i));
    await user.type(
      within(dialog).getByLabelText(/what should the ai fill in/i),
      "Acme Cloud, we pay them for hosting",
    );
    await user.click(
      within(dialog).getByRole("button", { name: /draft with ai/i }),
    );

    await waitFor(() =>
      expect(
        (within(dialog).getByLabelText("Name") as HTMLInputElement).value,
      ).toBe("Acme Cloud"),
    );
    expect(customer.checked).toBe(false);
    expect(supplier.checked).toBe(true);
  });
});
