import { GoogleSignIn } from "./google-signin";
import { RetentionControls } from "./retention";
import { AuditShares } from "./audit-access";
import { BillingSettings } from "./billing";
import { QuickBooksImport } from "./quickbooks-import";
import { RolePermissions } from "./role-permissions";
import {
  FullWorkspaceExportCard,
  FxRatesSettingsCard,
  RegionalDemoSeedCard,
} from "./settings-extensions";
import { WhatsAppTwoWayPanel } from "./whatsapp-workspace";
import { lazy, Suspense, useEffect, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api, keys, queryClient, result, clearSession } from "../api/runtime";
import { formatTimezoneWithOffset } from "../components/timezone-select";
import {
  Badge,
  Button,
  ConfirmDialog,
  ErrorNotice,
  Field,
  Loading,
  PageHeading,
  SectionTabs,
  Table,
  humanize,
} from "../components/ui";
import { useBusiness, useAccess } from "./context";
import { useT } from "../i18n";
import type { components } from "../api/generated/schema";

const HumanApprovedSupplierPayments = lazy(() =>
  import("./p3-automation").then((m) => ({
    default: m.HumanApprovedSupplierPayments,
  })),
);
const MultichannelReminders = lazy(() =>
  import("./p3-automation").then((m) => ({
    default: m.MultichannelReminders,
  })),
);
const SupplierPortalConnectors = lazy(() =>
  import("./p3-automation").then((m) => ({
    default: m.SupplierPortalConnectors,
  })),
);
export function Settings({ initialSection }: { initialSection?: string } = {}) {
  const b = useBusiness();
  const access = useAccess();
  const { tx } = useT();
  const role = access?.role ?? "";
  const isOwner = role === "owner";
  const canManageTeam = role === "owner" || role === "accountant";
  const path = { business_id: b.id };
  const [supplierView, setSupplierView] = useState<"portals" | "payments">(() =>
    initialSection === "payments" ? "payments" : "portals",
  );
  const [section, setSection] = useState(() => {
    if (initialSection === "portals" || initialSection === "payments") {
      return "suppliers";
    }
    if (initialSection) return initialSection;
    if (typeof window !== "undefined") {
      const params = new URLSearchParams(window.location.search);
      if (
        window.location.pathname.endsWith("/billing") ||
        params.has("billing")
      ) {
        return "billing";
      }
      if (params.has("quickbooks")) {
        return "integrations";
      }
    }
    return "business";
  });
  useEffect(() => {
    if (initialSection === "portals" || initialSection === "payments") {
      setSection("suppliers");
      setSupplierView(initialSection);
    } else if (initialSection) {
      setSection(initialSection);
    }
  }, [initialSection]);
  const members = useQuery({
    queryKey: [...keys.business(b.id), "members"],
    enabled: section === "team",
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/memberships", {
          signal,
          params: { path },
        }),
      ),
  });
  const togglePosting = useMutation({
    mutationFn: (m: {
      user_id: string;
      role: string;
      active: boolean;
      can_post: boolean;
      can_invite: boolean;
      version: number;
    }) =>
      result(
        api.PATCH("/api/v1/businesses/{business_id}/memberships/{user_id}", {
          params: { path: { ...path, user_id: m.user_id } },
          body: {
            role: m.role as components["schemas"]["MembershipUpdate"]["role"],
            active: m.active,
            can_post: !m.can_post,
            can_invite: m.can_invite,
            expected_version: m.version,
          },
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: keys.business(b.id) });
    },
  });
  const invite = useMutation({
    mutationFn: (form: HTMLFormElement) => {
      const v = new FormData(form);
      return result(
        api.POST("/api/v1/businesses/{business_id}/invitations", {
          params: { path },
          body: {
            email: String(v.get("email")),
            role: v.get(
              "role",
            ) as components["schemas"]["InviteCreate"]["role"],
          },
        }),
      );
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(b.id), "members"],
      });
    },
  });
  const privacy = useMutation({
    mutationFn: (form: HTMLFormElement) => {
      const v = new FormData(form);
      return result(
        api.POST("/api/v1/businesses/{business_id}/privacy-requests", {
          params: { path },
          body: {
            kind: v.get("kind") === "deletion" ? "deletion" : "export",
            reason: String(v.get("reason")),
          },
        }),
      );
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(b.id), "privacy"],
      });
    },
  });
  const requests = useQuery({
    queryKey: [...keys.business(b.id), "privacy"],
    enabled: section === "privacy",
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/privacy-requests", {
          signal,
          params: { path },
        }),
      ),
  });
  const downloadPrivacy = useMutation({
    mutationFn: async (requestId?: string) => {
      const blob = await result(
        api.GET("/api/v1/businesses/{business_id}/privacy-export", {
          params: { path, query: { request_id: requestId } },
          parseAs: "blob",
        }),
      );
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "ledgerpilot-personal-data.json";
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    },
  });
  const [confirmSignOut, setConfirmSignOut] = useState(false);
  const logoutAll = useMutation({
    mutationFn: () => result(api.POST("/api/v1/auth/logout-all")),
    onSuccess: () => {
      clearSession();
      queryClient.setQueryData(keys.session, null);
    },
  });
  const [googleLinked, setGoogleLinked] = useState(false);
  const session = useQuery({
    queryKey: keys.session,
    queryFn: () => result(api.GET("/api/v1/auth/me")),
  });
  const isGoogleLinked = Boolean(
    googleLinked ||
    (session.data as { google_linked?: boolean } | undefined)?.google_linked,
  );
  return (
    <>
      <PageHeading
        eyebrow="WORKSPACE SETTINGS"
        title="Workspace settings"
        description="Manage your accounting context, team access and privacy requests."
      />
      <div data-help-id="settings-tabs">
        <SectionTabs
          id="settings"
          label="Settings sections"
          value={section}
          onChange={setSection}
          items={[
            ["business", "Business"],
            ["team", "Team"],
            ["permissions", "Permissions"],
            ["billing", "Billing"],
            ["integrations", "Integrations"],
            ["whatsapp", "WhatsApp"],
            ["slack", "Slack"],
            ["reminders", "Reminders"],
            ["suppliers", "Suppliers"],
            ["security", "Security"],
            ["privacy", "Privacy"],
          ]}
        />
      </div>
      <section
        className="panel settings-section"
        id="settings-panel"
        role="tabpanel"
        aria-labelledby={`settings-${section}`}
        tabIndex={0}
      >
        {section === "business" && (
          <>
            <h2>{b.name}</h2>
            <p className="muted">
              {tx(
                "Changes to accounting policy require an effective date and authorized review.",
              )}
            </p>
            <dl className="review-summary">
              <dt>{tx("Base currency")}</dt>
              <dd>{b.currency}</dd>
              <dt>{tx("Accounting basis")}</dt>
              <dd>{tx(humanize(b.basis))}</dd>
              <dt>{tx("Timezone")}</dt>
              <dd>{formatTimezoneWithOffset(b.timezone)}</dd>
              <dt>{tx("Jurisdiction")}</dt>
              <dd>{b.jurisdiction}</dd>
              <dt>{tx("Fiscal year starts")}</dt>
              <dd>
                {new Date(
                  Date.UTC(2026, Math.max(0, (b.fiscal_month || 1) - 1), 1),
                ).toLocaleString("en-US", { month: "long", timeZone: "UTC" })}
              </dd>
            </dl>
            <FullWorkspaceExportCard />
            <FxRatesSettingsCard />
            <RegionalDemoSeedCard />
          </>
        )}
        {section === "team" && (
          <>
            <h2>{tx("The right people. The right access.")}</h2>
            {/* All active members can view the team directory */}
            <ErrorNotice error={invite.error || togglePosting.error} />
            {members.isError && !members.data && (
              <div className="info-callout">
                <p>
                  <strong>Team directory unavailable.</strong> Contact your
                  workspace owner if you believe this is an error.
                </p>
              </div>
            )}
            {members.data && (
              <Table
                caption="Business members"
                rows={members.data.items}
                rowKey={(m) => m.user_id}
                columns={[
                  {
                    label: "Member",
                    render: (m) =>
                      m.email ? (
                        <span className="member-email">{m.email}</span>
                      ) : (
                        <span className="member-id muted">
                          Workspace member
                        </span>
                      ),
                  },
                  { label: "Role", render: (m) => <Badge>{m.role}</Badge> },
                  {
                    label: "Can post",
                    render: (m) => (
                      <span
                        style={{
                          display: "inline-flex",
                          alignItems: "center",
                          gap: "8px",
                        }}
                      >
                        <span>{m.can_post ? "Yes" : "No"}</span>
                        {isOwner && m.active && m.role !== "accountant" && (
                          <Button
                            type="button"
                            variant="ghost"
                            busy={togglePosting.isPending}
                            onClick={() => togglePosting.mutate(m)}
                          >
                            {m.can_post ? "Revoke" : "Enable posting"}
                          </Button>
                        )}
                      </span>
                    ),
                  },
                  {
                    label: "Status",
                    render: (m) => (m.active ? "Active" : "Inactive"),
                  },
                ]}
              />
            )}
            {/* Invite form — owners and accountants with can_invite only */}
            {isOwner || (canManageTeam && access?.can_invite) ? (
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  invite.mutate(e.currentTarget);
                }}
              >
                <h3>{tx("Invite a teammate")}</h3>
                <div className="form-grid">
                  <Field label="Email">
                    <input name="email" type="email" required />
                  </Field>
                  <Field label="Role">
                    <select name="role">
                      {[
                        "accountant",
                        "bookkeeper",
                        "reviewer",
                        "auditor",
                        ...(isOwner ? ["owner"] : []),
                      ].map((r) => (
                        <option key={r} value={r}>
                          {humanize(r)}
                        </option>
                      ))}
                    </select>
                  </Field>
                </div>
                <Button permission="invite" busy={invite.isPending}>
                  Send invitation
                </Button>
                {invite.isSuccess && (
                  <p role="status" className="success-text">
                    Invitation sent. The link is valid for 48 hours.
                  </p>
                )}
              </form>
            ) : (
              <div className="info-callout">
                <p>
                  <strong>Invitations are managed by workspace owners.</strong>{" "}
                  Contact your owner to add or remove team members.
                </p>
              </div>
            )}
          </>
        )}
        {section === "billing" && <BillingSettings />}
        {section === "permissions" && <RolePermissions />}
        {section === "integrations" && <QuickBooksImport />}
        {section === "whatsapp" && (
          <>
            <WhatsAppTwoWayPanel />
            <Suspense fallback={<Loading />}>
              <MultichannelReminders
                channelFilter="whatsapp"
                showConnections
                showReminderDispatch={false}
              />
            </Suspense>
          </>
        )}
        {section === "slack" && (
          <Suspense fallback={<Loading />}>
            <MultichannelReminders
              channelFilter="slack"
              showConnections
              showReminderDispatch={false}
            />
          </Suspense>
        )}
        {section === "reminders" && (
          <Suspense fallback={<Loading />}>
            <MultichannelReminders
              channelFilter="all"
              showConnections={false}
              showReminderDispatch
            />
          </Suspense>
        )}
        {section === "suppliers" && (
          <div className="stack">
            <SectionTabs
              id="settings-suppliers"
              label="Supplier sections"
              value={supplierView}
              onChange={(v) =>
                setSupplierView(v === "payments" ? "payments" : "portals")
              }
              items={[
                ["portals", "Supplier Portals"],
                ["payments", "Supplier Payments"],
              ]}
            />
            <div
              id="settings-suppliers-panel"
              role="tabpanel"
              aria-labelledby={`settings-suppliers-${supplierView}`}
              className="tab-panel"
            >
              <Suspense fallback={<Loading />}>
                {supplierView === "portals" ? (
                  <SupplierPortalConnectors />
                ) : (
                  <HumanApprovedSupplierPayments />
                )}
              </Suspense>
            </div>
          </div>
        )}
        {section === "security" && (
          <>
            <h2>{tx("Keep your workspace protected.")}</h2>
            <h3>{tx("Google account sign-in")}</h3>
            {isGoogleLinked ? (
              <div className="info-callout" role="status">
                <p>
                  <strong>Google account linked.</strong>{" "}
                  {session.data?.email ? `(${session.data.email}) ` : ""}
                  You can use Google with your LedgerPilot authenticator.
                </p>
              </div>
            ) : (
              <GoogleSignIn
                mode="link"
                onLinked={() => {
                  setGoogleLinked(true);
                  void queryClient.invalidateQueries({
                    queryKey: keys.session,
                  });
                }}
              />
            )}

            <p className="muted">
              {tx("Signing out everywhere revokes all your active sessions.")}
            </p>
            <ErrorNotice error={logoutAll.error} />
            <Button
              variant="danger"
              busy={logoutAll.isPending}
              onClick={() => setConfirmSignOut(true)}
            >
              Sign out everywhere
            </Button>
            <ConfirmDialog
              open={confirmSignOut}
              title="Sign out everywhere?"
              description="Every session ends, including this one, and you will need to sign in again."
              confirmLabel="Sign out everywhere"
              variant="danger"
              busy={logoutAll.isPending}
              onConfirm={() => logoutAll.mutate()}
              onCancel={() => setConfirmSignOut(false)}
            />
          </>
        )}
        {section === "privacy" && (
          <>
            <RetentionControls />
            <AuditShares />
            <h2>{tx("Your data, with a clear process.")}</h2>
            <p className="muted">
              Requests are reviewed independently. Accounting retention and
              legal holds may apply; submitting a request does not erase
              financial records.
            </p>
            <ErrorNotice
              error={privacy.error || requests.error || downloadPrivacy.error}
            />
            <Button
              variant="secondary"
              busy={downloadPrivacy.isPending}
              onClick={() => downloadPrivacy.mutate(undefined)}
            >
              Download my account data
            </Button>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                privacy.mutate(e.currentTarget);
              }}
            >
              <Field label="Request type">
                <select name="kind">
                  <option value="export">Export my data</option>
                  <option value="deletion">Request deletion review</option>
                </select>
              </Field>
              <Field label="Reason">
                <textarea name="reason" required maxLength={1000} />
              </Field>
              <Button busy={privacy.isPending}>Submit request</Button>
              {privacy.isSuccess && (
                <p role="status">Your request has been recorded for review.</p>
              )}
            </form>
            {requests.data && (
              <Table
                caption="Your privacy requests"
                rows={requests.data.items}
                rowKey={(r) => r.id}
                columns={[
                  { label: "Request", render: (r) => humanize(r.kind) },
                  { label: "Status", render: (r) => <Badge>{r.status}</Badge> },
                  { label: "Reason", render: (r) => r.reason },
                  {
                    label: "Export",
                    render: (r) =>
                      r.kind === "export" && r.status === "export_ready" ? (
                        <Button
                          variant="secondary"
                          disabled={downloadPrivacy.isPending}
                          onClick={() => downloadPrivacy.mutate(r.id)}
                        >
                          Download approved export
                        </Button>
                      ) : (
                        "—"
                      ),
                  },
                ]}
              />
            )}
          </>
        )}
      </section>
    </>
  );
}
