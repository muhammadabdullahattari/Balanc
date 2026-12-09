import { BeneficiaryReview } from "./beneficiary-review";
import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Lock, Pencil, Plus, Sparkles, Trash2 } from "lucide-react";
import { AiDraftPanel } from "../components/ai-draft";
import { api, keys, queryClient, result } from "../api/runtime";
import {
  Badge,
  Button,
  Empty,
  ErrorNotice,
  Field,
  Loading,
  Modal,
  money,
  NextPage,
  PageHeading,
  Table,
  humanize,
} from "../components/ui";
import { useBusiness, today } from "./context";
import type { components } from "../api/generated/schema";

type AccountKind = components["schemas"]["AccountCreate"]["kind"];

const accountControls: Record<AccountKind, readonly string[]> = {
  asset: ["ar", "loan_receivable", "tax", "clearing"],
  liability: ["ap", "loan_payable", "tax"],
  equity: [],
  income: [],
  expense: [],
};
const controlLabels: Record<string, string> = {
  ar: "Accounts receivable",
  ap: "Accounts payable",
  loan_receivable: "Loans receivable",
  loan_payable: "Loans payable",
  tax: "Tax",
  clearing: "Clearing",
};

type Account = components["schemas"]["AccountRead"];
type AccountDraft = {
  key: string;
  code: string;
  name: string;
  kind: AccountKind;
  control: string;
};
type ControlValue = components["schemas"]["AccountCreate"]["control"];

function ClassificationFields({
  kind,
  control,
  disabled,
  onKind,
  onControl,
}: {
  kind: AccountKind;
  control: string;
  disabled?: boolean;
  onKind: (kind: AccountKind) => void;
  onControl: (control: string) => void;
}) {
  return (
    <>
      <Field label="Classification">
        <select
          name="kind"
          value={kind}
          disabled={disabled}
          onChange={(event) => {
            const next = event.currentTarget.value as AccountKind;
            onKind(next);
            if (!accountControls[next].includes(control)) onControl("");
          }}
        >
          {(Object.keys(accountControls) as AccountKind[]).map((value) => (
            <option key={value} value={value}>
              {value[0].toUpperCase() + value.slice(1)}
            </option>
          ))}
        </select>
      </Field>
      <Field
        label="Control account purpose"
        hint={
          accountControls[kind].length
            ? "Choose a purpose only if this account tracks a specific balance."
            : "This classification uses an ordinary account."
        }
      >
        <select
          name="control"
          value={control}
          disabled={disabled || !accountControls[kind].length}
          onChange={(event) => onControl(event.currentTarget.value)}
        >
          <option value="">Ordinary account</option>
          {accountControls[kind].map((value) => (
            <option key={value} value={value}>
              {controlLabels[value]}
            </option>
          ))}
        </select>
      </Field>
    </>
  );
}

