import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api, result } from "../api/runtime";
import { Camera, CheckCircle2, Upload } from "lucide-react";
import {
  Badge,
  Button,
  Empty,
  ErrorNotice,
  Field,
  Loading,
  PageHeading,
  money,
} from "../components/ui";
import { useBusiness } from "./context";

const QUICK_CATEGORIES = [
  "Office Supplies",
  "Software & Subscriptions",
  "Cloud & Hosting",
  "Meals & Entertainment",
  "Travel & Lodging",
  "Professional Services",
  "Marketing & Advertising",
  "Repairs & Maintenance",
];

type QueueItem = {
  bank_row_id: string;
  posted_date: string;
  raw_description: string;
  amount: string;
  currency: string;
  merchant_name: string;
  suggested_category: string;
  confidence: string;
  skipped?: boolean;
  logo_url?: string | null;
  journal_preview?: {
    balanced: boolean;
    total_debit: string;
    total_credit: string;
    lines: Array<{
      account_name: string;
      debit: string;
      credit: string;
      memo: string;
    }>;
  };
};

export function SwipeReview() {
  const { id } = useBusiness();
  const navigate = useNavigate();
  const [selectedCategory, setSelectedCategory] = useState("");
  const [note, setNote] = useState("");
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [ofxText, setOfxText] = useState("");
  const [ofxResult, setOfxResult] = useState<string | null>(null);

  const queueQuery = useQuery({
    queryKey: ["review-queue", id],
    queryFn: async () =>
      (await result(
        api.GET("/api/v1/businesses/{business_id}/review-queue", {
          params: { path: { business_id: id } },
        }),
      )) as { items: QueueItem[]; count: number },
  });

  const decide = useMutation({
    mutationFn: async (input: {
      bankRowId: string;
      action: "approve" | "reclassify" | "skip";
      category?: string;
    }) =>
      result(
        api.POST(
          "/api/v1/businesses/{business_id}/review-queue/{bank_row_id}/decision",
          {
            params: { path: { business_id: id, bank_row_id: input.bankRowId } },
            body: {
              action: input.action,
              category: input.category ?? null,
              note,
            },
          },
        ),
      ),
    onSuccess: (_data, vars) => {
      setStatusMessage(
        vars.action === "skip"
          ? "Skipped for later review."
          : `Saved ${vars.category ?? "your choice"} for this merchant. ` +
              "Post it to the ledger from Banking.",
      );
      setSelectedCategory("");
      setNote("");
      // Decisions are saved on the server, so the next item comes from a fresh read.
      void queueQuery.refetch();
    },
  });

  const importOfx = useMutation({
    mutationFn: async () =>
      (await result(
        api.POST(
          "/api/v1/businesses/{business_id}/bank-accounts/{account_id}/imports/ofx",
          {
            params: {
              path: {
                business_id: id,
                account_id: id,
              },
            },
            body: { ofx_content: ofxText },
          },
        ),
      )) as { imported_count: number },
    onSuccess: (data) => {
      setOfxResult(
        `Read ${data.imported_count} transactions and cleaned their merchant names. ` +
          "To add them to your books, import the statement from Banking.",
      );
      setOfxText("");
      void queueQuery.refetch();
    },
  });

  if (queueQuery.isLoading) {
    return <Loading />;
  }

  const items = queueQuery.data?.items ?? [];
  const current = items[0] ?? null;

  const remaining = queueQuery.data?.count ?? items.length;
  const confidence = current ? Math.round(Number(current.confidence) * 100) : 0;
  return (
    <>
      <PageHeading
        eyebrow="BANKING & REVIEW"
        title="Quick transaction review"
        description="Approve suggested categories one transaction at a time, with the double-entry preview beside each one."
        actions={
          <>
            <Badge tone={remaining ? "warning" : "good"}>
              {remaining} remaining
            </Badge>
            <Button
              type="button"
              variant="secondary"
              onClick={() => navigate("/capture")}
            >
              <Camera size={16} />
              Snap receipt
            </Button>
          </>
        }
      />

      <ErrorNotice error={queueQuery.error || decide.error} />
      {statusMessage ? (
        <p className="notice success" role="status">
          <CheckCircle2 size={16} aria-hidden="true" />
          {statusMessage}
        </p>
      ) : null}

      {current ? (
        <section
          className="panel review-card"
          aria-labelledby="review-card-title"
          key={current.bank_row_id}
        >
          <header className="review-card-head">
            <div>
              {current.skipped ? <Badge>Skipped earlier</Badge> : null}
              <h2 id="review-card-title">{current.merchant_name}</h2>
              <p className="muted">
                Posted {current.posted_date} · {current.raw_description}
              </p>
            </div>
            <div className="review-card-amount">
              <strong className="mono">
                {money(current.amount, current.currency)}
              </strong>
              <Badge tone={confidence >= 80 ? "good" : "warning"}>
                Suggested: {current.suggested_category} ({confidence}%)
              </Badge>
            </div>
          </header>

          {current.journal_preview ? (
            <div className="review-entry">
              <p className="eyebrow">DOUBLE-ENTRY PREVIEW</p>
              <dl>
                {current.journal_preview.lines.map((ln, idx) => (
                  <div key={idx}>
                    <dt>{ln.account_name}</dt>
                    <dd className="mono">
                      {Number(ln.debit) ? `Dr ${ln.debit}` : `Cr ${ln.credit}`}
                    </dd>
                  </div>
                ))}
              </dl>
            </div>
          ) : null}

          <fieldset className="review-categories">
            <legend>Or pick another category</legend>
            <div className="choice-chips">
              {QUICK_CATEGORIES.map((cat) => (
                <button
                  key={cat}
                  type="button"
                  aria-pressed={selectedCategory === cat}
                  className="choice-chip"
                  onClick={() =>
                    setSelectedCategory(selectedCategory === cat ? "" : cat)
                  }
                >
                  {cat}
                </button>
              ))}
            </div>
          </fieldset>

          <Field label="Optional note for your accountant">
            <input
              type="text"
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder="e.g. Client lunch in Lahore"
            />
          </Field>

          <div className="actions">
            <Button
              type="button"
              busy={decide.isPending || queueQuery.isFetching}
              onClick={() =>
                decide.mutate({
                  bankRowId: current.bank_row_id,
                  action: selectedCategory ? "reclassify" : "approve",
                  category: selectedCategory || current.suggested_category,
                })
              }
            >
              {selectedCategory
                ? `Save as ${selectedCategory}`
                : "Approve & categorize"}
            </Button>
            <Button
              type="button"
              variant="secondary"
              onClick={() =>
                decide.mutate({
                  bankRowId: current.bank_row_id,
                  action: "skip",
                })
              }
              disabled={decide.isPending || queueQuery.isFetching}
            >
              Skip for later
            </Button>
          </div>
        </section>
      ) : (
        <section className="panel">
          <Empty title="All caught up">
            There are no uncategorized bank transactions waiting for your
            review.
          </Empty>
        </section>
      )}

      <section className="panel panel-pad" aria-labelledby="ofx-title">
        <h2 id="ofx-title">Import bank statement (OFX / QFX)</h2>
        <p className="muted">
          Paste OFX or QFX statement content to read its transactions and clean
          up merchant names.
        </p>
        <Field label="Statement content">
          <textarea
            className="mono"
            rows={5}
            value={ofxText}
            onChange={(e) => setOfxText(e.target.value)}
            placeholder="Paste OFX or QFX statement content…"
          />
        </Field>
        <ErrorNotice error={importOfx.error} />
        {ofxResult ? (
          <p className="success-text" role="status">
            {ofxResult}
          </p>
        ) : null}
        <div className="actions">
          <Button
            type="button"
            variant="secondary"
            busy={importOfx.isPending}
            disabled={ofxText.trim().length < 10}
            onClick={() => importOfx.mutate()}
          >
            <Upload size={16} />
            Read statement
          </Button>
        </div>
      </section>
    </>
  );
}
