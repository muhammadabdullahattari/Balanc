import { LookupMore } from "./lookup-more";
import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useMutation } from "@tanstack/react-query";
import { api, result, keys, queryClient } from "../api/runtime";
import {
  Button,
  Field,
  PageHeading,
  Table,
  Empty,
  ErrorNotice,
  Modal,
  NextPage,
  humanize,
  money,
} from "../components/ui";
import { today, useBusiness } from "./context";
import type { components } from "../api/generated/schema";

type PaymentRead = components["schemas"]["PaymentRead"];
type DocumentRead = components["schemas"]["DocumentRead"];

export function Refunds() {
  const b = useBusiness(),
    path = { business_id: b.id };
  const defaultDate = today(b.timezone);
  const [cursor, setCursor] = useState<string>();
  const [selected, setSelected] = useState<PaymentRead>();
  const [docId, setDocId] = useState("");
  const [creditId, setCreditId] = useState("");
  const [refundDate, setRefundDate] = useState(defaultDate);
  const [amount, setAmount] = useState("");
  const [command, setCommand] =
    useState<components["schemas"]["PaymentCreate"]>();

  const payments = useQuery({
    queryKey: [...keys.business(b.id), "payments", cursor],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/payments", {
          signal,
          params: { path, query: { cursor, limit: 50 } },
        }),
      ),
  });

  const parties = useQuery({
    queryKey: [...keys.business(b.id), "parties"],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/parties", {
          signal,
          params: { path, query: { limit: 200 } },
        }),
      ),
  });

  const isReceipt = selected?.kind === "receipt";
  const creditKind = isReceipt ? "customer_credit" : "vendor_credit";
  const docKind = isReceipt ? "invoice" : "bill";
  const effectiveAsOf =
    refundDate && refundDate > defaultDate ? refundDate : defaultDate;

  const partyDocs = useQuery({
    queryKey: [
      ...keys.business(b.id),
      "refund-party-docs",
      selected?.party_id,
      docKind,
      effectiveAsOf,
    ],
    enabled: !!selected,
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/trade-documents", {
          signal,
          params: {
            path,
            query: {
              as_of: effectiveAsOf,
              kind: docKind,
              party_id: selected!.party_id,
              limit: 200,
            },
          },
        }),
      ),
  });

  const creditNotes = useQuery({
    queryKey: [
      ...keys.business(b.id),
      "refund-credit-notes",
      selected?.party_id,
      creditKind,
      effectiveAsOf,
    ],
    enabled: !!selected,
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/trade-documents", {
          signal,
          params: {
            path,
            query: {
              as_of: effectiveAsOf,
              kind: creditKind,
              party_id: selected!.party_id,
              limit: 200,
            },
          },
        }),
      ),
  });

  const partyById = new Map(
    (parties.data?.items ?? []).map((p) => [p.id, p.name]),
  );
  const docById = new Map<string, DocumentRead>(
    (partyDocs.data?.items ?? []).map((d) => [d.id, d]),
  );
  const allCredits = creditNotes.data?.items ?? [];

  const allocations = selected?.allocations ?? [];
  const effectiveDocId =
    docId || (allocations.length === 1 ? allocations[0].document_id : "");

  const creditsForDoc = effectiveDocId
    ? allCredits.filter((c) => c.original_id === effectiveDocId)
    : [];
  const matchingCredits = creditsForDoc.filter(
    (c) => !refundDate || c.accounting_date <= refundDate,
  );
  const laterCredits = creditsForDoc.filter(
    (c) => refundDate && c.accounting_date > refundDate,
  );

  const effectiveCreditId = matchingCredits.some((c) => c.id === creditId)
    ? creditId
    : matchingCredits.length === 1
      ? matchingCredits[0].id
      : "";
  const chosenCredit = matchingCredits.find((c) => c.id === effectiveCreditId);
  const chosenAlloc = allocations.find((a) => a.document_id === effectiveDocId);
  const chosenDoc = effectiveDocId ? docById.get(effectiveDocId) : undefined;

  const openRefundModal = (p: PaymentRead) => {
    const initialDate =
      p.accounting_date > defaultDate ? p.accounting_date : defaultDate;
    setSelected(p);
    setDocId(p.allocations.length === 1 ? p.allocations[0].document_id : "");
    setCreditId("");
    setRefundDate(initialDate);
    setAmount(p.allocations.length === 1 ? p.allocations[0].amount : "");
    setCommand(undefined);
    prepare.reset();
    post.reset();
  };

  const prepare = useMutation({
    mutationFn: async () => {
      if (!selected || !effectiveDocId || !effectiveCreditId) {
        throw new Error(
          "Select an original document and an issued credit note before continuing.",
        );
      }
      const current = await result(
        api.GET("/api/v1/businesses/{business_id}", { params: { path } }),
      );
      setCommand({
        idempotency_key: crypto.randomUUID(),
        expected_version: current.version,
        kind:
          selected.kind === "receipt" ? "customer_refund" : "vendor_refund",
        party_id: selected.party_id,
        control_account_id: selected.control_account_id,
        bank_account_id: selected.bank_account_id,
        original_payment_id: selected.id,
        accounting_date: refundDate,
        amount: amount.trim(),
        fee_amount: "0",
        allocations: [
          {
            document_id: effectiveDocId,
            credit_note_id: effectiveCreditId,
            amount: amount.trim(),
          },
        ],
      });
    },
  });

  const post = useMutation({
    mutationFn: () =>
      result(
        api.POST("/api/v1/businesses/{business_id}/payments", {
          params: { path },
          body: command!,
        }),
      ),
    onSuccess: () => {
      setSelected(undefined);
      setCommand(undefined);
      void queryClient.invalidateQueries({ queryKey: keys.business(b.id) });
    },
  });

  const maxSuggested =
    chosenAlloc && chosenCredit
      ? Math.min(Number(chosenAlloc.amount), Number(chosenCredit.total))
      : chosenAlloc
        ? Number(chosenAlloc.amount)
        : undefined;

  const docLabel = (id: string) => {
    const found = docById.get(id);
    return found ? `#${found.number}` : id.slice(0, 8);
  };

  const creditKindLabel = isReceipt
    ? "customer credit note"
    : "supplier credit note";
  const sourceDocLabel = isReceipt ? "invoice" : "bill";
  const creditRoute = isReceipt ? "/sales" : "/purchases";

  return (
    <>
      <LookupMore resource="accounts" />
      <LookupMore resource="parties" />
      <PageHeading
        eyebrow="PAYMENTS & REFUNDS"
        title="Payments and refunds"
        description="Refunds link back to an original settlement, issued credit note and document."
      />
      <ErrorNotice error={payments.error} />
      <section className="panel">
        {payments.data?.items.length ? (
          <>
            <Table
              caption="Payment history"
              rows={payments.data.items}
              rowKey={(p) => p.id}
              columns={[
                { label: "Date", render: (p) => p.accounting_date },
                {
                  label: "Contact",
                  render: (p) => partyById.get(p.party_id) || "—",
                },
                { label: "Type", render: (p) => humanize(p.kind) },
                { label: "Amount", render: (p) => money(p.total, b.currency) },
                {
                  label: "Action",
                  render: (p) =>
                    ["receipt", "payment"].includes(p.kind) ? (
                      <Button
                        variant="ghost"
                        onClick={() => openRefundModal(p)}
                      >
                        Record refund
                      </Button>
                    ) : (
                      "Linked refund"
                    ),
                },
              ]}
            />
            <NextPage
              cursor={payments.data.next_cursor}
              onNext={() => setCursor(payments.data?.next_cursor || undefined)}
              onReset={() => setCursor(undefined)}
            />
          </>
        ) : (
          <Empty title="No recorded settlements." />
        )}
      </section>
      <Modal
        open={!!selected}
        onClose={() => {
          if (!post.isPending) setSelected(undefined);
        }}
        title="Record a completed refund"
        description="This records a refund already made; no money is transferred."
      >
        <ErrorNotice
          error={
            prepare.error || post.error || creditNotes.error || partyDocs.error
          }
        />
        {command ? (
          <>
            <dl className="review-summary">
              {selected && partyById.get(selected.party_id) && (
                <>
                  <dt>Contact</dt>
                  <dd>{partyById.get(selected.party_id)}</dd>
                </>
              )}
              <dt>Original {sourceDocLabel}</dt>
              <dd>
                {chosenDoc
                  ? `#${chosenDoc.number}`
                  : docLabel(command.allocations?.[0]?.document_id || "")}
              </dd>
              <dt>Credit note</dt>
              <dd>
                {chosenCredit
                  ? `#${chosenCredit.number} (${money(chosenCredit.total, b.currency)})`
                  : command.allocations?.[0]?.credit_note_id}
              </dd>
              <dt>Refund amount</dt>
              <dd>{money(command.amount, b.currency)}</dd>
              <dt>Date</dt>
              <dd>{command.accounting_date}</dd>
            </dl>
            <div style={{ display: "flex", gap: "8px", flexWrap: "wrap" }}>
              <Button
                variant="secondary"
                disabled={post.isPending}
                onClick={() => {
                  post.reset();
                  setCommand(undefined);
                }}
              >
                Edit
              </Button>
              <Button
                permission="post"
                busy={post.isPending}
                onClick={() => post.mutate()}
              >
                {post.isError ? "Retry same refund" : "Approve refund record"}
              </Button>
            </div>
          </>
        ) : allocations.length === 0 ? (
          <div style={{ display: "grid", gap: "12px" }}>
            <p className="muted" style={{ margin: 0 }}>
              This settlement is not allocated to a specific {sourceDocLabel},
              so it cannot be linked to a credit-note refund here.
            </p>
            <div>
              <Button
                variant="secondary"
                type="button"
                onClick={() => setSelected(undefined)}
              >
                Close
              </Button>
            </div>
          </div>
        ) : (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              prepare.mutate();
            }}
          >
            <Field label={`Original ${sourceDocLabel}`}>
              <select
                required
                name="document"
                value={effectiveDocId}
                onChange={(e) => {
                  const nextDoc = e.target.value;
                  setDocId(nextDoc);
                  setCreditId("");
                  const alloc = allocations.find(
                    (a) => a.document_id === nextDoc,
                  );
                  if (alloc) setAmount(alloc.amount);
                }}
              >
                <option value="">Choose paid {sourceDocLabel}</option>
                {allocations.map((a) => (
                  <option key={a.document_id} value={a.document_id}>
                    {docLabel(a.document_id)} · {money(a.amount, b.currency)}
                  </option>
                ))}
              </select>
            </Field>
            <Field
              label={`Issued ${creditKindLabel}`}
              hint={
                matchingCredits.length > 0
                  ? "Refunds must link to a posted credit note for the selected document."
                  : undefined
              }
            >
              {creditNotes.isPending ? (
                <p className="muted" style={{ margin: "6px 0" }}>
                  Loading issued credit notes…
                </p>
              ) : matchingCredits.length > 0 ? (
                <select
                  name="credit"
                  required
                  value={effectiveCreditId}
                  onChange={(e) => {
                    const nextId = e.target.value;
                    setCreditId(nextId);
                    const cn = matchingCredits.find((c) => c.id === nextId);
                    if (cn && chosenAlloc) {
                      const cap = Math.min(
                        Number(chosenAlloc.amount),
                        Number(cn.total),
                      );
                      if (!amount || Number(amount) > cap) {
                        setAmount(String(cap));
                      }
                    }
                  }}
                >
                  <option value="">Choose issued {creditKindLabel}</option>
                  {matchingCredits.map((c) => (
                    <option key={c.id} value={c.id}>
                      #{c.number} · {money(c.total, b.currency)} (
                      {c.accounting_date})
                    </option>
                  ))}
                </select>
              ) : effectiveDocId ? (
                <div
                  role="status"
                  style={{
                    padding: "10px 12px",
                    border: "1px solid var(--border)",
                    borderRadius: "8px",
                    background: "var(--surface-muted)",
                    display: "grid",
                    gap: "8px",
                  }}
                >
                  {laterCredits.length > 0 ? (
                    <p style={{ margin: 0 }}>
                      Credit note <strong>#{laterCredits[0].number}</strong> is
                      dated <strong>{laterCredits[0].accounting_date}</strong>,
                      which is after your selected refund date ({refundDate}).
                      Choose a refund date on or after{" "}
                      <strong>{laterCredits[0].accounting_date}</strong>.
                    </p>
                  ) : (
                    <>
                      <p style={{ margin: 0 }}>
                        No {creditKindLabel} has been issued for{" "}
                        <strong>{docLabel(effectiveDocId)}</strong> yet. Issue a{" "}
                        {creditKindLabel} first, then return here to record the
                        cash refund.
                      </p>
                      <div>
                        <Link
                          to={creditRoute}
                          className="button secondary"
                          onClick={() => setSelected(undefined)}
                        >
                          Go to {isReceipt ? "Sales" : "Purchases"} to issue{" "}
                          {isReceipt ? "a credit note" : "a supplier credit"}
                        </Link>
                      </div>
                    </>
                  )}
                </div>
              ) : (
                <p className="muted" style={{ margin: "6px 0" }}>
                  Choose the paid {sourceDocLabel} first to load its credit
                  notes.
                </p>
              )}
            </Field>
            <Field label="Refund date">
              <input
                name="date"
                type="date"
                required
                min={selected?.accounting_date}
                value={refundDate}
                onChange={(e) => setRefundDate(e.target.value)}
              />
            </Field>
            <Field
              label="Refund amount"
              hint={
                maxSuggested !== undefined && Number.isFinite(maxSuggested)
                  ? `Up to ${money(String(maxSuggested), b.currency)} for this settlement and credit note.`
                  : undefined
              }
            >
              <input
                name="amount"
                required
                inputMode="decimal"
                pattern="[0-9]+(\.[0-9]{1,6})?"
                value={amount}
                onChange={(e) => setAmount(e.target.value)}
              />
            </Field>
            <Button
              busy={prepare.isPending}
              disabled={
                !effectiveDocId || !effectiveCreditId || creditNotes.isPending
              }
            >
              Review refund
            </Button>
          </form>
        )}
      </Modal>
    </>
  );
}
