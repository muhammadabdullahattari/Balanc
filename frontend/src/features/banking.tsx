import { LookupMore } from "./lookup-more";
import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Upload, ArrowRight } from "lucide-react";
import { api, keys, queryClient, result } from "../api/runtime";
import {
  Badge,
  Button,
  Empty,
  ErrorNotice,
  Field,
  Loading,
  Modal,
  NextPage,
  PageHeading,
  Table,
  humanize,
  money,
  plural,
} from "../components/ui";
import { useBusiness } from "./context";
import { CommentThreadDrawer } from "../components/comment-drawer";
import type { components } from "../api/generated/schema";

export function Banking() {
  const b = useBusiness();
  const path = { business_id: b.id };
  const [action, setAction] =
    useState<components["schemas"]["BankDisposition"]["action"]>("categorize");
  const makeDefaultSplits = () => [
    { id: crypto.randomUUID(), account_id: "", amount: "" },
    { id: crypto.randomUUID(), account_id: "", amount: "" },
  ];
  const [splits, setSplits] = useState(makeDefaultSplits);
  const [bank, setBank] = useState("");
  const [cursor, setCursor] = useState<string | undefined>();
  const [upload, setUpload] = useState(false);
  const [importMode, setImportMode] = useState<"regional" | "custom">(
    "regional",
  );
  const [bankPreset, setBankPreset] = useState("auto");
  const [statementFile, setStatementFile] = useState<{
    name: string;
    base64: string;
  } | null>(null);
  const [csv, setCsv] = useState("");
  const [fileError, setFileError] = useState<unknown>();
  const [importBody, setImportBody] =
    useState<components["schemas"]["CSVImport"]>();
  const [row, setRow] = useState<components["schemas"]["BankRowRead"] | null>(
    null,
  );
  const [command, setCommand] =
    useState<components["schemas"]["BankDisposition"]>();
  const accounts = useQuery({
    queryKey: [...keys.business(b.id), "accounts"],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/accounts", {
          signal,
          params: { path, query: { limit: 200 } },
        }),
      ),
  });
  const matches = useQuery({
    queryKey: [...keys.business(b.id), "matches", row?.id],
    enabled: !!row,
    queryFn: ({ signal }) =>
      result(
        api.GET(
          "/api/v1/businesses/{business_id}/bank-transactions/{row_id}/matches",
          { signal, params: { path: { ...path, row_id: row!.id } } },
        ),
      ),
  });
  const rows = useQuery({
    queryKey: [...keys.business(b.id), "bank", bank, cursor],
    enabled: !!bank,
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/bank-transactions", {
          signal,
          params: { path, query: { account_id: bank, cursor, limit: 50 } },
        }),
      ),
  });
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: keys.business(b.id) });
  };
  const formats = useQuery({
    queryKey: [...keys.business(b.id), "regional-bank-formats"],
    enabled: upload,
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/bank-imports/formats", {
          signal,
          params: { path },
        }),
      ) as Promise<{
        items: Array<{
          code: string;
          name: string;
          country: string;
          currency: string;
          supported_formats: string[];
        }>;
      }>,
  });
  const regionalPreview = useMutation({
    mutationFn: async () => {
      if (!statementFile) throw new Error("Choose a CSV or PDF statement.");
      return (await result(
        api.POST(
          "/api/v1/businesses/{business_id}/bank-imports/parse-statement",
          {
            params: { path },
            body: {
              account_id: bank,
              bank_code: bankPreset,
              filename: statementFile.name,
              content_base64: statementFile.base64,
              commit: false,
            },
          },
        ),
      )) as {
        bank_code: string;
        bank_name: string;
        currency: string;
        source_format: string;
        detection_confidence: number;
        row_count: number;
        new_row_count: number;
        skipped_duplicates: number;
        balance_check: {
          verified: boolean;
          checked_transitions: number;
          mismatches: number;
        };
        warnings: string[];
        rows: Array<{
          position: number;
          accounting_date: string;
          description: string;
          amount: string;
        }>;
      };
    },
  });
  const regionalCommit = useMutation({
    mutationFn: async () => {
      if (!statementFile) throw new Error("Choose a CSV or PDF statement.");
      return result(
        api.POST(
          "/api/v1/businesses/{business_id}/bank-imports/parse-statement",
          {
            params: { path },
            body: {
              account_id: bank,
              bank_code: bankPreset,
              filename: statementFile.name,
              content_base64: statementFile.base64,
              commit: true,
            },
          },
        ),
      );
    },
    onSuccess: () => {
      setUpload(false);
      setStatementFile(null);
      regionalPreview.reset();
      refresh();
    },
  });
  const preview = useMutation({
    mutationFn: async (node: HTMLFormElement) => {
      const v = new FormData(node);
      const body: components["schemas"]["CSVPreview"] = {
        account_id: bank,
        content: csv,
        mapping: {
          date_column: String(v.get("date")),
          description_column: String(v.get("description")),
          amount_column: String(v.get("amount")),
          date_format: v.get("format") as "%Y-%m-%d" | "%m/%d/%Y" | "%d/%m/%Y",
        },
      };
      const data = await result(
        api.POST("/api/v1/businesses/{business_id}/bank-imports/preview", {
          params: { path },
          body,
        }),
      );
      setImportBody({ ...body, expected_hash: data.file_hash });
      return data;
    },
  });
  const importing = useMutation({
    mutationFn: (body: components["schemas"]["CSVImport"]) =>
      result(
        api.POST("/api/v1/businesses/{business_id}/bank-imports", {
          params: { path },
          body,
        }),
      ),
    onSuccess: () => {
      setUpload(false);
      setCsv("");
      setImportBody(undefined);
      preview.reset();
      refresh();
    },
  });
  const disposition = useMutation({
    mutationFn: (body: components["schemas"]["BankDisposition"]) =>
      result(
        api.POST(
          "/api/v1/businesses/{business_id}/bank-transactions/{row_id}/disposition",
          { params: { path: { ...path, row_id: row!.id } }, body },
        ),
      ),
    onSuccess: () => {
      setRow(null);
      setCommand(undefined);
      refresh();
    },
  });
  const review = useMutation({
    mutationFn: async (node: HTMLFormElement) => {
      const v = new FormData(node);
      const current = await result(
        api.GET("/api/v1/businesses/{business_id}", { params: { path } }),
      );
      const body: components["schemas"]["BankDisposition"] = {
        idempotency_key: crypto.randomUUID(),
        expected_version: current.version,
        expected_row_version: row!.version,
        allow_clearing: action === "transfer" && v.get("clearing") === "on",
        action,
        journal_ids: action === "match" ? v.getAll("journals").map(String) : [],
        peer_id: String(v.get("peer") || "") || null,
        splits:
          action === "split"
            ? splits.map(({ account_id, amount }) => ({ account_id, amount }))
            : action === "categorize"
              ? [
                  {
                    account_id: String(v.get("account") || ""),
                    amount: row!.amount.replace(/^-/, ""),
                  },
                ]
              : [],
        reason: String(v.get("reason")),
        target_account_id: ["transfer", "card_payment"].includes(action)
          ? String(v.get("account") || "") || null
          : null,
      };
      const impact = await result(
        api.POST(
          "/api/v1/businesses/{business_id}/bank-transactions/{row_id}/preview",
          { params: { path: { ...path, row_id: row!.id } }, body },
        ),
      );
      setCommand(body);
      return impact;
    },
  });
  return (
    <>
      <LookupMore resource="accounts" />
      <LookupMore resource="parties" />
      <PageHeading
        eyebrow="BANKING & REVIEW"
        title="Bank transactions"
        description="Import your statement, review the details, and keep your bank activity connected to your books."
        actions={
          <Button
            data-help-id="banking-import-statement"
            disabled={!bank}
            onClick={() => {
              setUpload(true);
              preview.reset();
              importing.reset();
            }}
          >
            <Upload size={16} />
            Import statement
          </Button>
        }
      />
      <div className="filterbar" data-help-id="banking-account-select">
        <Field label="Bank or card account">
          <select
            value={bank}
            onChange={(e) => {
              setBank(e.target.value);
              setCursor(undefined);
            }}
          >
            <option value="">Choose account</option>
            {accounts.data?.items
              .filter(
                (a) =>
                  ["asset", "liability"].includes(a.kind) &&
                  !a.control &&
                  a.active,
              )
              .map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name}
                </option>
              ))}
          </select>
        </Field>
        <Badge>Review before posting</Badge>
      </div>
      <ErrorNotice error={accounts.error || rows.error} />
      <section className="panel">
        {!bank ? (
          <Empty title="Select an account to begin.">
            Your bank activity stays in review until it is matched or
            categorized.
          </Empty>
        ) : rows.isPending ? (
          <Loading />
        ) : rows.data?.items.length ? (
          <>
            <Table
              caption="Bank transactions"
              rows={rows.data.items}
              rowKey={(r) => r.id}
              columns={[
                { label: "Date", render: (r) => r.accounting_date },
                {
                  label: "Bank description",
                  render: (r) => <strong>{r.description}</strong>,
                },
                { label: "Amount", render: (r) => money(r.amount, b.currency) },
                { label: "Status", render: (r) => <Badge>{r.state}</Badge> },
                {
                  label: "Review",
                  render: (r) => (
                    <div
                      style={{ display: "flex", gap: "6px", flexWrap: "wrap" }}
                    >
                      <Button
                        variant="ghost"
                        disabled={r.state !== "for_review"}
                        onClick={() => {
                          setRow(r);
                          setAction("categorize");
                          setSplits(makeDefaultSplits());
                          setCommand(undefined);
                          review.reset();
                          disposition.reset();
                        }}
                      >
                        Review <ArrowRight size={14} />
                      </Button>
                      <CommentThreadDrawer
                        resourceKind="bank_transaction"
                        resourceId={r.id}
                        title="Bank row comments"
                      />
                    </div>
                  ),
                },
              ]}
            />
            <NextPage
              cursor={rows.data.next_cursor}
              onNext={() => setCursor(rows.data?.next_cursor || undefined)}
              onReset={() => setCursor(undefined)}
            />
          </>
        ) : (
          <Empty title="No bank transactions yet">
            Import a CSV statement to start reviewing transactions.
          </Empty>
        )}
      </section>
      <Modal
        open={upload}
        onClose={() => {
          if (!importing.isPending && !regionalCommit.isPending)
            setUpload(false);
        }}
        title="Import a bank statement"
        description="Auto-detect Pakistan & Gulf bank CSV/PDF statements (HBL, Meezan, UBL, MCB, Alfalah, SadaPay, NayaPay, Emirates NBD, FAB, Al Rajhi) or map a custom CSV."
      >
        <div className="actions" style={{ marginBottom: "0.75rem" }}>
          <Button
            type="button"
            variant={importMode === "regional" ? "primary" : "secondary"}
            aria-pressed={importMode === "regional"}
            onClick={() => setImportMode("regional")}
          >
            Pakistan &amp; Gulf Auto-Detect (CSV / PDF)
          </Button>
          <Button
            type="button"
            variant={importMode === "custom" ? "primary" : "secondary"}
            aria-pressed={importMode === "custom"}
            onClick={() => setImportMode("custom")}
          >
            Custom CSV Mapping
          </Button>
        </div>
        <ErrorNotice
          error={
            fileError ||
            preview.error ||
            importing.error ||
            regionalPreview.error ||
            regionalCommit.error
          }
        />
        {importMode === "regional" ? (
          regionalPreview.data ? (
            <>
              <div
                className="actions"
                style={{ flexWrap: "wrap", marginBottom: "0.75rem" }}
              >
                <Badge tone="good">
                  {regionalPreview.data.bank_name} (
                  {Math.round(regionalPreview.data.detection_confidence * 100)}%
                  match)
                </Badge>
                <Badge>
                  {regionalPreview.data.new_row_count} new ·{" "}
                  {regionalPreview.data.skipped_duplicates} duplicates skipped
                </Badge>
                {regionalPreview.data.balance_check.checked_transitions > 0 && (
                  <Badge
                    tone={
                      regionalPreview.data.balance_check.verified
                        ? "good"
                        : "warning"
                    }
                  >
                    {regionalPreview.data.balance_check.verified
                      ? "Running balance verified"
                      : plural(
                          regionalPreview.data.balance_check.mismatches,
                          "balance check mismatch",
                          "balance check mismatches",
                        )}
                  </Badge>
                )}
              </div>
              <Table
                caption="Detected statement preview"
                rows={regionalPreview.data.rows.slice(0, 50)}
                rowKey={(r) => String(r.position)}
                columns={[
                  { label: "Date", render: (r) => r.accounting_date },
                  { label: "Description", render: (r) => r.description },
                  {
                    label: "Amount",
                    render: (r) =>
                      money(
                        r.amount,
                        regionalPreview.data?.currency || b.currency,
                      ),
                  },
                ]}
              />
              <div className="actions">
                <Button
                  type="button"
                  variant="secondary"
                  onClick={() => regionalPreview.reset()}
                >
                  Choose another file
                </Button>
                <Button
                  type="button"
                  disabled={regionalPreview.data.new_row_count === 0}
                  busy={regionalCommit.isPending}
                  onClick={() => regionalCommit.mutate()}
                >
                  Import {regionalPreview.data.new_row_count} transaction
                  {regionalPreview.data.new_row_count === 1 ? "" : "s"}
                </Button>
              </div>
            </>
          ) : (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                regionalPreview.mutate();
              }}
            >
              <Field label="Bank format">
                <select
                  value={bankPreset}
                  onChange={(e) => setBankPreset(e.target.value)}
                >
                  <option value="auto">
                    Auto-detect bank (Pakistan &amp; Gulf)
                  </option>
                  {(formats.data?.items || []).map((f) => (
                    <option key={f.code} value={f.code}>
                      {f.name} ({f.country} · {f.currency})
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="Bank statement (CSV or PDF)">
                <input
                  type="file"
                  accept=".csv,.pdf,text/csv,application/pdf"
                  required
                  onChange={async (e) => {
                    const file = e.target.files?.[0];
                    setFileError(undefined);
                    if (!file) {
                      setStatementFile(null);
                      return;
                    }
                    if (file.size > 10 * 1024 * 1024) {
                      setFileError(
                        new Error("Choose a statement smaller than 10 MB."),
                      );
                      setStatementFile(null);
                      return;
                    }
                    const buf = await file.arrayBuffer();
                    const bytes = new Uint8Array(buf);
                    let bin = "";
                    for (let i = 0; i < bytes.length; i += 8192) {
                      bin += String.fromCharCode(
                        ...bytes.subarray(i, i + 8192),
                      );
                    }
                    setStatementFile({
                      name: file.name,
                      base64: btoa(bin),
                    });
                  }}
                />
              </Field>
              <Button
                type="submit"
                disabled={!statementFile}
                busy={regionalPreview.isPending}
              >
                Parse &amp; preview statement
              </Button>
            </form>
          )
        ) : preview.data && importBody ? (
          <>
            <p>
              {preview.data.rows.length} rows · {preview.data.errors.length}{" "}
              issues
            </p>
            {preview.data.errors.length > 0 && (
              <ul>
                {preview.data.errors.map((e, i) => (
                  <li key={i}>{Object.values(e).join(" · ")}</li>
                ))}
              </ul>
            )}
            <Table
              caption="Statement import preview"
              rows={preview.data.rows}
              rowKey={(r) => String(r.position)}
              columns={[
                { label: "Date", render: (r) => r.accounting_date },
                { label: "Description", render: (r) => r.description },
                { label: "Amount", render: (r) => money(r.amount, b.currency) },
              ]}
            />
            <div className="actions">
              <Button variant="secondary" onClick={() => preview.reset()}>
                Back to mapping
              </Button>
              <Button
                disabled={!preview.data.can_import}
                busy={importing.isPending}
                onClick={() => importing.mutate(importBody)}
              >
                Confirm import
              </Button>
            </div>
          </>
        ) : (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              preview.mutate(e.currentTarget);
            }}
          >
            <Field label="CSV statement">
              <input
                type="file"
                accept=".csv,text/csv"
                required
                onChange={async (e) => {
                  const file = e.target.files?.[0];
                  setFileError(undefined);
                  if (!file) return;
                  if (file.size > 200000) {
                    setFileError(
                      new Error("Choose a CSV smaller than 200 KB."),
                    );
                    setCsv("");
                    return;
                  }
                  setCsv(await file.text());
                }}
              />
            </Field>
            <div className="form-grid">
              <Field label="Date column name">
                <input name="date" defaultValue="date" required />
              </Field>
              <Field label="Description column name">
                <input name="description" defaultValue="description" required />
              </Field>
              <Field label="Amount column name">
                <input name="amount" defaultValue="amount" required />
              </Field>
              <Field label="Date format">
                <select name="format">
                  <option value="%Y-%m-%d">Year-month-day</option>
                  <option value="%m/%d/%Y">Month/day/year</option>
                  <option value="%d/%m/%Y">Day/month/year</option>
                </select>
              </Field>
            </div>
            <Button disabled={!csv} busy={preview.isPending}>
              Preview statement
            </Button>
          </form>
        )}
      </Modal>
      <Modal
        open={!!row}
        onClose={() => {
          if (!disposition.isPending) setRow(null);
        }}
        title="Review transaction"
        description={row ? `${row.accounting_date} · ${row.description}` : ""}
      >
        <ErrorNotice error={review.error || disposition.error} />
        {row && <p className="review-amount">{money(row.amount, b.currency)}</p>}
        {command ? (
          <>
            <dl className="review-summary">
              <dt>Action</dt>
              <dd>{humanize(command.action)}</dd>
              <dt>Reason</dt>
              <dd>{command.reason}</dd>
              <dt>Account</dt>
              <dd>
                {accounts.data?.items.find(
                  (a) => a.id === command.target_account_id,
                )?.name || "Not applicable"}
              </dd>
            </dl>
            {review.data && (
              <Table
                caption="Server-calculated accounting impact"
                rows={review.data.lines.map((l, idx) => ({ ...l, _idx: idx }))}
                rowKey={(l) => `${l.account_id}-${l._idx}`}
                columns={[
                  {
                    label: "Account",
                    render: (l) =>
                      accounts.data?.items.find((a) => a.id === l.account_id)
                        ?.name || l.account_id,
                  },
                  {
                    label: "Debit",
                    render: (l) => money(l.debit || "0", b.currency),
                  },
                  {
                    label: "Credit",
                    render: (l) => money(l.credit || "0", b.currency),
                  },
                ]}
              />
            )}
            <div className="notice">
              Confirm this reviewed accounting action. Existing posted entries
              cannot be overwritten.
            </div>
            <div className="actions">
              <Button variant="secondary" onClick={() => setCommand(undefined)}>
                Back
              </Button>
              <Button
                permission="post"
                busy={disposition.isPending}
                onClick={() => disposition.mutate(command)}
              >
                {disposition.isError ? "Retry same request" : "Confirm review"}
              </Button>
            </div>
          </>
        ) : (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              review.mutate(e.currentTarget);
            }}
          >
            <Field label="Action">
              <select
                name="action"
                value={action}
                onChange={(e) => setAction(e.target.value as typeof action)}
              >
                <option value="categorize">Categorize</option>
                <option value="match">Match existing entries</option>
                <option value="split">Split across accounts</option>
                <option value="transfer">Transfer between accounts</option>
                <option value="card_payment">Credit card payment</option>
                <option value="exclude">Exclude from bookkeeping</option>
              </select>
            </Field>
            {["categorize", "transfer", "card_payment"].includes(action) && (
              <Field
                label={
                  action === "transfer"
                    ? "Transfer destination account"
                    : action === "card_payment"
                      ? "Credit card account"
                      : "Account (for categorization)"
                }
              >
                <select name="account" required defaultValue="">
                  <option value="">Choose account</option>
                  {accounts.data?.items
                    .filter((a) => a.active)
                    .map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.name}
                      </option>
                    ))}
                </select>
              </Field>
            )}
            {action === "match" && (
              <fieldset>
                <legend>Suggested existing journals</legend>
                <ErrorNotice error={matches.error} />
                {matches.data?.items.length ? (
                  matches.data.items.map((m) => (
                    <label className="check" key={m.id}>
                      <input type="checkbox" name="journals" value={m.id} />
                      {m.accounting_date} · {m.memo} · {humanize(m.source_kind)}
                    </label>
                  ))
                ) : (
                  <p className="muted">
                    No existing journal candidates. Record the underlying
                    receipt/payment before matching.
                  </p>
                )}
              </fieldset>
            )}
            {(action === "transfer" || action === "card_payment") && (
              <Field
                label="Other imported bank row reference (optional)"
                hint="Link the opposite bank movement to prevent duplicate posting."
              >
                <input name="peer" />
              </Field>
            )}
            {action === "split" && (
              <fieldset>
                <legend>Split amounts</legend>
                {splits.map((item, i) => (
                  <div className="form-grid" key={item.id}>
                    <Field label={`Account ${i + 1}`}>
                      <select
                        required
                        value={item.account_id}
                        onChange={(e) =>
                          setSplits((items) =>
                            items.map((v) =>
                              v.id === item.id
                                ? { ...v, account_id: e.target.value }
                                : v,
                            ),
                          )
                        }
                      >
                        <option value="">Choose account</option>
                        {accounts.data?.items
                          .filter((a) => a.active)
                          .map((a) => (
                            <option key={a.id} value={a.id}>
                              {a.name}
                            </option>
                          ))}
                      </select>
                    </Field>
                    <Field label="Allocation amount">
                      <input
                        required
                        inputMode="decimal"
                        value={item.amount}
                        onChange={(e) =>
                          setSplits((items) =>
                            items.map((v) =>
                              v.id === item.id
                                ? { ...v, amount: e.target.value }
                                : v,
                            ),
                          )
                        }
                      />
                    </Field>
                    <Button
                      type="button"
                      variant="ghost"
                      disabled={splits.length <= 2}
                      onClick={() =>
                        setSplits((items) =>
                          items.filter((v) => v.id !== item.id),
                        )
                      }
                    >
                      Remove split {i + 1}
                    </Button>
                  </div>
                ))}
                <Button
                  type="button"
                  variant="secondary"
                  disabled={splits.length >= 90}
                  onClick={() =>
                    setSplits((items) => [
                      ...items,
                      { id: crypto.randomUUID(), account_id: "", amount: "" },
                    ])
                  }
                >
                  Add split
                </Button>
              </fieldset>
            )}
            {action === "transfer" && (
              <label className="check">
                <input name="clearing" type="checkbox" />
                Approve use of the selected clearing account if the other bank
                side has not arrived
              </label>
            )}
            <Field label="Review reason">
              <textarea name="reason" required maxLength={1000} />
            </Field>
            <Button busy={review.isPending}>Preview accounting impact</Button>
          </form>
        )}
      </Modal>
    </>
  );
}
