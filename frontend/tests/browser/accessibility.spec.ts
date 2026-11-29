import { test, expect, type Page } from "@playwright/test";
import { createRequire } from "node:module";

// WCAG 2.1 A and AA checks with axe on the public pages and key workspace screens,
// in light and dark mode.
// axe is injected as a script, which the app's CSP would rightly block.
test.use({ bypassCSP: true });
const axePath = createRequire(import.meta.url).resolve("axe-core/axe.min.js");
const id = "00000000-0000-4000-8000-000000000001";
const business = {
  id,
  name: "Accessible Books",
  currency: "USD",
  basis: "accrual",
  version: 1,
  currency_precision: 2,
  timezone: "UTC",
  policy_version: 1,
  fiscal_month: 1,
  jurisdiction: "US",
  p2_insights_available: false,
  p2_micro_close_available: false,
  p2_prepaids_available: true,
  p2_projects_available: true,
  p2_reconciliation_available: false,
  p2_audit_available: false,
  p2_retention_available: false,
};
const plans = [
  {
    id: "starter",
    name: "Starter",
    tagline: "For lean teams.",
    price_display: "$200",
    monthly_equivalent: "$16.67/mo billed yearly",
    badge: "Save 2 months",
    features: ["General ledger"],
  },
];

async function mock(page: Page, signedIn: boolean) {
  await page.route("**/api/v1/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/v1/public/plans")
      return route.fulfill({ json: { plans } });
    if (path === "/api/v1/auth/me")
      return signedIn
        ? route.fulfill({
            json: { id, email: "a@example.invalid", mfa: true, verified: true },
          })
        : route.fulfill({
            status: 401,
            json: { error: { message: "Signed out" } },
          });
    if (path === "/api/v1/auth/csrf")
      return route.fulfill({ json: { csrf_token: "x" } });
    if (path === "/api/v1/auth/google/config")
      return route.fulfill({
        json: { enabled: false, client_id: null, local_mailbox: null },
      });
    if (path === "/api/v1/businesses")
      return route.fulfill({ json: { items: [business], next_cursor: null } });
    if (path === `/api/v1/businesses/${id}`)
      return route.fulfill({ json: business });
    if (path.endsWith("/membership"))
      return route.fulfill({
        json: {
          items: [
            {
              user_id: id,
              role: "owner",
              active: true,
              can_post: true,
              can_invite: true,
              version: 1,
            },
          ],
        },
      });
    if (
      path.endsWith("/accounts") ||
      path.endsWith("/parties") ||
      path.endsWith("/trade-documents")
    )
      return route.fulfill({ json: { items: [], next_cursor: null } });
    return route.fulfill({
      status: 503,
      json: { error: { message: "Unavailable" }, request_id: "a11y" },
    });
  });
}

async function violations(page: Page) {
  await page.addScriptTag({ path: axePath });
  return page.evaluate(async () => {
    const result = await (
      window as unknown as {
        axe: {
          run: (
            c: unknown,
            o: unknown,
          ) => Promise<{
            violations: { id: string; nodes: { target: string[] }[] }[];
          }>;
        };
      }
    ).axe.run(document, {
      runOnly: {
        type: "tag",
        values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"],
      },
    });
    return result.violations.map(
      (v) =>
        `${v.id}: ${v.nodes
          .map((n) => n.target.join(" "))
          .slice(0, 3)
          .join(", ")}`,
    );
  });
}

for (const theme of ["light", "dark"] as const) {
  test(`public pages meet WCAG AA (${theme})`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: theme });
    await mock(page, false);
    await page.goto("/");
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    expect(await violations(page)).toEqual([]);
    await page.goto("/sign-in");
    await expect(
      page.getByRole("button", { name: "Sign in", exact: true }),
    ).toBeVisible();
    expect(await violations(page)).toEqual([]);
  });

  test(`workspace screens meet WCAG AA (${theme})`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: theme });
    await mock(page, true);
    await page.goto("/");
    await page.getByRole("button", { name: /Accessible Books/ }).click();
    await expect(
      page.getByRole("heading", { name: "Financial overview" }),
    ).toBeVisible();
    expect(await violations(page)).toEqual([]);
    for (const route of ["/supplier-payments", "/settings"]) {
      await page.evaluate((r) => {
        window.history.pushState({}, "", r);
        window.dispatchEvent(new PopStateEvent("popstate"));
      }, route);
      await page.waitForTimeout(800);
      expect(await violations(page), route).toEqual([]);
    }
  });
}