function DraftedAccounts({
  drafts,
  setDrafts,
}: {
  drafts: AccountDraft[];
  setDrafts: (change: (rows: AccountDraft[]) => AccountDraft[]) => void;
}) {
  const change = (key: string, values: Partial<AccountDraft>) =>
    setDrafts((rows) =>
      rows.map((row) => (row.key === key ? { ...row, ...values } : row)),
    );
  const repeated = repeatedCodes(drafts);
  return (
    <div
      className="table-scroll"
      tabIndex={0}
      role="region"
      aria-label="Drafted accounts"
    >
      <table className="draft-table">
        <caption className="sr-only">Drafted accounts</caption>
        <thead>
          <tr>
            <th scope="col">Code</th>
            <th scope="col">Name</th>
            <th scope="col">Type</th>
            <th scope="col">Purpose</th>
            <th scope="col">
              <span className="sr-only">Remove</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {drafts.map((d) => (
            <tr key={d.key}>
              <td>
                <input
                  aria-label={`Code for ${d.name || "drafted account"}`}
                  aria-invalid={repeated.has(d.code.trim().toLowerCase())}
                  value={d.code}
                  maxLength={30}
                  onChange={(e) => change(d.key, { code: e.target.value })}
                />
              </td>
              <td>
                <input
                  aria-label={`Name for code ${d.code || "drafted account"}`}
                  value={d.name}
                  maxLength={120}
                  onChange={(e) => change(d.key, { name: e.target.value })}
                />
              </td>
              <td>
                <select
                  aria-label={`Type for ${d.name || "drafted account"}`}
                  value={d.kind}
                  onChange={(e) => {
                    const next = e.target.value as AccountKind;
                    change(d.key, {
                      kind: next,
                      control: accountControls[next].includes(d.control)
                        ? d.control
                        : "",
                    });
                  }}
                >
                  {(Object.keys(accountControls) as AccountKind[]).map(
                    (value) => (
                      <option key={value} value={value}>
                        {humanize(value)}
                      </option>
                    ),
                  )}
                </select>
              </td>
              <td>
                <select
                  aria-label={`Purpose for ${d.name || "drafted account"}`}
                  value={d.control}
                  disabled={!accountControls[d.kind].length}
                  onChange={(e) => change(d.key, { control: e.target.value })}
                >
                  <option value="">Ordinary</option>
                  {accountControls[d.kind].map((value) => (
                    <option key={value} value={value}>
                      {controlLabels[value]}
                    </option>
                  ))}
                </select>
              </td>
              <td>
                <button
                  type="button"
                  className="icon-button"
                  aria-label={`Remove ${d.code} ${d.name}`}
                  onClick={() =>
                    setDrafts((rows) => rows.filter((row) => row.key !== d.key))
                  }
                >
                  <Trash2 size={16} />
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function repeatedCodes(drafts: AccountDraft[]) {
  const codes = drafts.map((d) => d.code.trim().toLowerCase());
  return new Set(codes.filter((code, i) => code && codes.indexOf(code) !== i));
}

export function Accounts() {
  const b = useBusiness();
  const [cursor, setCursor] = useState<string | undefined>();
  const [open, setOpen] = useState(false);
  const [kind, setKind] = useState<AccountKind>("asset");
  const [control, setControl] = useState("");
  const [editing, setEditing] = useState<Account>();
  const [aiOpen, setAiOpen] = useState(false);
  const [drafts, setDrafts] = useState<AccountDraft[]>([]);
  const accounts = useQuery({
    queryKey: [...keys.business(b.id), "accounts", cursor],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/accounts", {
          signal,
          params: { path: { business_id: b.id }, query: { limit: 50, cursor } },
        }),
      ),
  });
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: keys.business(b.id) });
  };
  const create = useMutation({
    mutationFn: (form: HTMLFormElement) => {
      const v = new FormData(form);
      return result(
        api.POST("/api/v1/businesses/{business_id}/accounts", {
          params: { path: { business_id: b.id } },
          body: {
            name: String(v.get("name")),
            code: String(v.get("code")),
            kind,
            control: (control || null) as ControlValue,
          },
        }),
      );
    },
    onSuccess: () => {
      setOpen(false);
      refresh();
    },
  });
  const createMany = useMutation({
    mutationFn: () =>
      result(
        api.POST("/api/v1/businesses/{business_id}/accounts/batch", {
          params: { path: { business_id: b.id } },
          body: {
            accounts: drafts.map((d) => ({
              code: d.code.trim(),
              name: d.name.trim(),
              kind: d.kind,
              control: (d.control || null) as ControlValue,
            })),
          },
        }),
      ),
    onSuccess: () => {
      setDrafts([]);
      setAiOpen(false);
      refresh();
    },
  });
  const update = useMutation({
    mutationFn: ({
      account,
      form,
    }: {
      account: Account;
      form: HTMLFormElement;
    }) => {
      const v = new FormData(form);
      const active = v.get("active") === "on";
      return result(
        api.PATCH("/api/v1/businesses/{business_id}/accounts/{account_id}", {
          params: { path: { business_id: b.id, account_id: account.id } },
          body: account.in_use
            ? { active, expected_version: account.version }
            : {
                active,
                code: String(v.get("code")),
                name: String(v.get("name")),
                kind,
                control: (control || null) as ControlValue,
                expected_version: account.version,
              },
        }),
      );
    },
    onSuccess: () => {
      setEditing(undefined);
      refresh();
    },
  });
  const repeated = repeatedCodes(drafts);
  const draftsValid =
    drafts.length > 0 &&
    repeated.size === 0 &&
    drafts.every(
      (d) => /^[A-Za-z0-9_.-]{1,30}$/.test(d.code.trim()) && d.name.trim(),
    );
  const plural = (n: number) => `${n} ${n === 1 ? "account" : "accounts"}`;
  return (
    <>
      <PageHeading
        title="Chart of accounts"
        eyebrow="CHART OF ACCOUNTS"
        description="Give your books a structure that makes sense for your business."
        actions={
          <>
            <Button
              variant="secondary"
              data-help-id="accounts-ai-btn"
              onClick={() => {
                createMany.reset();
                setAiOpen(true);
              }}
            >
              <Sparkles size={16} />
              Create with AI
            </Button>
            <Button
              data-help-id="accounts-new-btn"
              onClick={() => {
                create.reset();
                setKind("asset");
                setControl("");
                setOpen(true);
              }}
            >
              <Plus size={16} />
              New account
            </Button>
          </>
        }
      />
      <ErrorNotice
        error={accounts.error}
        retry={() => {
          void accounts.refetch();
        }}
      />
      <section className="panel" data-help-id="accounts-table">
        {accounts.isPending ? (
          <Loading />
        ) : accounts.data?.items.length ? (
          <>
            <Table
              caption="Chart of accounts"
              rows={accounts.data.items}
              rowKey={(a) => a.id}
              columns={[
                {
                  label: "Code",
                  render: (a) => <span className="mono">{a.code}</span>,
                },
                { label: "Account", render: (a) => <strong>{a.name}</strong> },
                { label: "Type", render: (a) => <Badge>{a.kind}</Badge> },
                {
                  label: "Control",
                  render: (a) =>
                    a.control
                      ? controlLabels[a.control] || humanize(a.control)
                      : "—",
                },
                {
                  label: "Status",
                  render: (a) => (
                    <div className="badges">
                      <Badge tone={a.active ? "good" : "neutral"}>
                        {a.active ? "Active" : "Inactive"}
                      </Badge>
                      {a.in_use && (
                        <span
                          className="in-use"
                          title="Used in your books, so only active or inactive can change"
                        >
                          <Lock size={12} aria-hidden="true" />
                          In use
                        </span>
                      )}
                    </div>
                  ),
                },
                {
                  label: "Actions",
                  render: (a) => (
                    <Button
                      variant="ghost"
                      aria-label={`Edit ${a.code} ${a.name}`}
                      onClick={() => {
                        update.reset();
                        setKind(a.kind as AccountKind);
                        setControl(a.control || "");
                        setEditing(a);
                      }}
                    >
                      <Pencil size={14} />
                      Edit
                    </Button>
                  ),
                },
              ]}
            />
            <NextPage
              cursor={accounts.data.next_cursor}
              onNext={() => setCursor(accounts.data?.next_cursor || undefined)}
              onReset={() => setCursor(undefined)}
            />
          </>
        ) : (
          <Empty title="No accounts yet">
            Add your bank, income, expense and control accounts, or let the AI
            create them from a list or a screenshot.
          </Empty>
        )}
      </section>
      <Modal
        open={open}
        onClose={() => setOpen(false)}
        title="New account"
        description="You can correct an account until it is used in your books. After that, only its active status can change."
      >
        <form
          onSubmit={(e) => {
            e.preventDefault();
            create.mutate(e.currentTarget);
          }}
        >
          <ErrorNotice error={create.error} />
          <div className="form-grid">
            <Field label="Account code">
              <input
                name="code"
                required
                maxLength={30}
                pattern="[A-Za-z0-9_.\-]+"
              />
            </Field>
            <Field label="Account name">
              <input name="name" required maxLength={120} />
            </Field>
          </div>
          <ClassificationFields
            kind={kind}
            control={control}
            onKind={(next) => {
              setKind(next);
              create.reset();
            }}
            onControl={(next) => {
              setControl(next);
              create.reset();
            }}
          />
          <Button busy={create.isPending}>Create account</Button>
        </form>
      </Modal>
      <Modal
        open={!!editing}
        onClose={() => setEditing(undefined)}
        title={
          editing ? `Edit ${editing.code} ${editing.name}` : "Edit account"
        }
        description={
          editing?.in_use
            ? "This account is used in your books, so its code, name and type are locked. You can still make it inactive."
            : "This account isn't used yet, so you can still change anything."
        }
      >
        {editing && (
          <form
            key={editing.id}
            onSubmit={(e) => {
              e.preventDefault();
              update.mutate({ account: editing, form: e.currentTarget });
            }}
          >
            <ErrorNotice error={update.error} />
            <div className="form-grid">
              <Field label="Account code">
                <input
                  name="code"
                  required
                  maxLength={30}
                  pattern="[A-Za-z0-9_.\-]+"
                  defaultValue={editing.code}
                  disabled={editing.in_use}
                />
              </Field>
              <Field label="Account name">
                <input
                  name="name"
                  required
                  maxLength={120}
                  defaultValue={editing.name}
                  disabled={editing.in_use}
                />
              </Field>
            </div>
            <ClassificationFields
              kind={kind}
              control={control}
              disabled={editing.in_use}
              onKind={setKind}
              onControl={setControl}
            />
            <label className="check">
              <input
                type="checkbox"
                name="active"
                defaultChecked={editing.active}
              />
              Active (inactive accounts can't be chosen for new entries)
            </label>
            <Button busy={update.isPending}>Save changes</Button>
          </form>
        )}
      </Modal>
      <Modal
        open={aiOpen}
        onClose={() => {
          if (!createMany.isPending) setAiOpen(false);
        }}
        title="Create accounts with AI"
        description="List the accounts you want, or add a screenshot of a chart of accounts. Check the draft, then create them all at once."
      >
        <AiDraftPanel
          businessId={b.id}
          form="accounts"
          open
          placeholder="e.g. Cash, Meezan bank account, sales, rent, salaries and sales tax payable"
          onDraft={(draft) => {
            createMany.reset();
            const rows = Array.isArray(draft.accounts)
              ? (draft.accounts as Record<string, unknown>[])
              : [];
            setDrafts(
              rows.map((row) => {
                const kind = String(row.kind);
                return {
                  key: crypto.randomUUID(),
                  code: String(row.code ?? ""),
                  name: String(row.name ?? ""),
                  kind: (kind in accountControls
                    ? kind
                    : "expense") as AccountKind,
                  control: String(row.control ?? ""),
                };
              }),
            );
          }}
        />
        {drafts.length > 0 && (
          <section className="ai-review" aria-labelledby="account-drafts-title">
            <h3 id="account-drafts-title">Review {plural(drafts.length)}</h3>
            <p className="muted">
              Change anything that isn&apos;t right, or remove rows you
              don&apos;t want. Nothing is created until you confirm.
            </p>
            <ErrorNotice error={createMany.error} />
            <DraftedAccounts drafts={drafts} setDrafts={setDrafts} />
            {repeated.size > 0 && (
              <p className="form-problem" role="alert">
                Each account needs its own code.
              </p>
            )}
            <div className="actions">
              <Button
                variant="secondary"
                disabled={createMany.isPending}
                onClick={() => setDrafts([])}
              >
                Reject draft
              </Button>
              <Button
                busy={createMany.isPending}
                disabled={!draftsValid}
                onClick={() => createMany.mutate()}
              >
                Confirm and create {plural(drafts.length)}
              </Button>
            </div>
          </section>
        )}
      </Modal>
    </>
  );
}

