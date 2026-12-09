import { useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api, keys, queryClient, result } from "../api/runtime";
import { Camera, CheckCircle2, Sparkles, Upload } from "lucide-react";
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
  const [ofxAccountId, setOfxAccountId] = useState("");
  const [ofxText, setOfxText] = useState("");
  const [ofxResult, setOfxResult] = useState<string | null>(null);
  const [dragX, setDragX] = useState(0);
  const dragStartRef = useRef<number | null>(null);

  const accountsQuery = useQuery({
    queryKey: [...keys.business(id), "accounts"],
    queryFn: ({ signal }) =>
      result(
        api.GET("/api/v1/businesses/{business_id}/accounts", {
          signal,
          params: { path: { business_id: id }, query: { limit: 200 } },
        }),
      ),
  });
  const bankAccounts = (accountsQuery.data?.items ?? []).filter(
    (a) =>
      a.active && !a.control && (a.kind === "asset" || a.kind === "liability"),
  );
  const targetOfxAccountId = ofxAccountId || bankAccounts[0]?.id || "";

  const autoLearnQuery = useQuery({
    queryKey: [...keys.business(id), "auto-learn-rules"],
    retry: false,
    queryFn: async ({ signal }) =>
      (await result(
        api.GET(
          "/api/v1/businesses/{business_id}/bank-rules/auto-learn-suggestions",
          { signal, params: { path: { business_id: id } } },
        ),
      )) as {
        items: Array<{
          descriptor: string;
          suggested_contains: string;
          category: string;
          account_id: string | null;
          account_name: string;
          sample_count: number;
          prompt: string;
        }>;
      },
  });

  const createAutoRule = useMutation({
    mutationFn: async (s: {
      suggested_contains: string;
      account_id: string;
      account_name: string;
    }) =>
      result(
        api.POST("/api/v1/businesses/{business_id}/bank-rules", {
          params: { path: { business_id: id } },
          body: {
            name: `Auto: ${s.suggested_contains.slice(0, 60)}`,
            contains: s.suggested_contains.slice(0, 120),
            account_id: s.account_id,
            priority: 100,
          },
        }),
      ),
    onSuccess: (_data, vars) => {
      setStatusMessage(
        `Saved draft rule for "${vars.suggested_contains}" → ${vars.account_name}. Review or activate it anytime in Rules.`,
      );
      void queryClient.invalidateQueries({
        queryKey: [...keys.business(id), "rules"],
      });
      void autoLearnQuery.refetch();
    },
  });

  const queueQuery = useQuery({
    queryKey: [...keys.business(id), "review-queue"],
    queryFn: async ({ signal }) =>
      (await result(
        api.GET("/api/v1/businesses/{business_id}/review-queue", {
          signal,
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
      void queryClient.invalidateQueries({ queryKey: keys.business(id) });
    },
  });

  const importOfx = useMutation({
    mutationFn: async () => {
      if (!targetOfxAccountId) {
        throw new Error("Choose a bank or card account before importing.");
      }
      return (await result(
        api.POST(
          "/api/v1/businesses/{business_id}/bank-accounts/{account_id}/imports/ofx",
          {
            params: {
              path: {
                business_id: id,
                account_id: targetOfxAccountId,
              },
            },
            body: { ofx_content: ofxText },
          },
        ),
      )) as { imported_count: number };
    },
    onSuccess: (data) => {
      setOfxResult(
        `Read ${data.imported_count} transactions and cleaned their merchant names. ` +
          "To add them to your books, import the statement from Banking.",
      );
      setOfxText("");
      void queryClient.invalidateQueries({ queryKey: keys.business(id) });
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
      <div data-help-id="review-workspace">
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
      </div>

      <ErrorNotice
        error={
          queueQuery.error ||
          autoLearnQuery.error ||
          accountsQuery.error ||
          decide.error ||
          createAutoRule.error
        }
      />
      {statusMessage ? (
        <p className="notice success" role="status">
          <CheckCircle2 size={16} aria-hidden="true" />
          {statusMessage}
        </p>
      ) : null}

      {(autoLearnQuery.data?.items || []).filter((s) => s.account_id).length >
      0 ? (
        <section
          className="panel panel-pad"
          aria-label="Suggested categorization rules"
        >
          <div className="panel-heading">
            <div>
              <p className="eyebrow">AUTO-LEARNED RULES</p>
              <h2>Save repeated merchant choices as a rule</h2>
            </div>
            <Badge tone="good">
              <Sparkles size={13} /> Verified from your past approvals
            </Badge>
          </div>
          <div className="actions" style={{ flexWrap: "wrap" }}>
            {(autoLearnQuery.data?.items || [])
              .filter((s): s is typeof s & { account_id: string } =>
                Boolean(s.account_id),
              )
              .slice(0, 3)
              .map((s) => (
                <Button
                  key={`${s.descriptor}-${s.account_id}`}
                  type="button"
                  variant="secondary"
                  busy={createAutoRule.isPending}
                  onClick={() => createAutoRule.mutate(s)}
                >
                  {s.prompt} ({s.sample_count}x)
                </Button>
              ))}
          </div>
        </section>
      ) : null}

      {current ? (
        <section
          className="panel review-card"
          aria-labelledby="review-card-title"
          key={current.bank_row_id}
          style={{
            transform: dragX
              ? `translateX(${Math.max(-120, Math.min(120, dragX))}px) rotate(${dragX * 0.03}deg)`
              : undefined,
            transition:
              dragStartRef.current === null ? "transform 160ms ease" : "none",
            touchAction: "pan-y",
          }}
          onPointerDown={(e) => {
            if (
              (e.target as HTMLElement).closest("button,input,textarea,select")
            ) {
              return;
            }
            dragStartRef.current = e.clientX;
            setDragX(0);
          }}
          onPointerMove={(e) => {
            if (dragStartRef.current === null) return;
            setDragX(e.clientX - dragStartRef.current);
          }}
          onPointerUp={() => {
            if (dragStartRef.current === null) return;
            const delta = dragX;
            dragStartRef.current = null;
            setDragX(0);
            if (decide.isPending || queueQuery.isFetching) return;
            if (delta > 85) {
              decide.mutate({
                bankRowId: current.bank_row_id,
                action: selectedCategory ? "reclassify" : "approve",
                category: selectedCategory || current.suggested_category,
              });
            } else if (delta < -85) {
              decide.mutate({
                bankRowId: current.bank_row_id,
                action: "skip",
              });
            }
          }}
          onPointerCancel={() => {
            dragStartRef.current = null;
            setDragX(0);
          }}
        >
          <p
            className="muted"
            style={{ fontSize: "0.8rem", marginBottom: "0.5rem" }}
          >
            {dragX > 40
              ? "Release to approve & categorize →"
              : dragX < -40
                ? "← Release to skip for later"
                : "Tip: Swipe right to approve, or swipe left to skip."}
          </p>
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
        <Field label="Bank or card account">
          <select
            value={targetOfxAccountId}
            onChange={(e) => setOfxAccountId(e.target.value)}
            required
          >
            {bankAccounts.length === 0 ? (
              <option value="">No active bank or card accounts</option>
            ) : (
              bankAccounts.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.code} · {a.name}
                </option>
              ))
            )}
          </select>
        </Field>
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
            disabled={!targetOfxAccountId || ofxText.trim().length < 10}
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
