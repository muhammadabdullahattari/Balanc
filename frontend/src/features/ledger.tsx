import { EntryTools } from "./accountant-tools";
import { LookupMore } from "./lookup-more";
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery, useMutation } from "@tanstack/react-query";
import { api, result, keys, queryClient } from "../api/runtime";
import {
  Button,
  Field,
  PageHeading,
  Table,
  Empty,
  ErrorNotice,
  Loading,
  NextPage,
  Modal,
  humanize,
  money,
  Badge,
} from "../components/ui";
import { today, useBusiness } from "./context";
import { CommentThreadDrawer } from "../components/comment-drawer";
export function Ledger() {
  const b = useBusiness();
  const path = { business_id: b.id };
  const [searchParams] = useSearchParams();
  const [start, setStart] = useState(
    () =>
      searchParams.get("start") ||
      searchParams.get("from") ||
      today(b.timezone).slice(0, 7) + "-01",
  );
  const [end, setEnd] = useState(
    () =>
      searchParams.get("end") ||
      searchParams.get("to") ||
      today(b.timezone),
  );
  const [account, setAccount] = useState(
    () => searchParams.get("account") || "",
  );
  const currentYear = today(b.timezone).slice(0, 4);
  const [selectedQuarter, setSelectedQuarter] = useState(`${currentYear}-Q4`);
  const [cursor, setCursor] = useState<string>();
  const [journal, setJournal] = useState<string | undefined>(
    () => searchParams.get("journal") || undefined,
  );
  const [reversal, setReversal] = useState<{
    journalId: string;
    accounting_date: string;
    memo: string;
    idempotency_key: string;
    expected_version: number;
  }>();
  const prepareReversal = useMutation({
    mutationFn: async (form: HTMLFormElement) => {
      if (!journal) throw new Error("No journal selected.");
      const targetJournalId = journal;
      const v = new FormData(form),
        current = await result(
          api.GET("/api/v1/businesses/{business_id}", { params: { path } }),
        );
      setReversal({
        journalId: targetJournalId,
        accounting_date: String(v.get("date")),
        memo: String(v.get("memo")),
        expected_version: current.version,
        idempotency_key: crypto.randomUUID(),
      });
    },
  });
  const reverse = useMutation({
    mutationFn: () => {
      if (!journal || !reversal || reversal.journalId !== journal) {
        throw new Error(
          "Reversal details do not match the open journal. Prepare the reversal again.",
        );
      }
      const { journalId, ...body } = reversal;
      return result(
        api.POST(
          "/api/v1/businesses/{business_id}/journals/{journal_id}/reversal",
          {
            params: { path: { ...path, journal_id: journalId } },
            body,
          },
        ),
      );
    },
    onSuccess: () => {
      setReversal(undefined);
      void queryClient.invalidateQueries({ queryKey: keys.business(b.id) });
    },
  });
  const selectJournal = (next?: string) => {
    setReversal(undefined);
    prepareReversal.reset();
    reverse.reset();
    setJournal(next);
  };
  useEffect(() => {
    const nextStart = searchParams.get("start") || searchParams.get("from");
    const nextEnd = searchParams.get("end") || searchParams.get("to");
    const nextAccount = searchParams.get("account");
    const nextJournal = searchParams.get("journal");
    if (nextStart) setStart(nextStart);
    if (nextEnd) setEnd(nextEnd);
    if (nextAccount !== null) setAccount(nextAccount);
    if (nextJournal) {
      setReversal(undefined);
      prepareReversal.reset();
      reverse.reset();
      setJournal(nextJournal);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchParams]);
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
  const ledger = useQuery({
    queryKey: [...keys.business(b.id), "ledger", start, end, account, cursor],
    enabled: start <= end,
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/ledger", {
          signal,
          params: {
            path,
            query: {
              start,
              end,
              account_id: account || undefined,
              cursor,
              limit: 50,
            },
          },
        }),
      ),
  });
  const detail = useQuery({
    queryKey: [...keys.business(b.id), "journal", journal],
    enabled: !!journal,
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/journals/{journal_id}", {
          signal,
          params: { path: { ...path, journal_id: journal! } },
        }),
      ),
  });
  const download = useMutation({
    mutationFn: async (kind: "journal" | "evidence" | "quarter") => {
      const data = await result(
        kind === "journal"
          ? api.GET("/api/v1/businesses/{business_id}/exports/journals.csv", {
              params: { path, query: { start, end } },
              parseAs: "blob",
            })
          : kind === "quarter"
            ? api.GET(
                "/api/v1/businesses/{business_id}/exports/evidence-pack.zip",
                {
                  params: {
                    path,
                    query: { quarter: selectedQuarter, full_quarter: true },
                  },
                  parseAs: "blob",
                },
              )
            : api.GET(
                "/api/v1/businesses/{business_id}/exports/evidence-pack.zip",
                { params: { path, query: { start, end } }, parseAs: "blob" },
              ),
      );
      const url = URL.createObjectURL(data);
      const a = document.createElement("a");
      a.href = url;
      a.download =
        kind === "quarter"
          ? `ledgerpilot-auditor-pack-${selectedQuarter}.zip`
          : `ledgerpilot-${kind}-${start}-${end}.${kind === "journal" ? "csv" : "zip"}`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    },
  });
  const name = (id: string) =>
    accounts.data?.items.find((a) => a.id === id)?.name || id;
  return (
    <>
      <EntryTools key={b.id} accounts={accounts.data?.items ?? []} />
      <LookupMore resource="accounts" />
      <LookupMore resource="parties" />
      <PageHeading
        eyebrow="GENERAL LEDGER"
        title="General ledger"
        description="Follow posted entries back to their journal, approval and source."
        actions={
          <div className="actions" data-help-id="ledger-actions">
            <select
              aria-label="Quarter auditor pack period"
              value={selectedQuarter}
              onChange={(e) => setSelectedQuarter(e.target.value)}
              style={{ minWidth: "110px" }}
            >
              <option value={`${currentYear}-Q1`}>{currentYear} Q1</option>
              <option value={`${currentYear}-Q2`}>{currentYear} Q2</option>
              <option value={`${currentYear}-Q3`}>{currentYear} Q3</option>
              <option value={`${currentYear}-Q4`}>{currentYear} Q4</option>
            </select>
            <Button
              variant="secondary"
              busy={download.isPending}
              onClick={() => download.mutate("quarter")}
            >
              Export quarter auditor pack
            </Button>
            <Button
              variant="secondary"
              busy={download.isPending}
              onClick={() => download.mutate("journal")}
            >
              Export journals
            </Button>
            <Button
              busy={download.isPending}
              onClick={() => download.mutate("evidence")}
            >
              Export evidence pack
            </Button>
          </div>
        }
      />
      <div className="filterbar">
        <Field label="From">
          <input
            type="date"
            value={start}
            onChange={(e) => {
              setStart(e.target.value);
              setCursor(undefined);
            }}
          />
        </Field>
        <Field label="To">
          <input
            type="date"
            min={start}
            value={end}
            onChange={(e) => {
              setEnd(e.target.value);
              setCursor(undefined);
            }}
          />
        </Field>
        <Field label="Account">
          <select
            value={account}
            onChange={(e) => {
              setAccount(e.target.value);
              setCursor(undefined);
            }}
          >
            <option value="">All accounts</option>
            {accounts.data?.items.map((a) => (
              <option value={a.id} key={a.id}>
                {a.code} · {a.name}
              </option>
            ))}
          </select>
        </Field>
      </div>
      <ErrorNotice error={ledger.error || accounts.error || download.error} />
      <section className="panel">
        {ledger.isPending ? (
          <Loading />
        ) : ledger.data?.items.length ? (
          <>
            <Table
              caption="Posted ledger entries"
              rows={ledger.data.items}
              rowKey={(r) => r.id}
              columns={[
                { label: "Date", render: (r) => r.date },
                { label: "Account", render: (r) => name(r.account_id) },
                { label: "Debit", render: (r) => money(r.debit, b.currency) },
                { label: "Credit", render: (r) => money(r.credit, b.currency) },
                {
                  label: "Evidence trail",
                  render: (r) => (
                    <div
                      style={{ display: "flex", gap: "6px", flexWrap: "wrap" }}
                    >
                      <Button
                        variant="ghost"
                        onClick={() => selectJournal(r.journal_id)}
                      >
                        View journal
                      </Button>
                      <CommentThreadDrawer
                        resourceKind="journal"
                        resourceId={r.journal_id}
                        title="Journal comments"
                      />
                    </div>
                  ),
                },
              ]}
            />
            <NextPage
              cursor={ledger.data.next_cursor}
              onNext={() => setCursor(ledger.data?.next_cursor || undefined)}
              onReset={() => setCursor(undefined)}
            />
          </>
        ) : (
          <Empty title="No posted entries in this period.">
            Choose another date range or post a reviewed transaction.
          </Empty>
        )}
      </section>
      <Modal
        open={!!journal}
        onClose={() => selectJournal(undefined)}
        title="Journal & source trail"
        description="Posted journal entries are immutable. Corrections use linked reversals."
      >
        <ErrorNotice error={detail.error} />
        {detail.isPending ? (
          <Loading />
        ) : (
          detail.data && (
            <>
              <Badge>{detail.data.status}</Badge>
              <h3>{detail.data.memo}</h3>
              <dl className="review-summary">
                <dt>Date</dt>
                <dd>{detail.data.accounting_date}</dd>
                <dt>Journal reference</dt>
                <dd>{detail.data.id}</dd>
                <dt>Source</dt>
                <dd>
                  {humanize(detail.data.source_kind)} ·{" "}
                  {detail.data.source_id || "Manual entry"}
                </dd>
                {detail.data.asset_id && (
                  <>
                    <dt>Fixed asset</dt>
                    <dd>
                      <Link
                        to={`/ledger?asset=${encodeURIComponent(detail.data.asset_id)}`}
                        onClick={() => selectJournal(undefined)}
                      >
                        View linked asset
                      </Link>
                    </dd>
                  </>
                )}
                <dt>Approved by</dt>
                <dd>{detail.data.approved_by || "Not approved"}</dd>
                <dt>Reversal</dt>
                <dd>
                  {detail.data.reversed_by || detail.data.reversal_of || "None"}
                </dd>
              </dl>
              <ErrorNotice error={prepareReversal.error || reverse.error} />
              {detail.data.status === "posted" &&
                !detail.data.reversed_by &&
                !detail.data.reversal_of &&
                (detail.data.source_kind === "business_operation" ? (
                  <p className="notice">
                    This entry came from a subledger transaction (invoice, bill,
                    payment, or bank activity). To keep subledgers reconciled,
                    correct it with a credit note or refund from{" "}
                    <strong>Sales</strong>, <strong>Purchases</strong>, or{" "}
                    <strong>Payments &amp; refunds</strong> instead of a direct
                    ledger reversal.
                  </p>
                ) : (
                  <details>
                    <summary>Correct with a linked reversal</summary>
                    {reversal && reversal.journalId === journal ? (
                      <>
                        <p>
                          Reverse on {reversal.accounting_date}: {reversal.memo}
                        </p>
                        <Button
                          variant="secondary"
                          disabled={reverse.isPending}
                          onClick={() => setReversal(undefined)}
                        >
                          Cancel
                        </Button>
                        <Button
                          permission="post"
                          busy={reverse.isPending}
                          onClick={() => reverse.mutate()}
                        >
                          Approve linked reversal
                        </Button>
                      </>
                    ) : (
                      <form
                        onSubmit={(e) => {
                          e.preventDefault();
                          prepareReversal.mutate(e.currentTarget);
                        }}
                      >
                        <Field label="Reversal date">
                          <input
                            name="date"
                            type="date"
                            min={detail.data.accounting_date}
                            required
                            defaultValue={today(b.timezone)}
                          />
                        </Field>
                        <Field label="Reason">
                          <textarea name="memo" required maxLength={2000} />
                        </Field>
                        <Button busy={prepareReversal.isPending}>
                          Review reversal
                        </Button>
                      </form>
                    )}
                  </details>
                ))}
              <Table
                caption="Journal lines"
                rows={detail.data.lines}
                rowKey={(l) => String(l.position)}
                columns={[
                  { label: "Line", render: (l) => l.position },
                  { label: "Account", render: (l) => name(l.account_id) },
                  { label: "Debit", render: (l) => money(l.debit, b.currency) },
                  {
                    label: "Credit",
                    render: (l) => money(l.credit, b.currency),
                  },
                ]}
              />
            </>
          )
        )}
      </Modal>
    </>
  );
}