type Role = components["schemas"]["PartyCreate"]["roles"][number];
type ContactDraft = { name: string; email: string; roles: Role[] };
const emptyContact: ContactDraft = { name: "", email: "", roles: ["customer"] };
const relationships: { role: Role; hint: string }[] = [
  { role: "customer", hint: "Buys from you" },
  { role: "supplier", hint: "You buy from them" },
  { role: "lender", hint: "Lends you money" },
  { role: "borrower", hint: "Borrows from you" },
];

export function People() {
  const b = useBusiness();
  const [cursor, setCursor] = useState<string | undefined>();
  const [party, setParty] = useState<components["schemas"]["PartyRead"]>();
  const [role, setRole] = useState<
    "customer" | "supplier" | "lender" | "borrower"
  >("customer");
  const [statementCursor, setStatementCursor] = useState<string>();
  const statement = useQuery({
    queryKey: [
      ...keys.business(b.id),
      "party-statement",
      party?.id,
      role,
      statementCursor,
    ],
    enabled: !!party,
    queryFn: ({ signal }) =>
      result(
        api.GET(
          "/api/v1/businesses/{business_id}/parties/{party_id}/statement",
          {
            signal,
            params: {
              path: { business_id: b.id, party_id: party!.id },
              query: {
                role,
                as_of: today(b.timezone),
                cursor: statementCursor,
                limit: 50,
              },
            },
          },
        ),
      ),
  });
  const [open, setOpen] = useState(false);
  const people = useQuery({
    queryKey: [...keys.business(b.id), "parties", cursor],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/parties", {
          signal,
          params: { path: { business_id: b.id }, query: { limit: 50, cursor } },
        }),
      ),
  });
  const [contact, setContact] = useState<ContactDraft>(emptyContact);
  const create = useMutation({
    mutationFn: () =>
      result(
        api.POST("/api/v1/businesses/{business_id}/parties", {
          params: { path: { business_id: b.id } },
          body: {
            name: contact.name.trim(),
            email: contact.email.trim() || null,
            roles: contact.roles,
          },
        }),
      ),
    onSuccess: () => {
      setOpen(false);
      void queryClient.invalidateQueries({ queryKey: keys.business(b.id) });
    },
  });
  return (
    <>
      <PageHeading
        eyebrow="PEOPLE & BUSINESSES"
        title="Contacts"
        description="Keep your customers, suppliers, lenders and borrowers in one place."
        actions={
          <Button
            data-help-id="contacts-add-btn"
            onClick={() => {
              create.reset();
              setContact(emptyContact);
              setOpen(true);
            }}
          >
            <Plus size={16} />
            Add contact
          </Button>
        }
      />
      <ErrorNotice error={people.error} />
      <section className="panel" data-help-id="contacts-table">
        {people.isPending ? (
          <Loading />
        ) : people.data?.items.length ? (
          <>
            <Table
              caption="Business contacts"
              rows={people.data.items}
              rowKey={(p) => p.id}
              columns={[
                {
                  label: "Name",
                  render: (p) => (
                    <Button
                      variant="ghost"
                      onClick={() => {
                        setParty(p);
                        setRole(
                          (p.roles.find((r) =>
                            [
                              "customer",
                              "supplier",
                              "lender",
                              "borrower",
                            ].includes(r),
                          ) || "customer") as typeof role,
                        );
                        setStatementCursor(undefined);
                      }}
                    >
                      {p.name}
                    </Button>
                  ),
                },
                { label: "Email", render: (p) => p.email || "—" },
                {
                  label: "Relationship",
                  render: (p) => (
                    <div className="badges">
                      {p.roles.map((r) => (
                        <Badge key={r}>{r}</Badge>
                      ))}
                    </div>
                  ),
                },
                {
                  label: "Status",
                  render: (p) => (p.active ? "Active" : "Inactive"),
                },
              ]}
            />
            <NextPage
              cursor={people.data.next_cursor}
              onNext={() => setCursor(people.data?.next_cursor || undefined)}
              onReset={() => setCursor(undefined)}
            />
          </>
        ) : (
          <Empty title="No contacts yet">
            Add a customer or supplier before creating an invoice or bill.
          </Empty>
        )}
      </section>
      <Modal
        open={open}
        onClose={() => setOpen(false)}
        title="Add a contact"
        description="Name the business or person, and how they relate to yours."
      >
        <AiDraftPanel
          businessId={b.id}
          form="contact"
          placeholder="e.g. Acme Cloud Infrastructure, billing@acme.example, we pay them for hosting"
          onDraft={(draft) => {
            create.reset();
            const roles = (
              Array.isArray(draft.roles) ? draft.roles : []
            ).filter((r): r is Role => relationships.some((x) => x.role === r));
            setContact({
              name: String(draft.name ?? ""),
              email: String(draft.email ?? ""),
              roles: roles.length ? roles : ["customer"],
            });
          }}
        />
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (contact.roles.length) create.mutate();
          }}
        >
          <ErrorNotice error={create.error} />
          <Field label="Name">
            <input
              name="name"
              required
              maxLength={160}
              value={contact.name}
              onChange={(e) => setContact({ ...contact, name: e.target.value })}
            />
          </Field>
          <Field label="Email (optional)">
            <input
              name="email"
              type="email"
              value={contact.email}
              onChange={(e) =>
                setContact({ ...contact, email: e.target.value })
              }
            />
          </Field>
          <fieldset className="relationship-picker">
            <legend>Relationship</legend>
            <p className="muted" id="relationship-help">
              Usually just one. Pick more only when it&apos;s true, for example
              a business you both sell to and buy from is a customer and a
              supplier.
            </p>
            <div className="chip-options">
              {relationships.map(({ role: r, hint }) => {
                const chosen = contact.roles.includes(r);
                return (
                  <label
                    className={`chip-option${chosen ? " chosen" : ""}`}
                    key={r}
                  >
                    <input
                      type="checkbox"
                      name="roles"
                      value={r}
                      checked={chosen}
                      aria-describedby="relationship-help"
                      onChange={() =>
                        setContact({
                          ...contact,
                          roles: chosen
                            ? contact.roles.filter((x) => x !== r)
                            : [...contact.roles, r],
                        })
                      }
                    />
                    <span>
                      <strong>{humanize(r)}</strong>
                      <small>{hint}</small>
                    </span>
                  </label>
                );
              })}
            </div>
            {!contact.roles.length && (
              <p className="form-problem" role="alert">
                Choose at least one relationship.
              </p>
            )}
          </fieldset>
          <Button busy={create.isPending} disabled={!contact.roles.length}>
            Add contact
          </Button>
        </form>
      </Modal>
      <Modal
        open={!!party}
        onClose={() => setParty(undefined)}
        title={party?.name || "Contact statement"}
        description="Complete server-calculated balances, with dated source entries."
      >
        {party?.roles.includes("supplier") && (
          <BeneficiaryReview key={party.id} party={party} />
        )}
        <Field label="Relationship">
          <select
            value={role}
            onChange={(e) => {
              setRole(e.target.value as typeof role);
              setStatementCursor(undefined);
            }}
          >
            {party?.roles.map((r) => (
              <option key={r} value={r}>
                {humanize(r)}
              </option>
            ))}
          </select>
        </Field>
        <ErrorNotice error={statement.error} />
        {statement.data && (
          <>
            <dl className="review-summary">
              <dt>Balance as of {statement.data.as_of}</dt>
              <dd>{money(statement.data.total, b.currency)}</dd>
            </dl>
            <p className="muted">{statement.data.balance_definition}</p>
            <Table
              caption="Contact statement history"
              rows={statement.data.items}
              rowKey={(r) => r.id}
              columns={[
                { label: "Date", render: (r) => r.accounting_date },
                { label: "Document", render: (r) => r.number },
                { label: "Type", render: (r) => humanize(r.kind) },
                { label: "Amount", render: (r) => money(r.amount, b.currency) },
                {
                  label: "Running balance",
                  render: (r) => money(r.running_balance, b.currency),
                },
              ]}
            />
            <NextPage
              cursor={statement.data.next_cursor}
              onNext={() =>
                setStatementCursor(statement.data?.next_cursor || undefined)
              }
              onReset={() => setStatementCursor(undefined)}
            />
          </>
        )}
      </Modal>
    </>
  );
}
