import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { api } from "../src/api/runtime";
import { LocaleProvider } from "../src/i18n";
import { BusinessChooser } from "../src/features/onboarding";

afterEach(() => vi.restoreAllMocks());

describe("Workspace chooser and onboarding sign-out", () => {
  it("shows signed-in account and Sign out button on workspace chooser and cancels create modal", async () => {
    const user = userEvent.setup();
    const onSignOut = vi.fn();

    vi.spyOn(api, "GET").mockImplementation(((url: string) => {
      if (url.endsWith("/businesses")) {
        return Promise.resolve({
          data: { items: [], next_cursor: null },
          response: new Response(null, { status: 200 }),
        });
      }
      return Promise.resolve({
        data: { require_plan_before_business: false, plans: [] },
        response: new Response(null, { status: 200 }),
      });
    }) as never);

    render(
      <LocaleProvider initialLocale="en">
        <QueryClientProvider
          client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
        >
          <BusinessChooser
            identity={{
              id: "11111111-1111-4111-8111-111111111111",
              email: "owner@carshop.pk",
              verified: true,
              mfa: true,
              session_id: "22222222-2222-4222-8222-222222222222",
            }}
            onChoose={() => {}}
            onSignOut={onSignOut}
          />
        </QueryClientProvider>
      </LocaleProvider>,
    );

    expect(screen.getByText("owner@carshop.pk")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Sign out/i }));
    expect(onSignOut).toHaveBeenCalledTimes(1);

    // Opening "Create a business" also provides a clean Cancel button
    await user.click(await screen.findByRole("button", { name: /Create a business/i }));
    expect(screen.getByRole("button", { name: "Cancel" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("also provides a Sign out button on the MFA setup screen", async () => {
    const user = userEvent.setup();
    const onSignOut = vi.fn();

    render(
      <LocaleProvider initialLocale="en">
        <QueryClientProvider
          client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
        >
          <BusinessChooser
            identity={{
              id: "11111111-1111-4111-8111-111111111111",
              email: "newuser@carshop.pk",
              verified: true,
              mfa: false,
              session_id: "22222222-2222-4222-8222-222222222222",
            }}
            onChoose={() => {}}
            onSignOut={onSignOut}
          />
        </QueryClientProvider>
      </LocaleProvider>,
    );

    expect(screen.getByText("newuser@carshop.pk")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Sign out/i }));
    expect(onSignOut).toHaveBeenCalledTimes(1);
  });
});
